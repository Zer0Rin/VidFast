import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vidfast_adapters import (
    AdapterError,
    H3Adapter,
    SeedanceAdapter,
    UploadTooLarge,
    build_adapter,
)
from vidfast_registry import DEFAULT_REGISTRY


class RecordingTransport:
    def __init__(self, responses=None):
        self.calls = []
        self.responses = list(responses or [])

    def _response(self, fallback):
        return self.responses.pop(0) if self.responses else fallback

    def _post_json(self, path, model, body, timeout=120):
        self.calls.append(("json", path, model, body, timeout))
        if "CreateAssetGroup" in path:
            return self._response({"Result": {"Id": "group-1"}})
        return self._response({"id": "task-1"})

    def _post_multipart(self, path, model, parts, timeout=600):
        self.calls.append(("multipart", path, model, parts, timeout))
        return self._response({"Result": {"Id": "asset-1"}})

    def _get(self, path, model, retries=0):
        self.calls.append(("get", path, model, retries))
        return self._response({
            "status": "succeeded",
            "content": {"video_url": "https://v/x.mp4"},
        })

    def _request(self, method, path, model, **kwargs):
        self.calls.append((method, path, model, kwargs))
        return self._response({"Result": {}})

    def file_part(self, path):
        return (Path(path).name, b"bytes", "application/octet-stream")

    @staticmethod
    def _extract_error(response):
        return response.get("message", "") if isinstance(response, dict) else ""


class AdapterConstructionTests(unittest.TestCase):
    def test_build_adapter_uses_registered_protocol_name(self):
        transport = RecordingTransport()
        seedance = DEFAULT_REGISTRY.get("seedance-2.0")
        h3 = DEFAULT_REGISTRY.get("minimax-h3")
        self.assertIsInstance(
            build_adapter(seedance["adapter"], transport, seedance),
            SeedanceAdapter)
        self.assertIsInstance(
            build_adapter(h3["adapter"], transport, h3), H3Adapter)

    def test_unknown_adapter_has_stable_error(self):
        with self.assertRaisesRegex(AdapterError, "未知协议适配器: other-v1"):
            build_adapter(
                "other-v1", RecordingTransport(),
                DEFAULT_REGISTRY.get("seedance-2.0"))


