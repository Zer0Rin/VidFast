#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
vidfast_video.py 的离线 mock 测试：不发起真实网络请求，
通过替换 urllib.request.urlopen 验证请求体、上传流程与结果解析。
运行：python3 -B test_vidfast_video.py -v
"""

import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import vidfast_video as cv
from vidfast_registry import ModelRegistry


class FakeConn:
    def __init__(self, status=200, payload=None):
        self.status = status
        self._data = (json.dumps(payload).encode("utf-8")
                      if payload is not None else b"{}")

    def read(self, *a, **k):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def get_content_type(req):
    """urllib 会把 header 键存成首字母大写（Content-type），这里做大小写不敏感匹配。"""
    for k, v in req.headers.items():
        if k.lower() == "content-type":
            return v
    return ""


def patch_urlopen(post_payloads, get_payload=None, get_status=200):
    """post_payloads: 按顺序返回给每次 POST 的响应 dict；
    get_payload: 每次 GET 的响应 dict。"""
    def side_effect(req, timeout=None):
        if req.get_method() == "POST":
            return FakeConn(200, post_payloads.pop(0))
        return FakeConn(get_status, get_payload)
    patcher = mock.patch.object(cv.urllib.request, "urlopen", side_effect=side_effect)
    patcher.start()
    return patcher


def passthrough_media(assets, *_args, **_kwargs):
    return ({item["key"]: item["path"] for item in assets}, [])


class Base(unittest.TestCase):
    def setUp(self):
        self.client = cv.VidFastVideoClient(
            api_key="test-key", media_batch_preparer=passthrough_media)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.img = Path(self.tmp.name) / "ref.png"
        self.img.write_bytes(b"fake-png")
        self.aud = Path(self.tmp.name) / "voice.mp3"
        self.aud.write_bytes(b"fake-mp3")
        self.video = Path(self.tmp.name) / "reference.mp4"
        self.video.write_bytes(b"fake-mp4")
        self.addCleanup(mock.patch.stopall)

    def call_args(self, index=0):
        """第 index 次 urlopen 调用的 Request 对象。"""
        return cv.urllib.request.urlopen.call_args_list[index].args[0]

    def last_call(self):
        return cv.urllib.request.urlopen.call_args_list[-1].args[0]

    def json_body(self, req):
        return json.loads(req.data.decode("utf-8"))

    def multipart_request_json(self, req):
        marker = b'name="request"\r\nContent-Type: application/json\r\n\r\n'
        self.assertIn(marker, req.data)
        payload = req.data.split(marker, 1)[1].split(b"\r\n--", 1)[0]
        return json.loads(payload.decode("utf-8"))

    def n_calls(self):
        return len(cv.urllib.request.urlopen.call_args_list)


class SeedanceTests(Base):
    def test_text_only(self):
        patch_urlopen([{"id": "tsk-1"}], {
            "status": "succeeded",
            "content": {"video_url": "http://v/out.mp4"},
            "usage": {"completion_tokens": 100, "total_tokens": 100},
        })
        res = self.client.generate(model="seedance-2.0", prompt="你好",
                                   resolution="1080p", aspect_ratio="16:9",
                                   duration=5, generate_audio=True)
        self.assertTrue(res["success"])
        self.assertEqual(res["task_id"], "tsk-1")
        self.assertEqual(res["video_url"], "http://v/out.mp4")
        self.assertEqual(self.n_calls(), 2)  # 1 次创建 + 1 次查询
        body = self.json_body(self.call_args(0))
        self.assertEqual(body["content"], [{"type": "text", "text": "你好"}])
        self.assertEqual(body["resolution"], "1080p")
        self.assertEqual(body["ratio"], "16:9")
        self.assertEqual(body["duration"], 5)
        self.assertIs(body["generate_audio"], True)
        self.assertNotIn("watermark", body)

    def test_local_image_and_audio_uploads(self):
        patch_urlopen([
            {"Result": {"Id": "group-1"}},               # CreateAssetGroup
            {"Result": {"Id": "asset-img"}},             # 上传图片（multipart）
            {"Result": {"Id": "asset-au"}},              # 上传音频（multipart）
            {"id": "tsk-2"},                             # 创建任务
        ], {"status": "succeeded",
            "content": {"video_url": "http://v/x.mp4"}})
        res = self.client.generate(model="seedance-2.0", prompt="p",
                                   reference_images=[str(self.img)],
                                   reference_audios=[str(self.aud)])
        self.assertTrue(res["success"])
        self.assertEqual(self.n_calls(), 5)

        # 0: 建素材组
        self.assertIn("CreateAssetGroup", self.call_args(0).full_url)
        # 1: 图片 multipart 上传
        r1 = self.call_args(1)
        self.assertIn("multipart/form-data", get_content_type(r1))
        self.assertIn(b'name="file"', r1.data)
        self.assertIn(b'filename="ref.png"', r1.data)
        self.assertNotIn(b'"AssetType"', r1.data)
        # 2: 音频 multipart 上传
        r2 = self.call_args(2)
        self.assertIn(b'filename="voice.mp3"', r2.data)
        self.assertNotIn(b'"AssetType"', r2.data)
        # 3: 创建任务用 asset:// 地址
        body = self.json_body(self.call_args(3))
        items = body["content"]
        self.assertEqual(items[0], {"type": "text", "text": "p"})
        self.assertEqual(items[1], {"type": "image_url",
                                    "image_url": {"url": "asset://asset-img"},
                                    "role": "reference_image"})
        self.assertEqual(items[2], {"type": "audio_url",
                                    "audio_url": {"url": "asset://asset-au"},
                                    "role": "reference_audio"})
        self.assertEqual(body["resolution"], "720p")  # 默认
        self.assertEqual(body["ratio"], "adaptive")   # 默认

    def test_first_last_frame(self):
        patch_urlopen([
            {"Result": {"Id": "group-1"}},
            {"Result": {"Id": "asset-f"}},
            {"Result": {"Id": "asset-l"}},
            {"id": "tsk-3"},
        ], {"status": "succeeded", "content": {"video_url": "http://v/y.mp4"}})
        res = self.client.generate(model="seedance-2.0", prompt="p",
                                   first_frame=str(self.img),
                                   last_frame=str(self.img))
        body = self.json_body(self.call_args(3))
        roles = [c["role"] for c in body["content"] if c["type"] != "text"]
        self.assertEqual(roles, ["first_frame", "last_frame"])

    def test_reference_video_upload_and_mapping(self):
        patch_urlopen([
            {"Result": {"Id": "group-1"}},
            {"Result": {"Id": "asset-video"}},
            {"id": "tsk-video"},
        ], {"status": "succeeded",
            "content": {"video_url": "http://v/video.mp4"}})
        res = self.client.generate(
            model="seedance-2.0", prompt="p",
            reference_videos=[str(self.video)])
        self.assertTrue(res["success"])
        upload = self.call_args(1)
        self.assertIn(b'filename="reference.mp4"', upload.data)
        self.assertNotIn(b'"AssetType"', upload.data)
        item = self.json_body(self.call_args(2))["content"][1]
        self.assertEqual(item, {
            "type": "video_url",
            "video_url": {"url": "asset://asset-video"},
            "role": "reference_video",
        })

    def test_public_url_upload_keeps_asset_type(self):
        patch_urlopen([
            {"Result": {"Id": "group-url"}},
            {"Result": {"Id": "asset-url"}},
            {"id": "task-url"},
        ])
        result = self.client.generate(
            model="seedance-2.0", prompt="p",
            reference_images=["https://cdn.example/ref.png"], wait=False)
        self.assertEqual(result["task_id"], "task-url")
        self.assertEqual(self.json_body(self.call_args(1)), {
            "GroupId": "group-url", "AssetType": "Image",
            "URL": "https://cdn.example/ref.png",
        })

    def test_seedance_accepts_every_integer_duration_in_range(self):
        for duration in (4, 7, 11, 14, 15):
            with self.subTest(duration=duration):
                with mock.patch.object(
                        cv.urllib.request, "urlopen",
                        side_effect=lambda req, timeout=None: FakeConn(
                            200, {"id": f"task-{duration}"})):
                    result = self.client.generate(
                        model="seedance-2.0", prompt="p",
                        duration=duration, wait=False)
                    self.assertEqual(result["task_id"], f"task-{duration}")
                    self.assertEqual(
                        self.json_body(self.call_args(0))["duration"], duration)

    def test_duration_rejects_bool_float_and_numeric_string(self):
        for duration in (True, 4.5, "5"):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                self.client.generate(
                    model="seedance-2.0", prompt="p",
                    duration=duration, wait=False)

    def test_extract_error_handles_top_level_error_and_detail(self):
        self.assertEqual(self.client._extract_error({"error": "bad asset"}),
                         "bad asset")
        self.assertEqual(self.client._extract_error({
            "detail": [{"loc": ["body", "duration"],
                        "msg": "must be <= 15"}]}),
            "body.duration: must be <= 15")

    def test_extract_error_redacts_signed_urls_and_credentials(self):
        message = self.client._extract_error({
            "error": "fetch https://cdn.example/x.mp4?token=secret failed; "
                     "Authorization: Bearer hidden-value"})
        self.assertIn("https://cdn.example/x.mp4?[已隐藏]", message)
        self.assertNotIn("secret", message)
        self.assertNotIn("hidden-value", message)

    def test_extract_error_redacts_assignment_and_json_credentials_only(self):
        message = self.client._extract_error({
            "error": (
                "Authorization=Bearer equals-secret; "
                "{\"Authorization\":\"Bearer json-secret\"}; "
                "{\"api_key\":\"json-api-secret\"}; "
                "api-key='quoted-api-secret'; "
                "key = \"short-key-secret\"; "
                "ordinary key word remains visible")})
        for secret in (
                "equals-secret", "json-secret", "json-api-secret",
                "quoted-api-secret", "short-key-secret"):
            self.assertNotIn(secret, message)
        self.assertGreaterEqual(message.count("[已隐藏]"), 5)
        self.assertIn("ordinary key word remains visible", message)

    def test_http_error_retains_sanitized_structured_provider_fields(self):
        raw = json.dumps({
            "detail": [{
                "loc": ["body", "file"],
                "msg": "file size exceeds limit; fetch "
                       "https://cdn.example/x.bmp?token=secret",
                "type": "value_error.file_size",
            }],
        }).encode("utf-8")
        with self.assertRaises(cv.VidFastAPIError) as caught:
            self.client._check_response(400, raw)
        error = caught.exception
        self.assertEqual(error.http_status, 400)
        self.assertEqual(error.provider_code, "value_error.file_size")
        self.assertEqual(error.field_location, ("body", "file"))
        self.assertIn("file size exceeds limit", error.provider_message)
        self.assertNotIn("secret", error.provider_message)
        self.assertIn("HTTP 400", str(error))

    def test_response_error_envelope_is_redacted_in_public_exception_text(self):
        raw = json.dumps({
            "Response": {"Error": {
                "Code": "Rejected Authorization=Bearer equals-secret",
                "Message": (
                    "{\"Authorization\":\"Bearer json-secret\"}; "
                    "{\"api_key\":\"json-api-secret\"}; "
                    "Authorization: Bearer colon-secret"),
            }},
        }).encode("utf-8")
        with self.assertRaises(cv.VidFastAPIError) as caught:
            self.client._check_response(400, raw)
        rendered = str(caught.exception)
        self.assertIn("[已隐藏]", rendered)
        for secret in (
                "equals-secret", "json-secret", "json-api-secret",
                "colon-secret"):
            self.assertNotIn(secret, rendered)

    def test_structured_provider_metadata_keeps_numeric_code_and_location(self):
        raw = json.dumps({
            "error": {
                "Code": 41301,
                "Message": "file size exceeds limit",
                "Field": "file",
            },
        }).encode("utf-8")
        with self.assertRaises(cv.VidFastAPIError) as caught:
            self.client._check_response(400, raw)
        self.assertEqual(caught.exception.provider_code, "41301")
        self.assertEqual(caught.exception.field_location, ("file",))

    def test_seedance_http_error_names_creation_stage(self):
        error = urllib.error.HTTPError(
            "https://api.example/tasks", 400, "Bad Request", {},
            io.BytesIO(b'{"error":"unsupported field"}'))
        with mock.patch.object(cv.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(cv.VidFastAPIError) as cm:
                self.client.generate(
                    model="seedance-2.0", prompt="p", wait=False)
        self.assertIn("Seedance 创建视频任务失败", str(cm.exception))
        self.assertIn("unsupported field", str(cm.exception))

    def test_seedance_validation(self):
        with self.assertRaises(ValueError):
            self.client.generate(model="seedance-2.0", prompt="p",
                                 first_frame=str(self.img),
                                 reference_images=[str(self.img)])
        with self.assertRaises(ValueError):
            self.client.generate(model="seedance-2.0", prompt="p", duration=20)
        with self.assertRaises(ValueError):
            self.client.generate(model="seedance-2.0", prompt="p",
                                 resolution="2K")

    def test_api_error_message(self):
        err = urllib.error.HTTPError(
            "http://x", 400, "Bad Request", {}, io.BytesIO(
                json.dumps({"message": "当前视频任务过多，请等待已有任务完成后再试"},
                           ensure_ascii=False).encode("utf-8")))
        patcher = mock.patch.object(cv.urllib.request, "urlopen", side_effect=err)
        patcher.start()
        self.addCleanup(patcher.stop)
        with self.assertRaises(cv.VidFastAPIError) as cm:
            self.client.generate(model="seedance-2.0", prompt="p", wait=False)
        self.assertIn("当前视频任务过多", str(cm.exception))

    def test_timeout(self):
        patch_urlopen([{"id": "tsk-t"}], {
            "status": "running",
            "diagnostics": "api_key=timeout-secret " + "x" * 2000,
        })
        with mock.patch.object(cv.time, "time", side_effect=[0, 2]):
            res = self.client.generate(model="seedance-2.0", prompt="p",
                                       wait=True, timeout=1,
                                       poll_interval=0.1)
        self.assertFalse(res["success"])
        self.assertEqual(res["status"], "timeout")
        self.assertIsNone(res["raw"])
        self.assertNotIn("timeout-secret", json.dumps(res, ensure_ascii=False))

    def test_task_failed(self):
        patch_urlopen([{"id": "tsk-f"}],
                      {"status": "failed", "message": "内容安全审核未通过"})
        res = self.client.generate(model="seedance-2.0", prompt="p")
        self.assertFalse(res["success"])
        self.assertEqual(res["status"], "failed")
        self.assertIn("内容安全", res["error"])


class H3Tests(Base):
    @staticmethod
    def third_h3_registry():
        payload = json.loads(
            Path(__file__).with_name("model_registry.json").read_text(
                encoding="utf-8"))
        third = json.loads(json.dumps(payload["models"][1]))
        third["id"] = "h3-director"
        third["label"] = "H3 Director"
        bindings = {
            "duration": ("output_config", "Duration", "identity"),
            "resolution": ("output_config", "Resolution", "identity"),
            "aspect_ratio": ("output_config", "AspectRatio", "identity"),
            "generate_audio": (
                "output_config", "AudioGeneration", "enabled_disabled"),
            "enhance_prompt": ("top_level", "EnhancePrompt", "enabled_only"),
        }
        for parameter in third["parameters"]:
            location, provider_name, encoding = bindings[parameter["name"]]
            parameter["provider"] = {
                "location": location,
                "provider_name": provider_name,
                "encoding": encoding,
            }
        third["parameters"].extend((
            {
                "name": "camera_style", "label": "镜头风格",
                "type": "select", "default": "documentary",
                "options": ["cinematic", "documentary"],
                "provider": {
                    "location": "output_config",
                    "provider_name": "CameraStyle",
                    "encoding": "enum",
                    "values": {
                        "cinematic": "CINEMATIC",
                        "documentary": "DOCUMENTARY",
                    },
                },
            },
            {
                "name": "negative_prompt", "label": "负面提示词",
                "type": "text", "default": "",
                "provider": {
                    "location": "top_level",
                    "provider_name": "NegativePrompt",
                    "encoding": "identity",
                },
            },
        ))
        payload["models"].append(third)
        return ModelRegistry(payload)

    def assert_third_h3_bound_parameters(self, request):
        self.assertIn("NegativePrompt", request)
        self.assertIn("EnhancePrompt", request)
        self.assertIn("CameraStyle", request.get("OutputConfig", {}))
        self.assertEqual(request["NegativePrompt"], "no fog")
        self.assertEqual(request["EnhancePrompt"], "Enabled")
        self.assertEqual(request["OutputConfig"], {
            "StorageMode": "Permanent",
            "Duration": 7,
            "Resolution": "2K",
            "AspectRatio": "1:1",
            "AudioGeneration": "Disabled",
            "CameraStyle": "CINEMATIC",
        })

    def assert_third_h3_default_parameters(self, request):
        self.assertIn("NegativePrompt", request)
        self.assertEqual(request["NegativePrompt"], "")
        self.assertNotIn("EnhancePrompt", request)
        self.assertEqual(request["OutputConfig"], {
            "StorageMode": "Permanent",
            "Duration": 5,
            "Resolution": "768P",
            "AspectRatio": "16:9",
            "AudioGeneration": "Enabled",
            "CameraStyle": "DOCUMENTARY",
        })

    def test_third_h3_registered_parameters_reach_url_json_request(self):
        client = cv.VidFastVideoClient(
            api_key="test-key", registry=self.third_h3_registry(),
            media_batch_preparer=passthrough_media)
        patch_urlopen([{"Response": {"TaskId": "T-h3-url"}}])
        result = client.generate(
            model="h3-director", prompt="p",
            reference_images=["https://assets.example/reference.jpg"],
            duration=7, resolution="2k", aspect_ratio="1:1",
            generate_audio=False, enhance_prompt=True,
            parameters={
                "camera_style": "cinematic",
                "negative_prompt": "no fog",
            },
            wait=False)
        self.assertEqual(result["task_id"], "T-h3-url")
        request = self.json_body(self.call_args(0))
        self.assert_third_h3_bound_parameters(request)
        self.assertEqual(request["FileInfos"], [{
            "Type": "Url", "Category": "Image",
            "Url": "https://assets.example/reference.jpg",
            "Usage": "Reference",
        }])

    def test_third_h3_registered_parameters_reach_local_multipart_request(self):
        client = cv.VidFastVideoClient(
            api_key="test-key", registry=self.third_h3_registry(),
            media_batch_preparer=passthrough_media)
        patch_urlopen([{"Response": {"TaskId": "T-h3-local"}}])
        result = client.generate(
            model="h3-director", prompt="p",
            reference_images=[str(self.img)],
            duration=7, resolution="2k", aspect_ratio="1:1",
            generate_audio=False, enhance_prompt=True,
            parameters={
                "camera_style": "cinematic",
                "negative_prompt": "no fog",
            },
            wait=False)
        self.assertEqual(result["task_id"], "T-h3-local")
        request = self.multipart_request_json(self.call_args(0))
        self.assert_third_h3_bound_parameters(request)
        self.assertIn(b'name="files"', self.call_args(0).data)

    def test_third_h3_registered_defaults_reach_url_json_request(self):
        client = cv.VidFastVideoClient(
            api_key="test-key", registry=self.third_h3_registry(),
            media_batch_preparer=passthrough_media)
        patch_urlopen([{"Response": {"TaskId": "T-h3-default-url"}}])
        result = client.generate(
            model="h3-director", prompt="p",
            reference_images=["https://assets.example/reference.jpg"],
            wait=False)
        self.assertEqual(result["task_id"], "T-h3-default-url")
        request = self.json_body(self.call_args(0))
        self.assert_third_h3_default_parameters(request)

    def test_third_h3_registered_defaults_reach_local_multipart_request(self):
        client = cv.VidFastVideoClient(
            api_key="test-key", registry=self.third_h3_registry(),
            media_batch_preparer=passthrough_media)
        patch_urlopen([{"Response": {"TaskId": "T-h3-default-local"}}])
        result = client.generate(
            model="h3-director", prompt="p",
            reference_images=[str(self.img)], wait=False)
        self.assertEqual(result["task_id"], "T-h3-default-local")
        request = self.multipart_request_json(self.call_args(0))
        self.assert_third_h3_default_parameters(request)
        self.assertIn(b'name="files"', self.call_args(0).data)

    def test_finish_accepts_file_url_and_skips_empty_items(self):
        patch_urlopen([{"Response": {"TaskId": "T-file-url"}}], {
            "Response": {"AigcVideoTask": {
                "TaskId": "T-file-url", "Status": "FINISH", "ErrCode": 0,
                "Output": {"FileInfos": [
                    {"MediaUrl": ""},
                    {"FileUrl": "https://vod.example/result.mp4"},
                ]}}}})
        result = self.client.generate(model="minimax-h3", prompt="p")
        self.assertTrue(result["success"])
        self.assertEqual(result["video_url"], "https://vod.example/result.mp4")

    def test_finish_rejects_non_http_file_urls(self):
        patch_urlopen([{"Response": {"TaskId": "T-bad-url"}}], {
            "Response": {"AigcVideoTask": {
                "TaskId": "T-bad-url", "Status": "FINISH", "ErrCode": 0,
                "Output": {"FileInfos": [{"FileUrl": "file:///tmp/out.mp4"}]}}}})
        result = self.client.generate(model="minimax-h3", prompt="p")
        self.assertFalse(result["success"])
        self.assertIsNone(result["video_url"])

    def test_invalid_media_url_does_not_hide_valid_file_url(self):
        query = {"Response": {"AigcVideoTask": {
            "TaskId": "T-fallback", "Status": "FINISH", "ErrCode": 0,
            "Output": {"FileInfos": [{
                "MediaUrl": "pending", 
                "FileUrl": "https://vod.example/fallback.mp4",
            }]}}}}
        result = self.client._finalize("minimax-h3", "T-fallback", query)
        self.assertTrue(result["success"])
        self.assertEqual(
            result["video_url"], "https://vod.example/fallback.mp4")

    def test_on_task_runs_before_first_query(self):
        events = []
        finished = {
            "Response": {"AigcVideoTask": {
                "TaskId": "T-callback", "Status": "FINISH", "ErrCode": 0,
                "Output": {"FileInfos": [
                    {"FileUrl": "https://vod.example/callback.mp4"}]}}}}

        def query_after_callback(_model, _task_id):
            self.assertEqual(events, [("task", "T-callback")])
            events.append(("query", "T-callback"))
            return finished

        with mock.patch.object(
                self.client, "_h3_create_task", return_value="T-callback"), \
                mock.patch.object(
                    self.client, "query_task", side_effect=query_after_callback):
            result = self.client.generate(
                model="minimax-h3", prompt="p",
                on_task=lambda task_id: events.append(("task", task_id)))
        self.assertTrue(result["success"])
        self.assertEqual(events, [
            ("task", "T-callback"), ("query", "T-callback")])

    def test_url_mode(self):
        patch_urlopen([{"Response": {"TaskId": "T1"}}], {
            "Response": {"AigcVideoTask": {
                "TaskId": "T1", "Status": "FINISH", "ErrCode": 0,
                "Output": {
                    "FileInfos": [{"MediaUrl": "http://h3/out.mp4"}],
                    "Resolution": "768P",
                    "Usage": {"OutputSeconds": 10, "InputSeconds": 0,
                              "InputImageCount": 2},
                }}}})
        res = self.client.generate(model="minimax-h3", prompt="p",
                                   reference_images=["http://x/a.png"],
                                   reference_audios=["http://x/v.mp3"],
                                   resolution="768p", duration=10,
                                   generate_audio=True, aspect_ratio="9:16",
                                   enhance_prompt=True)
        self.assertTrue(res["success"])
        self.assertEqual(res["video_url"], "http://h3/out.mp4")
        self.assertEqual(res["usage"]["OutputSeconds"], 10)
        body = self.json_body(self.call_args(0))
        self.assertEqual(body["Prompt"], "p")
        self.assertEqual(body["EnhancePrompt"], "Enabled")
        self.assertEqual(body["FileInfos"], [
            {"Type": "Url", "Category": "Image", "Url": "http://x/a.png",
             "Usage": "Reference"},
            {"Type": "Url", "Category": "Audio", "Url": "http://x/v.mp3",
             "Usage": "Reference"},
        ])
        oc = body["OutputConfig"]
        self.assertEqual(oc["Resolution"], "768P")
        self.assertEqual(oc["Duration"], 10)
        self.assertEqual(oc["AudioGeneration"], "Enabled")
        self.assertEqual(oc["StorageMode"], "Permanent")
        self.assertEqual(oc["AspectRatio"], "9:16")

    def test_local_multipart(self):
        patch_urlopen([{"Response": {"TaskId": "T2"}}], {
            "Response": {"AigcVideoTask": {
                "TaskId": "T2", "Status": "FINISH", "ErrCode": 0,
                "Output": {"FileInfos": [{"MediaUrl": "http://h3/o2.mp4"}]}}}})
        # 首尾帧与参考图互斥：应直接抛错，且未发起任何请求
        with self.assertRaises(ValueError):
            self.client.generate(model="minimax-h3", prompt="p",
                                 first_frame=str(self.img),
                                 reference_images=[str(self.img)],
                                 reference_audios=[str(self.aud)])
        self.assertEqual(self.n_calls(), 0)

    def test_local_multipart_reference(self):
        patch_urlopen([{"Response": {"TaskId": "T3"}}], {
            "Response": {"AigcVideoTask": {
                "TaskId": "T3", "Status": "FINISH", "ErrCode": 0,
                "Output": {"FileInfos": [{"MediaUrl": "http://h3/o3.mp4"}]}}}})
        res = self.client.generate(model="minimax-h3", prompt="p",
                                   reference_images=[str(self.img)],
                                   reference_audios=[str(self.aud)])
        self.assertTrue(res["success"])
        req = self.call_args(0)
        self.assertIn("multipart/form-data", get_content_type(req))
        # request JSON 字段
        self.assertIn(b'name="request"', req.data)
        self.assertIn(b'"Prompt": "p"', req.data)
        self.assertIn(b'"StorageMode": "Permanent"', req.data)
        # 文件分片
        self.assertIn(b'name="files"', req.data)
        self.assertIn(b'filename="ref.png"', req.data)
        self.assertIn(b'name="reference_audio"', req.data)
        self.assertIn(b'filename="voice.mp3"', req.data)

    def test_local_reference_video_and_audio(self):
        patch_urlopen([{"Response": {"TaskId": "T-video"}}], {
            "Response": {"AigcVideoTask": {
                "TaskId": "T-video", "Status": "FINISH", "ErrCode": 0,
                "Output": {"FileInfos": [{"MediaUrl": "http://h3/video.mp4"}]}}}})
        res = self.client.generate(
            model="minimax-h3", prompt="p",
            reference_videos=[str(self.video)],
            reference_audios=[str(self.aud)])
        self.assertTrue(res["success"])
        req = self.call_args(0)
        self.assertIn(b'name="reference_video"', req.data)
        self.assertIn(b'filename="reference.mp4"', req.data)
        self.assertIn(b'name="reference_audio"', req.data)

    def test_url_reference_video_mapping(self):
        patch_urlopen([{"Response": {"TaskId": "T-url-video"}}], {
            "Response": {"AigcVideoTask": {
                "TaskId": "T-url-video", "Status": "FINISH", "ErrCode": 0,
                "Output": {"FileInfos": [{"MediaUrl": "http://h3/video.mp4"}]}}}})
        self.client.generate(
            model="minimax-h3", prompt="p",
            reference_videos=["https://example.com/reference.mp4"])
        body = self.json_body(self.call_args(0))
        self.assertEqual(body["FileInfos"], [{
            "Type": "Url", "Category": "Video",
            "Url": "https://example.com/reference.mp4", "Usage": "Reference",
        }])

    def test_h3_validation(self):
        with self.assertRaises(ValueError):
            self.client.generate(model="minimax-h3", prompt="p",
                                 reference_audios=[str(self.aud)])  # 不能只传音频
        with self.assertRaises(ValueError):
            self.client.generate(model="minimax-h3", prompt="p",
                                 first_frame=str(self.img),
                                 reference_audios=[str(self.aud)])
        with self.assertRaises(ValueError):
            self.client.generate(model="minimax-h3", prompt="p",
                                 reference_images=["http://x/a.png", str(self.img)])  # 混合
        with self.assertRaises(ValueError):
            self.client.generate(model="minimax-h3", prompt="p",
                                 resolution="720P")

    def test_h3_error_envelope(self):
        patch_urlopen([{"Response": {"TaskId": "T4"}}], {
            "Response": {"AigcVideoTask": {
                "TaskId": "T4", "Status": "FINISH", "ErrCode": 70000,
                "ErrCodeExt": "InternalError",
                "Message": "task failed with status: FAIL, message: output new_sensitive",
            }}})
        res = self.client.generate(model="minimax-h3", prompt="p")
        self.assertFalse(res["success"])
        self.assertIn("new_sensitive", res["error"])


class ValidationTests(Base):
    def assert_local_validation_error(self, model, **kwargs):
        with mock.patch.object(
                cv.urllib.request, "urlopen",
                side_effect=AssertionError("不应发起网络请求")):
            with self.assertRaises(ValueError):
                self.client.generate(model=model, prompt="p", wait=False, **kwargs)

    def test_reference_image_limit(self):
        self.assert_local_validation_error(
            "minimax-h3",
            reference_images=[f"https://example.com/{i}.png" for i in range(10)])

    def test_reference_video_limit(self):
        self.assert_local_validation_error(
            "minimax-h3",
            reference_videos=[f"https://example.com/{i}.mp4" for i in range(4)])

    def test_reference_audio_limit(self):
        self.assert_local_validation_error(
            "minimax-h3",
            reference_images=["https://example.com/a.png"],
            reference_audios=[f"https://example.com/{i}.mp3" for i in range(4)])

    def test_h3_mixed_reference_total_limit(self):
        self.assert_local_validation_error(
            "minimax-h3",
            reference_images=[f"https://example.com/{i}.png" for i in range(8)],
            reference_videos=[f"https://example.com/{i}.mp4" for i in range(3)],
            reference_audios=[f"https://example.com/{i}.mp3" for i in range(2)])

    def test_first_and_last_frame_are_single_inputs(self):
        self.assert_local_validation_error(
            "minimax-h3", first_frame=[str(self.img), str(self.img)])
        self.assert_local_validation_error(
            "seedance-2.0", last_frame=[str(self.img), str(self.img)])

    def test_seedance_visual_modes_are_mutually_exclusive(self):
        self.assert_local_validation_error(
            "seedance-2.0", first_frame=str(self.img),
            reference_videos=[str(self.video)])
        self.assert_local_validation_error(
            "seedance-2.0", reference_images=[str(self.img)],
            reference_videos=[str(self.video)])

    def test_h3_prompt_limit(self):
        with mock.patch.object(
                cv.urllib.request, "urlopen",
                side_effect=AssertionError("不应发起网络请求")):
            with self.assertRaises(ValueError):
                self.client.generate(model="minimax-h3", prompt="字" * 7001,
                                     wait=False)

    def test_h3_audio_can_pair_with_video(self):
        patch_urlopen([{"Response": {"TaskId": "T-audio-video"}}])
        res = self.client.generate(
            model="minimax-h3", prompt="p",
            reference_videos=["https://example.com/a.mp4"],
            reference_audios=["https://example.com/a.mp3"], wait=False)
        self.assertEqual(res["task_id"], "T-audio-video")

    def test_local_extension_must_match_category(self):
        self.assert_local_validation_error(
            "minimax-h3", reference_videos=[str(self.img)])

    def test_h3_rejects_local_webp_but_seedance_accepts_registered_webp(self):
        webp = Path(self.tmp.name) / "reference.webp"
        webp.write_bytes(b"fake-webp")
        self.assert_local_validation_error(
            "minimax-h3", reference_images=[str(webp)])
        patch_urlopen([{"Result": {"Id": "group-webp"}},
                       {"Result": {"Id": "asset-webp"}},
                       {"id": "task-webp"}])
        result = self.client.generate(
            model="seedance-2.0", prompt="p",
            reference_images=[str(webp)], wait=False)
        self.assertEqual(result["task_id"], "task-webp")

    def test_h3_local_video_size_limit(self):
        too_large = Path(self.tmp.name) / "large.mp4"
        with open(too_large, "wb") as f:
            f.truncate(50 * 1024 * 1024 + 1)
        self.assert_local_validation_error(
            "minimax-h3", reference_videos=[str(too_large)])

    def test_storage_mode_is_validated_for_library_callers(self):
        self.assert_local_validation_error(
            "minimax-h3", storage_mode="Forever")

    def test_polling_values_must_be_positive(self):
        self.assert_local_validation_error(
            "minimax-h3", timeout=0)
        self.assert_local_validation_error(
            "seedance-2.0", poll_interval=0)


class AdapterIntegrationTests(Base):
    def test_client_builds_and_caches_registered_adapter(self):
        first = self.client._adapter("seedance-2.0")
        second = self.client._adapter("seedance-2.0")
        self.assertIs(first, second)
        self.assertEqual(first.model_id, "seedance-2.0")

    def test_generate_delegates_task_creation_to_adapter(self):
        adapter = mock.Mock()
        adapter.create_task.return_value = "task-adapter"
        with mock.patch.object(self.client, "_adapter", return_value=adapter):
            result = self.client.generate(
                model="seedance-2.0", prompt="p", duration=7,
                resolution="1080p", aspect_ratio="16:9",
                generate_audio=True, watermark=False,
                callback_url="https://callback.example/done", wait=False)
        self.assertEqual(result["task_id"], "task-adapter")
        kwargs = adapter.create_task.call_args.kwargs
        self.assertEqual(kwargs["prompt"], "p")
        self.assertEqual(kwargs["resolution"], "1080p")
        self.assertEqual(kwargs["ratio"], "16:9")
        self.assertEqual(kwargs["duration"], 7)
        self.assertIs(kwargs["generate_audio"], True)
        self.assertIs(kwargs["watermark"], False)
        self.assertEqual(kwargs["callback_url"],
                         "https://callback.example/done")
        self.assertEqual(kwargs["model_id"], "seedance-2.0")
        self.assertEqual(kwargs["parameters"]["duration"], 7)

    def test_query_task_delegates_to_adapter(self):
        adapter = mock.Mock()
        adapter.query_task.return_value = {"status": "running"}
        with mock.patch.object(self.client, "_adapter", return_value=adapter):
            result = self.client.query_task("seedance-2.0", "task-1")
        self.assertEqual(result, {"status": "running"})
        adapter.query_task.assert_called_once_with("task-1")

    def test_third_same_protocol_model_uses_injected_registry_and_adapter(self):
        payload = json.loads(
            Path(__file__).with_name("model_registry.json").read_text(
                encoding="utf-8"))
        third = json.loads(json.dumps(payload["models"][0]))
        third["id"] = "seedance-pro"
        third["label"] = "Seedance Pro"
        third["parameters"].append({
            "name": "style_note", "label": "风格", "type": "text",
            "default": "clean",
        })
        payload["models"].append(third)
        try:
            client = cv.VidFastVideoClient(
                api_key="test-key", registry=ModelRegistry(payload))
        except TypeError as exc:
            self.fail(f"client must accept an injected registry: {exc}")
        adapter = mock.Mock()
        adapter.create_task.return_value = "task-pro"
        with mock.patch.object(client, "_adapter", return_value=adapter):
            result = client.generate(
                "seedance-pro", "p", wait=False,
                parameters={"style_note": "cinematic"})
        self.assertEqual(result["task_id"], "task-pro")
        self.assertEqual(adapter.create_task.call_args.kwargs["model_id"],
                         "seedance-pro")
        self.assertEqual(
            adapter.create_task.call_args.kwargs["parameters"]["style_note"],
            "cinematic")

    def test_injected_registry_extension_is_used_for_local_asset_type(self):
        payload = json.loads(
            Path(__file__).with_name("model_registry.json").read_text(
                encoding="utf-8"))
        payload["models"][0]["assets"]["image"]["extensions"] = [".custom"]
        registry = ModelRegistry(payload)
        custom_image = Path(self.tmp.name) / "reference.custom"
        custom_image.write_bytes(b"offline fixture")
        client = cv.VidFastVideoClient(
            api_key="test-key", registry=registry,
            media_batch_preparer=passthrough_media)
        adapter = mock.Mock()
        adapter.create_task.return_value = "task-custom-extension"
        with mock.patch.object(client, "_adapter", return_value=adapter):
            result = client.generate(
                "seedance-2.0", "p", reference_images=[str(custom_image)],
                wait=False)
        self.assertEqual(result["task_id"], "task-custom-extension")

    def test_public_api_uses_shared_media_preflight_and_cleans_task_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.png"
            source.write_bytes(b"offline fixture")
            seen = []

            def prepare(assets, rule_resolver, work_dir, output_resolution,
                        output_aspect_ratio=None, **_kwargs):
                seen.append((assets, rule_resolver, Path(work_dir),
                             output_resolution, output_aspect_ratio))
                prepared = Path(work_dir) / "prepared.jpg"
                prepared.parent.mkdir(parents=True, exist_ok=True)
                prepared.write_bytes(b"prepared")
                return ({assets[0]["key"]: str(prepared)}, [])

            adapter = mock.Mock()
            adapter.create_task.return_value = "task-media"
            try:
                client = cv.VidFastVideoClient(
                    api_key="test-key", media_work_root=root,
                    media_batch_preparer=prepare)
            except TypeError as exc:
                self.fail(f"client must share media preflight: {exc}")
            with mock.patch.object(client, "_adapter", return_value=adapter):
                result = client.generate(
                    "seedance-2.0", "p", reference_images=[str(source)],
                    resolution="1080p", aspect_ratio="16:9", wait=False)
            self.assertEqual(result["task_id"], "task-media")
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0][3:], ("1080p", "16:9"))
            uploaded = adapter.create_task.call_args.kwargs["reference_images"]
            self.assertEqual(Path(uploaded[0]).name, "prepared.jpg")
            self.assertEqual(
                [path for path in root.iterdir()
                 if path.name.startswith("vidfast-video-")], [])

    def test_cleanup_warning_keeps_paid_task_id_and_hides_local_path(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.png"
            source.write_bytes(b"offline fixture")
            adapter = mock.Mock()
            adapter.create_task.return_value = "task-paid"
            try:
                client = cv.VidFastVideoClient(
                    api_key="test-key", media_work_root=Path(directory),
                    media_batch_preparer=lambda assets, *_args, **_kwargs: (
                        {item["key"]: item["path"] for item in assets}, []))
            except TypeError as exc:
                self.fail(f"client must expose safe media cleanup: {exc}")
            with mock.patch.object(client, "_adapter", return_value=adapter), \
                    mock.patch("vidfast_video.cleanup_task_workspace",
                               return_value="本地临时文件清理失败，请稍后重试",
                               create=True):
                result = client.generate(
                    "seedance-2.0", "p", reference_images=[str(source)],
                    wait=False)
        self.assertEqual(result["task_id"], "task-paid")
        self.assertEqual(
            result["cleanup_warning"], "本地临时文件清理失败，请稍后重试")
        self.assertNotIn("/private/", json.dumps(result, ensure_ascii=False))

    def test_cleanup_failure_is_visible_when_submission_also_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.png"
            source.write_bytes(b"offline fixture")
            adapter = mock.Mock()
            adapter.create_task.side_effect = cv.AdapterError("平台拒绝")
            client = cv.VidFastVideoClient(
                api_key="test-key", media_work_root=Path(directory),
                media_batch_preparer=lambda assets, *_args, **_kwargs: (
                    {item["key"]: item["path"] for item in assets}, []))
            with mock.patch.object(client, "_adapter", return_value=adapter), \
                    mock.patch(
                        "vidfast_video.cleanup_task_workspace",
                        return_value="本地临时文件清理失败，请稍后重试"):
                with self.assertRaises(cv.VidFastAPIError) as caught:
                    client.generate(
                        "seedance-2.0", "p",
                        reference_images=[str(source)], wait=False)
        self.assertIn("本地临时文件清理失败", str(caught.exception))
        self.assertNotIn(directory, str(caught.exception))


class ResultTests(Base):
    def test_seedance_running_is_pending(self):
        result = self.client._finalize(
            "seedance-2.0", "tsk-running", {"status": "running"})
        self.assertIsNone(result["success"])
        self.assertIsNone(result["error"])

    def test_h3_running_is_pending(self):
        result = self.client._finalize("minimax-h3", "T-running", {
            "Response": {"AigcVideoTask": {
                "TaskId": "T-running", "Status": "RUNNING", "ErrCode": 0}}})
        self.assertIsNone(result["success"])
        self.assertIsNone(result["error"])

    def test_seedance_success_without_video_url_is_failure(self):
        result = self.client._finalize(
            "seedance-2.0", "tsk-no-url", {"status": "succeeded"})
        self.assertFalse(result["success"])
        self.assertIn("视频地址", result["error"])

    def test_h3_finish_without_video_url_is_failure(self):
        result = self.client._finalize("minimax-h3", "T-no-url", {
            "Response": {"AigcVideoTask": {
                "TaskId": "T-no-url", "Status": "FINISH", "ErrCode": 0}}})
        self.assertFalse(result["success"])
        self.assertIn("视频地址", result["error"])

    def test_malformed_h3_response_is_terminal_protocol_error(self):
        malformed = {"Response": {"RequestId": "r"}}
        self.assertTrue(self.client._is_terminal("minimax-h3", malformed))
        result = self.client._finalize("minimax-h3", "T-bad", malformed)
        self.assertFalse(result["success"])
        self.assertIn("响应格式", result["error"])


class CLITests(unittest.TestCase):
    def test_generate_failure_exit_code(self):
        failed = {
            "success": False, "model": "seedance-2.0", "task_id": "t",
            "status": "failed", "video_url": None, "usage": None,
            "error": "内容安全审核未通过", "raw": {},
        }
        with mock.patch.object(cv, "VidFastVideoClient") as client_cls, \
                mock.patch("builtins.input", return_value="y"), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            client_cls.return_value.generate.return_value = failed
            code = cv.main([
                "--api-key", "test-key", "generate",
                "--model", "seedance-2.0", "--prompt", "p",
            ])
        self.assertEqual(code, 1)

    def test_generate_cancel_does_not_submit(self):
        with mock.patch.object(cv, "VidFastVideoClient") as client_cls, \
                mock.patch("builtins.input", return_value="n"), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            code = cv.main([
                "--api-key", "test-key", "generate",
                "--model", "seedance-2.0", "--prompt", "p",
            ])
        self.assertEqual(code, 0)
        client_cls.return_value.generate.assert_not_called()

    def test_generate_yes_submits_without_prompting(self):
        submitted = {
            "success": None, "model": "minimax-h3", "task_id": "T1",
            "status": "submitted", "video_url": None, "usage": None,
            "error": None, "raw": None,
        }
        with mock.patch.object(cv, "VidFastVideoClient") as client_cls, \
                mock.patch("builtins.input",
                           side_effect=AssertionError("不应询问确认")), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            client_cls.return_value.generate.return_value = submitted
            code = cv.main([
                "--api-key", "test-key", "generate", "--yes", "--no-wait",
                "--model", "minimax-h3", "--prompt", "p",
                "--reference-video", "https://example.com/a.mp4",
            ])
        self.assertEqual(code, 0)
        kwargs = client_cls.return_value.generate.call_args.kwargs
        self.assertEqual(kwargs["reference_videos"],
                         ["https://example.com/a.mp4"])


class CredentialTests(unittest.TestCase):
    def test_explicit_key_precedes_environment_and_keychain(self):
        with mock.patch.dict(os.environ, {cv.API_KEY_ENV: "env-key"}), \
                mock.patch.object(cv, "load_keychain_api_key",
                                  return_value="keychain-key") as load:
            client = cv.VidFastVideoClient(api_key="explicit-key")
        self.assertEqual(client.api_key, "explicit-key")
        load.assert_not_called()

    def test_environment_key_precedes_keychain(self):
        with mock.patch.dict(os.environ, {cv.API_KEY_ENV: "env-key"}), \
                mock.patch.object(cv, "load_keychain_api_key",
                                  return_value="keychain-key") as load:
            client = cv.VidFastVideoClient()
        self.assertEqual(client.api_key, "env-key")
        load.assert_not_called()

    def test_keychain_is_fallback(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(cv, "load_keychain_api_key",
                                  return_value="keychain-key") as load:
            client = cv.VidFastVideoClient()
        self.assertEqual(client.api_key, "keychain-key")
        load.assert_called_once_with()

    def test_configure_saves_hidden_key_without_printing_it(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(cv.getpass, "getpass", return_value="secret-key"), \
                mock.patch.object(cv, "save_keychain_api_key") as save, \
                mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            code = cv.main(["configure"])
        self.assertEqual(code, 0)
        save.assert_called_once_with("secret-key")
        self.assertNotIn("secret-key", stdout.getvalue() + stderr.getvalue())

    def test_configure_rejects_empty_key(self):
        with mock.patch.object(cv.getpass, "getpass", return_value="   "), \
                mock.patch.object(cv, "save_keychain_api_key") as save, \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            code = cv.main(["configure"])
        self.assertEqual(code, 1)
        save.assert_not_called()

    def test_keychain_read_uses_argument_list_without_shell(self):
        completed = mock.Mock(returncode=0, stdout="stored-key\n")
        with mock.patch.object(cv.sys, "platform", "darwin"), \
                mock.patch.object(cv.getpass, "getuser", return_value="alice"), \
                mock.patch.object(cv.subprocess, "run", return_value=completed) as run:
            value = cv.load_keychain_api_key()
        self.assertEqual(value, "stored-key")
        args, kwargs = run.call_args
        self.assertEqual(args[0][:2], ["security", "find-generic-password"])
        self.assertNotIn("shell", kwargs)


class WizardTests(unittest.TestCase):
    class FakeClient:
        def __init__(self):
            self.generate_calls = []
            self.download_calls = []

        def generate(self, **kwargs):
            self.generate_calls.append(kwargs)
            return {
                "success": True, "model": kwargs["model"], "task_id": "T-wizard",
                "status": "FINISH", "video_url": "https://example.com/out.mp4",
                "usage": {}, "error": None, "raw": {},
            }

        def download_video(self, url, path):
            self.download_calls.append((url, path))
            return path

    @staticmethod
    def input_sequence(values):
        answers = iter(values)
        return lambda _prompt="": next(answers)

    def test_wizard_cancel_does_not_create_client_or_task(self):
        # Seedance、纯文本、默认输出设置，最后取消。
        answers = [
            "1", "一只猫", "0", "",  # 模型、Prompt、纯文本、参考音频结束
            "5", "720p", "16:9", "", "", "n",
        ]
        output = io.StringIO()
        with mock.patch.object(
                cv, "VidFastVideoClient",
                side_effect=AssertionError("取消时不应创建客户端")):
            code = cv.run_wizard(
                input_fn=self.input_sequence(answers), output=output)
        self.assertEqual(code, 0)
        self.assertIn("已取消", output.getvalue())

    def test_h3_wizard_collects_video_and_audio(self):
        client = self.FakeClient()
        answers = [
            "2", "镜头跟随人物", "2", "",                    # model/prompt/reference/图片结束
            "/tmp/ref.mp4", "", "/tmp/ref.mp3", "",        # 视频、音频
            "10", "2K", "9:16", "y", "y", "result.mp4", "y",
        ]
        code = cv.run_wizard(
            client=client, input_fn=self.input_sequence(answers),
            output=io.StringIO())
        self.assertEqual(code, 0)
        call = client.generate_calls[0]
        self.assertEqual(call["model"], "minimax-h3")
        self.assertEqual(call["reference_videos"], ["/tmp/ref.mp4"])
        self.assertEqual(call["reference_audios"], ["/tmp/ref.mp3"])
        self.assertEqual(call["resolution"], "2K")
        self.assertTrue(call["generate_audio"])
        self.assertTrue(call["enhance_prompt"])
        self.assertEqual(client.download_calls[0][1], "result.mp4")

    def test_h3_wizard_prints_cost_estimate(self):
        answers = ["2", "p", "0", "10", "768P", "16:9", "n", "n", "", "n"]
        output = io.StringIO()
        code = cv.run_wizard(
            input_fn=self.input_sequence(answers), output=output)
        self.assertEqual(code, 0)
        self.assertIn("¥5.00", output.getvalue())


class DownloadTests(unittest.TestCase):
    class ChunkedResponse:
        status = 200

        def __init__(self, chunks):
            self.chunks = iter(chunks)

        def read(self, _size=-1):
            value = next(self.chunks, b"")
            if isinstance(value, Exception):
                raise value
            return value

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_download_command_does_not_require_api_key(self):
        target = str(Path(self.tmp.name) / "out.mp4")
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(cv, "VidFastVideoClient",
                                  side_effect=AssertionError("不应创建 API 客户端")), \
                mock.patch.object(cv, "download_video_url",
                                  return_value=target) as download, \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            code = cv.main([
                "download", "--url", "https://example.com/video.mp4",
                "--save", target,
            ])
        self.assertEqual(code, 0)
        download.assert_called_once_with("https://example.com/video.mp4", target)

    def test_successful_download_uses_part_file_then_replaces(self):
        target = Path(self.tmp.name) / "out.mp4"
        response = self.ChunkedResponse([b"abc", b"def", b""])
        with mock.patch.object(cv.urllib.request, "urlopen", return_value=response):
            saved = cv.download_video_url(
                "https://example.com/video.mp4", str(target), chunk_size=3)
        self.assertEqual(saved, str(target))
        self.assertEqual(target.read_bytes(), b"abcdef")
        self.assertFalse(Path(str(target) + ".part").exists())

    def test_failed_download_removes_part_file(self):
        target = Path(self.tmp.name) / "out.mp4"
        response = self.ChunkedResponse([
            b"partial", urllib.error.URLError("connection reset")])
        with mock.patch.object(cv.urllib.request, "urlopen", return_value=response):
            with self.assertRaises(cv.VidFastAPIError):
                cv.download_video_url(
                    "https://example.com/video.mp4", str(target), chunk_size=3)
        self.assertFalse(target.exists())
        self.assertFalse(Path(str(target) + ".part").exists())

    def test_download_directory_error_is_normalized(self):
        target = Path(self.tmp.name) / "missing" / "out.mp4"
        with mock.patch.object(cv.Path, "mkdir", side_effect=OSError("denied")):
            with self.assertRaises(cv.VidFastAPIError) as cm:
                cv.download_video_url(
                    "https://example.com/video.mp4", str(target))
        self.assertIn("下载失败", str(cm.exception))

    def test_download_rejects_userinfo_and_non_http_urls_before_network(self):
        target = str(Path(self.tmp.name) / "out.mp4")
        for value in (
                "https://user:secret@example.com/video.mp4",
                "javascript:alert(1)", "file:///private/tmp/video.mp4"):
            with self.subTest(value=value), \
                    mock.patch.object(
                        cv.urllib.request, "urlopen",
                        side_effect=AssertionError("不应发起网络请求")):
                with self.assertRaises(ValueError):
                    cv.download_video_url(value, target)


class MultipartSecurityTests(unittest.TestCase):
    def test_filename_cannot_inject_multipart_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'bad"\r\nInjected.mp4'
            path.write_bytes(b"video")
            part = cv._file_part(str(path))
            body, _ = cv._build_multipart([("reference_video", part)])
        header = body.split(b"\r\n\r\n", 1)[0]
        self.assertNotIn(b"\r\nInjected", header)
        self.assertNotIn(b'filename="bad"', header)


if __name__ == "__main__":
    unittest.main(verbosity=2)