class SeedanceAdapterTests(unittest.TestCase):
    def setUp(self):
        self.transport = RecordingTransport()
        self.adapter = SeedanceAdapter(
            self.transport, DEFAULT_REGISTRY.get("seedance-2.0"))

    def test_material_upload_omits_asset_type_for_local_file(self):
        group_id = self.adapter.create_asset_group("probe")
        self.assertEqual(group_id, "group-1")
        self.assertEqual(self.transport.calls[0], (
            "json", "/materials?action=CreateAssetGroup", "seedance-2.0",
            {"Name": "probe"}, 120))

        parts = [
            ("request", '{"GroupId": "group-1", "Name": "x.jpg"}',
             "application/json"),
            ("file", ("x.jpg", b"jpeg", "image/jpeg")),
        ]
        asset_id = self.adapter.upload_local_asset(
            group_id, Path("x.jpg"), parts=parts)
        self.assertEqual(asset_id, "asset-1")
        request_json = self.transport.calls[-1][3][0][1]
        self.assertNotIn("AssetType", request_json)
        self.assertEqual(self.transport.calls[-1][1:3],
                         ("/materials", "seedance-2.0"))

    def test_missing_local_asset_id_uses_low_level_adapter_error(self):
        self.transport.responses = [{"Result": {}}]
        parts = [
            ("request", '{"GroupId": "group-1", "Name": "x.jpg"}',
             "application/json"),
            ("file", ("x.jpg", b"jpeg", "image/jpeg")),
        ]
        with self.assertRaises(AdapterError) as caught:
            self.adapter.upload_local_asset(
                "group-1", Path("x.jpg"), parts=parts)
        self.assertEqual(
            str(caught.exception),
            "上传素材的响应缺少 ID")

    def test_structured_file_size_error_has_dedicated_classification(self):
        error = RuntimeError("HTTP 400: body.file: file size exceeds limit")
        error.http_status = 400
        error.provider_code = "value_error.file_size"
        error.provider_message = "file size exceeds limit"
        error.field_location = ("body", "file")
        parts = [("file", ("x.bmp", b"bmp", "image/bmp"))]
        with mock.patch.object(
                self.transport, "_post_multipart", side_effect=error):
            with self.assertRaises(UploadTooLarge):
                self.adapter.upload_local_asset(
                    "group-1", Path("x.bmp"), parts=parts)

    def test_structured_success_status_body_can_identify_file_size_limit(self):
        self.transport.responses = [{
            "error": {
                "code": "file_size_exceeded",
                "message": "file size exceeds limit",
                "field": "body.file",
            },
        }]
        parts = [("file", ("x.bmp", b"bmp", "image/bmp"))]
        with self.assertRaises(UploadTooLarge):
            self.adapter.upload_local_asset(
                "group-1", Path("x.bmp"), parts=parts)

    def test_string_only_size_message_is_not_classified(self):
        parts = [("file", ("x.bmp", b"bmp", "image/bmp"))]
        with mock.patch.object(
                self.transport, "_post_multipart",
                side_effect=RuntimeError("field file: file size exceeds limit")):
            with self.assertRaises(AdapterError) as caught:
                self.adapter.upload_local_asset(
                    "group-1", Path("x.bmp"), parts=parts)
        self.assertNotIsInstance(caught.exception, UploadTooLarge)

    def test_inconclusive_http_statuses_and_format_errors_stay_ordinary(self):
        cases = (
            (401, "file_size_exceeded", "file size exceeds limit", ("file",)),
            (403, "file_size_exceeded", "file size exceeds limit", ("file",)),
            (408, "file_size_exceeded", "file size exceeds limit", ("file",)),
            (429, "file_size_exceeded", "file size exceeds limit", ("file",)),
            (500, "file_size_exceeded", "file size exceeds limit", ("file",)),
            (502, "file_size_exceeded", "file size exceeds limit", ("file",)),
            (503, "file_size_exceeded", "file size exceeds limit", ("file",)),
            (504, "file_size_exceeded", "file size exceeds limit", ("file",)),
            (400, "invalid_image", "malformed image", ("body", "file")),
            (400, None, "bad request", ()),
        )
        parts = [("file", ("x.bmp", b"bmp", "image/bmp"))]
        for status, code, message, location in cases:
            with self.subTest(status=status, code=code):
                error = RuntimeError(message)
                error.http_status = status
                error.provider_code = code
                error.provider_message = message
                error.field_location = location
                with mock.patch.object(
                        self.transport, "_post_multipart", side_effect=error):
                    with self.assertRaises(AdapterError) as caught:
                        self.adapter.upload_local_asset(
                            "group-1", Path("x.bmp"), parts=parts)
                self.assertNotIsInstance(caught.exception, UploadTooLarge)

    def test_size_limit_without_exceeded_direction_is_not_too_large(self):
        cases = (
            ("invalid_file_size_limit", "file size limit is invalid"),
            ("file_size_limit", "file size limit must be supplied"),
        )
        parts = [("file", ("x.bmp", b"bmp", "image/bmp"))]
        for code, message in cases:
            with self.subTest(code=code):
                error = RuntimeError(message)
                error.http_status = 400
                error.provider_code = code
                error.provider_message = message
                error.field_location = ("body", "file")
                with mock.patch.object(
                        self.transport, "_post_multipart", side_effect=error):
                    with self.assertRaises(AdapterError) as caught:
                        self.adapter.upload_local_asset(
                            "group-1", Path("x.bmp"), parts=parts)
                self.assertNotIsInstance(caught.exception, UploadTooLarge)

    def test_directional_file_size_errors_are_classified(self):
        cases = (
            ("FileTooLarge", ""),
            ("validation_error", "file is too large"),
            ("validation_error", "file size is greater than the maximum"),
            ("maximum_file_size_exceeded", "maximum file size exceeded"),
        )
        parts = [("file", ("x.bmp", b"bmp", "image/bmp"))]
        for code, message in cases:
            with self.subTest(code=code, message=message):
                error = RuntimeError(message or code)
                error.http_status = 400
                error.provider_code = code
                error.provider_message = message
                error.field_location = ("body", "file")
                with mock.patch.object(
                        self.transport, "_post_multipart", side_effect=error):
                    with self.assertRaises(UploadTooLarge):
                        self.adapter.upload_local_asset(
                            "group-1", Path("x.bmp"), parts=parts)

    def test_dimension_and_format_size_errors_are_not_upload_byte_limits(self):
        cases = (
            ("image_size_too_large", "image dimensions too large"),
            ("width_exceeded", "image width is too large"),
            ("height_exceeded", "image height exceeds limit"),
            ("pixel_limit", "pixel count is over the limit"),
            ("resolution_too_large", "resolution is too large"),
            ("ratio_invalid", "image size ratio exceeds limit"),
            ("invalid_format", "file size or format is invalid"),
            ("FileSizeExceededForImageWidth",
             "file bytes exceed the maximum"),
            ("AspectRatioExceeded", "file bytes exceed the maximum"),
            ("PixelCountExceeded", "file bytes exceed the maximum"),
        )
        parts = [("file", ("x.bmp", b"bmp", "image/bmp"))]
        for code, message in cases:
            with self.subTest(code=code):
                error = RuntimeError(message)
                error.http_status = 400
                error.provider_code = code
                error.provider_message = message
                error.field_location = ("body", "file")
                with mock.patch.object(
                        self.transport, "_post_multipart", side_effect=error):
                    with self.assertRaises(AdapterError) as caught:
                        self.adapter.upload_local_asset(
                            "group-1", Path("x.bmp"), parts=parts)
                self.assertNotIsInstance(caught.exception, UploadTooLarge)

    def test_explicit_byte_payload_entity_and_known_codes_are_size_limits(self):
        cases = (
            (400, "validation_error", "file bytes exceed the maximum"),
            (400, "validation_error", "request payload is too large"),
            (400, "validation_error", "request entity exceeds limit"),
            (400, "file_size_exceeded", "operation rejected"),
            (400, "validation_error",
             "more information: byte payload too large"),
            (400, "FileTooLarge", ""),
            (400, "file_size_exceeded", ""),
            (413, None, "content too large"),
        )
        parts = [("file", ("x.bmp", b"bmp", "image/bmp"))]
        for status, code, message in cases:
            with self.subTest(status=status, code=code, message=message):
                error = RuntimeError(message or code or str(status))
                error.http_status = status
                error.provider_code = code
                error.provider_message = message
                error.field_location = ("body", "file")
                with mock.patch.object(
                        self.transport, "_post_multipart", side_effect=error):
                    with self.assertRaises(UploadTooLarge):
                        self.adapter.upload_local_asset(
                            "group-1", Path("x.bmp"), parts=parts)

    def test_asset_group_id_is_validated_without_echoing_malicious_value(self):
        invalid_ids = (
            123,
            "group-bad\r\nAuthorization: Bearer forged-secret",
            "group/unsafe",
            "g" * 129,
        )
        for group_id in invalid_ids:
            with self.subTest(group_id=repr(group_id)):
                self.transport.responses = [{"Result": {"Id": group_id}}]
                with self.assertRaises(AdapterError) as caught:
                    self.adapter.create_asset_group("probe")
                self.assertNotIn("forged-secret", str(caught.exception))

    def test_delete_rejects_invalid_group_id_before_transport(self):
        before = list(self.transport.calls)
        with self.assertRaises(AdapterError):
            self.adapter.delete_asset_group(
                "group-bad\r\nAuthorization: Bearer forged-secret")
        self.assertEqual(self.transport.calls, before)

    def test_delete_raises_for_structured_business_error_in_2xx_body(self):
        self.transport.responses = [{
            "Response": {"Error": {
                "Code": "DeleteDenied",
                "Message": "temporary group cannot be deleted",
            }},
        }]
        with self.assertRaisesRegex(AdapterError, "删除素材组失败"):
            self.adapter.delete_asset_group("group-probe-1")

    def test_missing_url_asset_id_uses_low_level_adapter_error(self):
        self.transport.responses = [{"Result": {}}]
        with self.assertRaises(AdapterError) as caught:
            self.adapter.upload_url_asset(
                "group-1", "https://cdn.example/x.jpg", "Image")
        self.assertEqual(str(caught.exception), "上传素材的响应缺少 ID")

    def test_upload_asset_maps_missing_local_id_to_legacy_public_error(self):
        self.transport.responses = [
            {"Result": {"Id": "group-1"}}, {"Result": {}}]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "x.jpg"
            path.write_bytes(b"jpeg")
            with self.assertRaises(AdapterError) as caught:
                self.adapter.upload_asset(str(path), "Image")
        self.assertEqual(
            str(caught.exception),
            "Seedance 上传素材失败（x.jpg）：响应缺少素材 ID")

    def test_upload_asset_maps_missing_url_id_to_legacy_public_error(self):
        self.transport.responses = [
            {"Result": {"Id": "group-1"}}, {"Result": {}}]
        with self.assertRaises(AdapterError) as caught:
            self.adapter.upload_asset("https://cdn.example/x.jpg", "Image")
        self.assertEqual(
            str(caught.exception),
            "Seedance 上传素材失败（公网 URL 素材）：响应缺少素材 ID")

    def test_upload_asset_keeps_other_provider_error_wrapping(self):
        with mock.patch.object(
                self.transport, "_post_json", side_effect=[
                    {"Result": {"Id": "group-1"}},
                    RuntimeError("provider denied"),
                ]):
            with self.assertRaises(AdapterError) as caught:
                self.adapter.upload_asset(
                    "https://cdn.example/x.jpg", "Image")
        self.assertEqual(
            str(caught.exception),
            "Seedance 上传素材失败（公网 URL 素材）：provider denied")

    def test_create_task_preserves_url_upload_and_task_body(self):
        self.transport.responses = [
            {"Result": {"Id": "group-url"}},
            {"Result": {"Id": "asset-url"}},
            {"id": "task-url"},
        ]
        task_id = self.adapter.create_task(
            prompt="p", first_frame=[], last_frame=[],
            reference_images=["https://cdn.example/ref.png"],
            reference_videos=[], reference_audios=[], resolution="1080p",
            ratio="16:9", duration=7, generate_audio=True,
            watermark=False, callback_url="https://callback.example/done")
        self.assertEqual(task_id, "task-url")
        self.assertEqual(self.transport.calls[1], (
            "json", "/materials", "seedance-2.0", {
                "GroupId": "group-url", "AssetType": "Image",
                "URL": "https://cdn.example/ref.png",
            }, 300))
        self.assertEqual(self.transport.calls[2], (
            "json", "/tasks", "seedance-2.0", {
                "content": [
                    {"type": "text", "text": "p"},
                    {"type": "image_url",
                     "image_url": {"url": "asset://asset-url"},
                     "role": "reference_image"},
                ],
                "resolution": "1080p", "ratio": "16:9", "duration": 7,
                "generate_audio": True, "watermark": False,
                "callback_url": "https://callback.example/done",
            }, 300))

    def test_missing_task_id_ignores_provider_message_for_legacy_error_text(self):
        self.transport.responses = [{"message": "provider-specific detail"}]
        with self.assertRaises(AdapterError) as caught:
            self.adapter.create_task(
                prompt="p", first_frame=[], last_frame=[],
                reference_images=[], reference_videos=[], reference_audios=[],
                resolution="720p", ratio="adaptive", duration=None,
                generate_audio=None, watermark=None, callback_url=None)
        self.assertEqual(
            str(caught.exception),
            "Seedance 创建视频任务失败：响应缺少任务 ID")

    def test_registered_seedance_contract_drives_parameters_and_results(self):
        model = copy.deepcopy(DEFAULT_REGISTRY.get("seedance-2.0"))
        model["id"] = "seedance-compatible"
        model["parameters"].append({
            "name": "seed", "label": "Seed", "type": "integer",
            "default": 1, "min": 0, "max": 999,
        })
        model["statuses"] = {
            "queued": ["waiting-custom"],
            "running": ["working-custom"],
            "succeeded": ["done-custom"],
            "failed": ["rejected-custom"],
        }
        model["response_fields"] = {
            "task_id": ["job.identifier"],
            "video_url": ["result.asset.href"],
            "error": ["problem.detail"],
        }
        transport = RecordingTransport([
            {"job": {"identifier": "task-custom"}},
        ])
        adapter = SeedanceAdapter(transport, model)

        task_id = adapter.create_task(
            prompt="p", first_frame=[], last_frame=[], reference_images=[],
            reference_videos=[], reference_audios=[], callback_url=None,
            parameters={
                "duration": 7, "resolution": "1080p",
                "aspect_ratio": "4:3", "generate_audio": True,
                "watermark": False, "seed": 42,
            })
        self.assertEqual(task_id, "task-custom")
        self.assertEqual(transport.calls[0][2], "seedance-compatible")
        self.assertEqual(transport.calls[0][3], {
            "content": [{"type": "text", "text": "p"}],
            "duration": 7, "resolution": "1080p", "ratio": "4:3",
            "generate_audio": True, "watermark": False, "seed": 42,
        })

        pending = {"status": "waiting-custom"}
        self.assertFalse(adapter.is_terminal(pending))
        self.assertIsNone(adapter.finalize("task-custom", pending)["success"])
        succeeded = {
            "status": "done-custom",
            "result": {"asset": {"href": "https://vod.example/x.mp4"}},
        }
        self.assertTrue(adapter.is_terminal(succeeded))
        self.assertTrue(adapter.finalize(
            "task-custom", succeeded)["success"])
        failed = {
            "status": "rejected-custom",
            "problem": {"detail": "provider rejected the request"},
        }
        self.assertEqual(
            adapter.finalize("task-custom", failed)["error"],
            "provider rejected the request")

    def test_seedance_2xx_result_is_sanitized_and_bounded(self):
        query = {
            "status": "failed",
            "message": (
                "Authorization=Bearer terminal-secret; "
                "https://cdn.example/out.mp4?token=signed-secret; " +
                "x" * 4000),
            "usage": {
                "completion_tokens": 9,
                "details": {
                    "cached_tokens": 2,
                    "api_key": "nested-secret",
                },
                "Authorization": "Bearer usage-secret",
                "message": "usage-message-secret",
            },
            "api_key": "raw-secret",
        }
        result = self.adapter.finalize("task-1", query)
        rendered = json.dumps(result, ensure_ascii=False)
        for secret in (
                "terminal-secret", "signed-secret", "nested-secret",
                "usage-secret", "usage-message-secret", "raw-secret"):
            self.assertNotIn(secret, rendered)
        self.assertLessEqual(len(result["error"]), 512)
        self.assertEqual(result["usage"], {
            "completion_tokens": 9,
            "details": {"cached_tokens": 2},
        })
        self.assertIsNone(result["raw"])

    def test_seedance_video_url_requires_safe_absolute_http_url(self):
        invalid = (
            "javascript:alert(1)",
            "/relative/out.mp4",
            "//vod.example/out.mp4",
            "https://user:password@vod.example/out.mp4",
            "https://vod.example\t.evil/out.mp4",
            "https://vod.example\\@evil.example/out.mp4",
            "https://user%3Apass%40evil.example/out.mp4",
            "https://%2F%2Fevil.example/out.mp4",
            "https://vod.example/\ud800",
        )
        for value in invalid:
            with self.subTest(value=value):
                result = self.adapter.finalize("task-1", {
                    "status": "succeeded", "content": {"video_url": value},
                })
                self.assertFalse(result["success"])
                self.assertIsNone(result["video_url"])
        signed = "https://vod.example/out.mp4?token=ephemeral#player"
        result = self.adapter.finalize("task-1", {
            "status": "succeeded", "content": {"video_url": signed},
        })
        self.assertTrue(result["success"])
        self.assertEqual(result["video_url"], signed)

    def test_local_file_read_error_is_not_changed_into_protocol_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "x.jpg"
            path.write_bytes(b"jpeg")
            with mock.patch.object(
                    self.transport, "file_part",
                    side_effect=PermissionError("denied")):
                with self.assertRaises(PermissionError):
                    self.adapter.upload_asset(str(path), "Image")

    def test_query_result_and_delete_contract(self):
        query = self.adapter.query_task("task id")
        self.assertEqual(self.transport.calls[0],
                         ("get", "/tasks/task id", "seedance-2.0", 2))
        self.assertTrue(self.adapter.is_terminal(query))
        result = self.adapter.finalize("task id", query)
        self.assertTrue(result["success"])
        self.assertEqual(result["video_url"], "https://v/x.mp4")

        self.adapter.delete_asset_group("group-probe_1")
        self.assertEqual(self.transport.calls[-1], (
            "DELETE", "/materials/_?group_id=group-probe_1", "seedance-2.0", {}))

    def test_query_task_sanitizes_2xx_message_usage_and_credentials(self):
        signed = "https://vod.example/x.mp4?token=ephemeral"
        self.transport.responses = [{
            "status": "failed",
            "content": {"video_url": signed},
            "message": (
                "Authorization=Bearer query-secret; "
                "Authorization: Basic query-basic-secret; "
                "X-API-Key=query-x-key-secret; "
                "client_secret=query-client-secret; "
                "refresh_token=query-refresh-secret; "
                "private_key=query-private-secret; "
                "token=query-token-secret; signature=query-signature-secret; "
                + "x" * 2000),
            "usage": {
                "completion_tokens": 3,
                "details": {"api_key": "nested-secret"},
            },
            "api_key": "top-secret",
            "token": "top-token-secret",
            "signature": "top-signature-secret",
            "error": {
                "debug": "api_key=deep-error-secret",
                "X-API-Key": "field-error-secret",
            },
        }]
        result = self.adapter.query_task("task-1")
        rendered = json.dumps(result, ensure_ascii=False)
        for secret in (
                "query-secret", "query-token-secret",
                "query-basic-secret", "query-x-key-secret",
                "query-client-secret", "query-refresh-secret",
                "query-private-secret", "query-signature-secret",
                "nested-secret", "top-secret", "top-token-secret",
                "top-signature-secret", "deep-error-secret",
                "field-error-secret"):
            self.assertNotIn(secret, rendered)
        self.assertLessEqual(len(result["message"]), 512)
        self.assertEqual(result["usage"], {"completion_tokens": 3,
                                           "details": {}})
        # The full output URL remains available only in this runtime response
        # so finalize/download can use its short-lived provider signature.
        self.assertEqual(result["content"]["video_url"], signed)

    def test_query_task_bounds_structured_text_and_replaces_surrogates(self):
        self.transport.responses = [{
            "status": "failed",
            "message": ["api_key=list-secret " + "x" * 1000] * 128,
            "error": {
                f"debug-{index}": "client_secret=dict-secret " + "y" * 1000
                for index in range(128)
            },
            "reason": "bad surrogate \ud800",
        }]
        result = self.adapter.query_task("task-1")
        rendered = json.dumps(result, ensure_ascii=True)
        self.assertNotIn("list-secret", rendered)
        self.assertNotIn("dict-secret", rendered)
        self.assertNotIn("\\ud800", rendered)
        self.assertLess(len(rendered), 4096)

    def test_query_task_sanitizes_unknown_strings_but_keeps_registered_video_url(self):
        signed = "https://vod.example/out.mp4?token=ephemeral#player"
        self.transport.responses = [{
            "status": "succeeded",
            "content": {"video_url": signed},
            "diagnostics": {
                "trace": (
                    "Authorization=Bearer unknown-field-secret; "
                    "https://logs.example/trace?signature=unknown-url-secret; "
                    + "x" * 2000),
            },
        }]

        query = self.adapter.query_task("task-1")

        rendered = json.dumps(query, ensure_ascii=False)
        self.assertNotIn("unknown-field-secret", rendered)
        self.assertNotIn("unknown-url-secret", rendered)
        self.assertLessEqual(len(query["diagnostics"]["trace"]), 512)
        self.assertEqual(query["content"]["video_url"], signed)

    def test_registered_signed_url_field_remains_transiently_available(self):
        model = copy.deepcopy(DEFAULT_REGISTRY.get("seedance-2.0"))
        model["response_fields"] = {
            "task_id": ["id"],
            "video_url": ["content.signed_url"],
            "error": ["message"],
        }
        signed = "https://vod.example/out.mp4?token=ephemeral"
        adapter = SeedanceAdapter(
            RecordingTransport([{
                "status": "succeeded",
                "content": {"signed_url": signed},
            }]), model)
        query = adapter.query_task("T1")
        self.assertEqual(query["content"]["signed_url"], signed)
        self.assertEqual(adapter.finalize("T1", query)["video_url"], signed)


class H3AdapterTests(unittest.TestCase):
    def setUp(self):
        self.transport = RecordingTransport()
        self.adapter = H3Adapter(
            self.transport, DEFAULT_REGISTRY.get("minimax-h3"))

    def test_h3_does_not_claim_probe_support(self):
        self.assertFalse(self.adapter.supports_probe)

    def test_url_create_task_preserves_provider_field_names(self):
        self.transport.responses = [{"Response": {"TaskId": "T-url"}}]
        task_id = self.adapter.create_task(
            prompt="p", first_frame=["https://x/first.png"], last_frame=[],
            reference_images=[],
            reference_videos=["https://x/reference.mp4"],
            reference_audios=[], enhance_prompt=True, duration=10,
            resolution="2K", aspect_ratio="9:16", audio_generation=False,
            storage_mode="Temporary", media_name="result",
            callback_url="https://callback.example/done")
        self.assertEqual(task_id, "T-url")
        self.assertEqual(self.transport.calls[0], (
            "json", "/tasks", "minimax-h3", {
                "Prompt": "p",
                "OutputConfig": {
                    "StorageMode": "Temporary", "Duration": 10,
                    "Resolution": "2K", "AspectRatio": "9:16",
                    "AudioGeneration": "Disabled", "MediaName": "result",
                },
                "EnhancePrompt": "Enabled",
                "FileInfos": [
                    {"Type": "Url", "Category": "Image",
                     "Url": "https://x/first.png", "Usage": "FirstFrame"},
                    {"Type": "Url", "Category": "Video",
                     "Url": "https://x/reference.mp4", "Usage": "Reference"},
                ],
                "callback_url": "https://callback.example/done",
            }, 300))

    def test_local_create_task_preserves_multipart_roles(self):
        self.transport.responses = [{"Response": {"TaskId": "T-local"}}]
        task_id = self.adapter.create_task(
            prompt="p", first_frame=[], last_frame=[],
            reference_images=["ref.png"], reference_videos=["ref.mp4"],
            reference_audios=["ref.mp3"], enhance_prompt=False, duration=None,
            resolution="768P", aspect_ratio=None, audio_generation=True,
            storage_mode="Permanent", media_name=None, callback_url=None)
        self.assertEqual(task_id, "T-local")
        call = self.transport.calls[0]
        self.assertEqual(call[:3], ("multipart", "/tasks", "minimax-h3"))
        parts = call[3]
        self.assertEqual([part[0] for part in parts], [
            "request", "files", "reference_video", "reference_audio"])
        self.assertEqual(json.loads(parts[0][1]), {
            "Prompt": "p",
            "OutputConfig": {
                "StorageMode": "Permanent", "Resolution": "768P",
                "AudioGeneration": "Enabled",
            },
        })

    def test_query_and_result_normalization_preserve_file_url_fallback(self):
        query = {
            "Response": {"AigcVideoTask": {
                "TaskId": "T1", "Status": "FINISH", "ErrCode": 0,
                "Output": {"Usage": {"OutputSeconds": 5}, "FileInfos": [
                    {"MediaUrl": "pending",
                     "FileUrl": "https://vod.example/result.mp4"},
                ]},
            }},
        }
        self.transport.responses = [query]
        received = self.adapter.query_task("T1")
        self.assertEqual(self.transport.calls[0],
                         ("get", "/tasks/T1", "minimax-h3", 2))
        self.assertTrue(self.adapter.is_terminal(received))
        result = self.adapter.finalize("T1", received)
        self.assertTrue(result["success"])
        self.assertEqual(result["video_url"],
                         "https://vod.example/result.mp4")
        self.assertEqual(result["usage"], {"OutputSeconds": 5})

    def test_missing_task_id_never_stringifies_the_whole_response(self):
        self.transport.responses = [{
            "Response": {"RequestId": "request-1"},
            "api_key": "top-level-secret",
            "Authorization": "Bearer response-secret",
        }]
        with self.assertRaises(AdapterError) as caught:
            self.adapter.create_task(
                prompt="p", first_frame=[], last_frame=[],
                reference_images=[], reference_videos=[],
                reference_audios=[], enhance_prompt=False, duration=None,
                resolution="768P", aspect_ratio=None,
                audio_generation=True, storage_mode="Permanent",
                media_name=None, callback_url=None)
        self.assertEqual(str(caught.exception), "创建任务失败：响应缺少任务 ID")
        self.assertNotIn("top-level-secret", str(caught.exception))
        self.assertNotIn("response-secret", str(caught.exception))

    def test_registered_h3_contract_drives_parameters_and_results(self):
        model = copy.deepcopy(DEFAULT_REGISTRY.get("minimax-h3"))
        model["id"] = "h3-compatible"
        model["statuses"] = {
            "queued": ["WaitingCustom"],
            "running": ["WorkingCustom"],
            "succeeded": ["CompleteCustom"],
            "failed": ["RejectedCustom"],
        }
        model["response_fields"] = {
            "task_id": ["Job.Id"],
            "video_url": ["Output.Asset.Url"],
            "error": ["Failure.Detail"],
        }
        transport = RecordingTransport([
            {"Response": {"Job": {"Id": "T-custom"}}},
        ])
        adapter = H3Adapter(transport, model)
        task_id = adapter.create_task(
            prompt="p", first_frame=[], last_frame=[], reference_images=[],
            reference_videos=[], reference_audios=[], callback_url=None,
            parameters={
                "duration": 8, "resolution": "2K",
                "aspect_ratio": "1:1", "generate_audio": False,
                "enhance_prompt": True,
            })
        self.assertEqual(task_id, "T-custom")
        self.assertEqual(transport.calls[0][2], "h3-compatible")
        self.assertEqual(transport.calls[0][3], {
            "Prompt": "p",
            "OutputConfig": {
                "Duration": 8, "Resolution": "2K",
                "AspectRatio": "1:1", "AudioGeneration": "Disabled",
            },
            "EnhancePrompt": "Enabled",
        })

        pending = {"Response": {"AigcVideoTask": {
            "Status": "WaitingCustom", "ErrCode": 0,
        }}}
        self.assertFalse(adapter.is_terminal(pending))
        self.assertIsNone(adapter.finalize("T-custom", pending)["success"])
        succeeded = {"Response": {"AigcVideoTask": {
            "Status": "CompleteCustom", "ErrCode": 0,
            "Output": {
                "Asset": {"Url": "https://vod.example/custom.mp4"},
            },
        }}}
        self.assertTrue(adapter.finalize("T-custom", succeeded)["success"])
        failed = {"Response": {"AigcVideoTask": {
            "Status": "RejectedCustom", "ErrCode": 7,
            "Failure": {"Detail": "custom rejection"},
        }}}
        self.assertEqual(
            adapter.finalize("T-custom", failed)["error"],
            "custom rejection")

    def test_response_field_paths_skip_invalid_typed_candidates(self):
        model = copy.deepcopy(DEFAULT_REGISTRY.get("minimax-h3"))
        model["response_fields"] = {
            "task_id": ["BadTask", "TaskId"],
            "video_url": ["Output.Primary", "Output.Secondary"],
            "error": ["Failure", "Message"],
        }
        transport = RecordingTransport([{"Response": {
            "BadTask": {"api_key": "not-an-id"},
            "TaskId": "T-safe",
        }}])
        adapter = H3Adapter(transport, model)
        task_id = adapter.create_task(
            prompt="p", first_frame=[], last_frame=[], reference_images=[],
            reference_videos=[], reference_audios=[], enhance_prompt=False,
            duration=None, resolution="768P", aspect_ratio=None,
            audio_generation=True, storage_mode="Permanent",
            media_name=None, callback_url=None)
        self.assertEqual(task_id, "T-safe")

        succeeded = {"Response": {"AigcVideoTask": {
            "Status": "FINISH", "ErrCode": 0,
            "Output": {
                "Primary": "https://user:pass@vod.example/bad.mp4",
                "Secondary": "https://vod.example/good.mp4",
            },
        }}}
        result = adapter.finalize("T-safe", succeeded)
        self.assertTrue(result["success"])
        self.assertEqual(result["video_url"],
                         "https://vod.example/good.mp4")

        failed = {"Response": {"AigcVideoTask": {
            "Status": "FAIL", "ErrCode": 7,
            "Failure": {"api_key": "not-text"},
            "Message": "safe provider explanation",
        }}}
        self.assertEqual(
            adapter.finalize("T-safe", failed)["error"],
            "safe provider explanation")

    def test_h3_2xx_error_usage_and_raw_are_sanitized(self):
        query = {"Response": {"AigcVideoTask": {
            "Status": "FAIL", "ErrCode": 7,
            "Message": (
                "Authorization: Bearer terminal-secret; "
                "https://cdn.example/out.mp4?signature=signed-secret"),
            "Output": {"Usage": {
                "OutputSeconds": 5,
                "Breakdown": {
                    "InputTokens": 3,
                    "api_key": "nested-secret",
                },
                "message": "usage-secret",
            }},
            "api_key": "raw-secret",
        }}}
        result = self.adapter.finalize("T1", query)
        rendered = json.dumps(result, ensure_ascii=False)
        for secret in (
                "terminal-secret", "signed-secret", "nested-secret",
                "usage-secret", "raw-secret"):
            self.assertNotIn(secret, rendered)
        self.assertEqual(result["usage"], {
            "OutputSeconds": 5,
            "Breakdown": {"InputTokens": 3},
        })
        self.assertIsNone(result["raw"])

    def test_h3_video_url_rejects_userinfo_and_keeps_signed_url_ephemeral(self):
        task = {"Output": {"FileInfos": [{
            "MediaUrl": "https://user:pass@vod.example/bad.mp4",
            "FileUrl": "https://vod.example/good.mp4?token=ephemeral#f",
        }]}}
        self.assertEqual(
            self.adapter.video_url(task),
            "https://vod.example/good.mp4?token=ephemeral#f")

    def test_h3_malformed_2xx_containers_return_stable_failures(self):
        cases = (
            {"Response": "oops"},
            {"Response": {"AigcVideoTask": "oops"}},
            {"Response": {"AigcVideoTask": {
                "Status": "SUCCESS", "ErrCode": 0, "Output": "oops",
            }}},
            {"Response": {"AigcVideoTask": {
                "Status": "SUCCESS", "ErrCode": 0,
                "Output": {"FileInfos": "oops"},
            }}},
        )
        for query in cases:
            with self.subTest(query=query):
                result = self.adapter.finalize("T1", query)
                self.assertFalse(result["success"])
                self.assertIsNone(result["video_url"])
                self.assertIsInstance(result["error"], str)

    def test_h3_query_task_sanitizes_nested_2xx_provider_text(self):
        self.transport.responses = [{"Response": {"AigcVideoTask": {
            "Status": "FAIL",
            "Message": "api_key=query-secret",
            "Output": {"Usage": {
                "OutputSeconds": 2,
                "Authorization": "Bearer usage-secret",
            }},
        }}}]
        result = self.adapter.query_task("T1")
        rendered = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("query-secret", rendered)
        self.assertNotIn("usage-secret", rendered)
        self.assertEqual(
            result["Response"]["AigcVideoTask"]["Output"]["Usage"],
            {"OutputSeconds": 2})

    def test_h3_query_keeps_only_registered_dynamic_video_url_transiently(self):
        model = copy.deepcopy(DEFAULT_REGISTRY.get("minimax-h3"))
        model["statuses"] = {
            "queued": ["WaitingCustom"],
            "running": ["WorkingCustom"],
            "succeeded": ["CompleteCustom"],
            "failed": ["RejectedCustom"],
        }
        model["response_fields"] = {
            "task_id": ["Job.Id"],
            "video_url": ["Output.Asset.Url"],
            "error": ["Failure.Detail"],
        }
        signed = "https://vod.example/custom.mp4?signature=ephemeral#player"
        transport = RecordingTransport([{"Response": {"AigcVideoTask": {
            "Status": "CompleteCustom",
            "Output": {"Asset": {"Url": signed}},
            "Diagnostics": {
                "Output": {"Asset": {"Url": (
                    "https://logs.example/x?token=diagnostic-secret")}},
            },
        }}}])
        adapter = H3Adapter(transport, model)

        query = adapter.query_task("T-custom")

        task = query["Response"]["AigcVideoTask"]
        self.assertEqual(task["Output"]["Asset"]["Url"], signed)
        self.assertNotIn(
            "diagnostic-secret", json.dumps(query, ensure_ascii=False))
        self.assertEqual(adapter.finalize("T-custom", query)["video_url"], signed)

    def test_h3_query_keeps_legacy_file_info_url_for_immediate_download(self):
        signed = "https://vod.example/final.mp4?token=ephemeral#player"
        self.transport.responses = [{"Response": {"AigcVideoTask": {
            "Status": "Success",
            "ErrCode": 0,
            "Output": {"FileInfos": [{"MediaUrl": signed}]},
        }}}]

        query = self.adapter.query_task("T1")

        self.assertEqual(
            query["Response"]["AigcVideoTask"]["Output"]["FileInfos"][0]["MediaUrl"],
            signed)
        self.assertEqual(self.adapter.finalize("T1", query)["video_url"], signed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
