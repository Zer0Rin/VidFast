#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VidFast 本地 WebUI 的离线测试。"""

import base64
import http.client
import io
import json
import shutil
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from vidfast_settings import LocalSettingsStore, normalize_base_url
from vidfast_capabilities import CapabilityStore
from vidfast_registry import ModelRegistry
from vidfast_media import MediaError
from vidfast_probe import (
    ProbeAuthenticationError,
    ProbeCacheError,
    ProbeCancelled,
    ProbeInconclusive,
    ProbeResult,
)
from vidfast_video import DEFAULT_BASE_URL, VidFastAPIError, VidFastVideoClient
from vidfast_comfyui import ComfyUIError
from vidfast_webui import (
    _build_parser,
    _server_url,
    _validate_bind_host,
    JobStore,
    WebUIApp,
    WebUIError,
    create_server,
    normalize_mentions,
    run_server,
    sanitize_output_name,
    validate_job_request,
)


class RegistryIntegrationTests(unittest.TestCase):
    def custom_registry(self):
        path = Path(__file__).with_name("model_registry.json")
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["models"][0]["parameters"][0]["max"] = 9
        multipart = payload["models"][0]["assets"]["image"]["transports"]["multipart"]
        multipart["hard_bytes"] = 1234
        multipart["safe_bytes"] = 1234
        multipart["auto_optimize_bytes"] = 1234
        return ModelRegistry(payload)

    def test_validation_reads_duration_from_injected_registry(self):
        payload = {
            "model": "seedance-2.0", "prompt": "p", "assets": [],
            "duration": 10, "resolution": "720p", "aspect_ratio": "adaptive",
            "generate_audio": False, "watermark": False,
        }
        with self.assertRaisesRegex(WebUIError, "4–9"):
            validate_job_request(payload, registry=self.custom_registry())

    def test_bootstrap_returns_registered_parameter_definitions(self):
        app = WebUIApp(output_root=Path(tempfile.mkdtemp()),
                       registry=self.custom_registry(), key_loader=lambda: None)
        self.addCleanup(app.release_instance_lock)
        model = app.bootstrap()["models"][0]
        self.assertEqual(model["parameters"][0]["max"], 9)

    def test_registered_parameter_can_extend_seedance_without_literal_model_rule(self):
        path = Path(__file__).with_name("model_registry.json")
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["models"][0]["parameters"].append({
            "name": "enhance_prompt", "label": "提示词增强",
            "type": "boolean", "default": False,
        })
        request = {
            "model": "seedance-2.0", "prompt": "p", "assets": [],
            "enhance_prompt": True,
        }
        result = validate_job_request(request, registry=ModelRegistry(payload))
        self.assertIs(result["enhance_prompt"], True)

    def test_registered_text_parameters_reject_non_string_payloads(self):
        path = Path(__file__).with_name("model_registry.json")
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["models"][0]["parameters"].extend((
            {"name": "style_note", "label": "风格", "type": "text",
             "default": ""},
            {"name": "director_note", "label": "导演备注",
             "type": "textarea", "default": ""},
        ))
        registry = ModelRegistry(payload)
        for field, value in (("style_note", {"secret": "object"}),
                             ("director_note", ["not", "text"])):
            with self.subTest(field=field):
                request = {
                    "model": "seedance-2.0", "prompt": "p", "assets": [],
                    field: value,
                }
                with self.assertRaisesRegex(WebUIError, "必须是字符串"):
                    validate_job_request(request, registry=registry)

    def test_undeclared_parameter_is_rejected_from_injected_registry(self):
        path = Path(__file__).with_name("model_registry.json")
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["models"][0]["parameters"] = [
            parameter for parameter in payload["models"][0]["parameters"]
            if parameter["name"] != "watermark"]
        request = {
            "model": "seedance-2.0", "prompt": "p", "assets": [],
            "watermark": True,
        }
        with self.assertRaisesRegex(WebUIError, "watermark"):
            validate_job_request(request, registry=ModelRegistry(payload))

    def test_multipart_limit_and_extensions_use_injected_registry(self):
        path = Path(__file__).with_name("model_registry.json")
        payload = json.loads(path.read_text(encoding="utf-8"))
        multipart = payload["models"][0]["assets"]["image"]["transports"]["multipart"]
        multipart["hard_bytes"] = 1234
        multipart["safe_bytes"] = 1234
        multipart["auto_optimize_bytes"] = 1234
        payload["models"][0]["assets"]["image"]["extensions"] = [".custom"]
        app = WebUIApp(output_root=Path(tempfile.mkdtemp()),
                       registry=ModelRegistry(payload), key_loader=lambda: None)
        self.addCleanup(app.release_instance_lock)
        boundary = "----RegistryIntegration"
        request = {
            "model": "seedance-2.0", "prompt": "p",
            "assets": [{"field_id": "image", "label": "图片 1",
                        "kind": "image", "role": "reference",
                        "name": "registered.custom"}],
        }
        body = b"".join((
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="request"\r\n',
            b"Content-Type: application/json\r\n\r\n",
            json.dumps(request).encode(), b"\r\n",
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="image"; filename="registered.custom"\r\n',
            b"Content-Type: application/octet-stream\r\n\r\n", b"x" * 1235, b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ))
        def reject_with_injected_rule(
                path, rule, _work_dir, _resolution,
                output_aspect_ratio=None):
            self.assertEqual(rule["transport"]["hard_bytes"], 1234)
            self.assertEqual(rule["extensions"], [".custom"])
            if Path(path).stat().st_size > rule["transport"]["hard_bytes"]:
                raise MediaError("图片文件大小超过模型允许上限")

        with mock.patch(
                "vidfast_webui.prepare_image",
                side_effect=reject_with_injected_rule):
            with self.assertRaisesRegex(WebUIError, "超过"):
                app.create_job(f"multipart/form-data; boundary={boundary}", body)

    def test_matching_manual_capability_overrides_only_image_multipart_rule(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            capabilities = CapabilityStore(root / "capabilities.json", clock=lambda: 321)
            capabilities.put("https://probe.example/v1", "seedance-2.0",
                             "multipart", "image", 5000000, 4000000)
            capabilities.put("https://probe.example/v1", "seedance-2.0",
                             "url", "image", 30000000, 24000000)
            app = WebUIApp(
                output_root=root / "output", base_url="https://probe.example/v1/",
                capability_store=capabilities, key_loader=lambda: None)
            self.addCleanup(app.release_instance_lock)
            effective = app.effective_file_rule("seedance-2.0", "image")
            self.assertEqual(effective["transport"], {
                "hard_bytes": 5000000, "safe_bytes": 4000000,
                "auto_optimize_bytes": 4000000,
                "auto_optimize_inclusive": True, "source": "manual_probe",
                "checked_at": 321,
            })
            self.assertEqual(
                app.effective_file_rule("seedance-2.0", "video")["transport"]["source"],
                "documentation")

    def test_image_preflight_uses_base_url_captured_for_the_task(self):
        class DeferredThread:
            def __init__(self, target, daemon):
                self.target = target

            def start(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            capabilities = CapabilityStore(root / "capabilities.json")
            capabilities.put("https://first.example/v1", "seedance-2.0",
                             "multipart", "image", 4500000, 3500000)
            app = WebUIApp(
                output_root=root / "output", base_url="https://first.example/v1",
                capability_store=capabilities, key_loader=lambda: None,
                thread_factory=DeferredThread)
            self.addCleanup(app.release_instance_lock)
            boundary = "----CapabilityRule"
            body = b"".join((
                f"--{boundary}\r\n".encode(),
                b'Content-Disposition: form-data; name="request"\r\n',
                b"Content-Type: application/json\r\n\r\n",
                json.dumps({
                    "model": "seedance-2.0", "prompt": "p",
                    "assets": [{"field_id": "image", "label": "图片 1",
                                "kind": "image", "role": "reference",
                                "name": "face.png"}],
                }).encode(), b"\r\n",
                f"--{boundary}\r\n".encode(),
                b'Content-Disposition: form-data; name="image"; filename="face.png"\r\n',
                b"Content-Type: image/png\r\n\r\n", b"image", b"\r\n",
                f"--{boundary}--\r\n".encode(),
            ))
            seen_rules = []

            def fake_prepare_image(
                    path, rule, _work_dir, _resolution,
                    output_aspect_ratio=None):
                seen_rules.append(rule)
                app._base_url = "https://later.example/v1"
                return type("Prepared", (), {
                    "path": Path(path),
                    "public_dict": lambda self: {"changed": False, "notices": []},
                })()

            with mock.patch("vidfast_webui.prepare_image", side_effect=fake_prepare_image):
                job_id = app.create_job(
                    f"multipart/form-data; boundary={boundary}", body)
            record = app.jobs.get(job_id)
            self.addCleanup(shutil.rmtree, record["_upload_dir"], ignore_errors=True)
            self.assertEqual(seen_rules[0]["transport"]["hard_bytes"], 4500000)
            self.assertEqual(seen_rules[0]["transport"]["safe_bytes"], 3500000)
            self.assertEqual(record["base_url"], "https://first.example/v1")

    def test_worker_forwards_all_registered_parameters_for_third_protocol_model(self):
        payload = self.custom_registry()._payload
        third = json.loads(json.dumps(payload["models"][0]))
        third["id"] = "seedance-pro"
        third["label"] = "Seedance Pro"
        third["parameters"].append({
            "name": "style_note", "label": "风格", "type": "text",
            "default": "clean",
        })
        payload["models"].append(third)
        registry = ModelRegistry(payload)
        calls = []

        class DeferredThread:
            instances = []

            def __init__(self, target=None, daemon=None):
                self.target = target
                self.__class__.instances.append(self)

            def start(self):
                pass

        class Client:
            def generate(self, **kwargs):
                calls.append(kwargs)
                return {
                    "success": False, "task_id": "task-3",
                    "status": "failed", "error": "offline",
                    "video_url": None, "usage": None,
                }

        with tempfile.TemporaryDirectory() as directory:
            app = WebUIApp(
                output_root=Path(directory) / "output", registry=registry,
                key_loader=lambda: "configured", client_factory=lambda: Client(),
                thread_factory=DeferredThread)
            self.addCleanup(app.release_instance_lock)
            request = validate_job_request({
                "model": "seedance-pro", "prompt": "p", "assets": [],
                "style_note": "cinematic",
            }, registry=registry)
            upload_dir = Path(directory) / "upload"
            upload_dir.mkdir()
            app.start_job(request, {}, upload_dir)
            DeferredThread.instances[-1].target()
        self.assertEqual(calls[0]["model"], "seedance-pro")
        self.assertIn("parameters", calls[0])
        self.assertEqual(calls[0]["parameters"]["style_note"], "cinematic")


class BaseURLSettingsTests(unittest.TestCase):
    def test_normalize_base_url_accepts_http_and_https_and_strips_trailing_slash(self):
        self.assertEqual(
            normalize_base_url(" https://api.example.com/video/ "),
            "https://api.example.com/video")
        self.assertEqual(normalize_base_url("http://127.0.0.1:9000/v1"),
                         "http://127.0.0.1:9000/v1")

    def test_normalize_base_url_rejects_unsafe_or_ambiguous_forms(self):
        invalid = (
            "", "api.example.com/v1", "ftp://api.example.com/v1",
            "https:///missing-host", "https://user:pass@example.com/v1",
            "https://api.example.com/v1?token=x",
            "https://api.example.com/v1#fragment",
        )
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_base_url(value)

    def test_store_uses_default_then_persists_owner_only_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            store = LocalSettingsStore(path, "https://default.example/v1")
            self.assertEqual(store.get_base_url(), "https://default.example/v1")
            self.assertEqual(store.set_base_url("https://custom.example/root/"),
                             "https://custom.example/root")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload, {
                "version": 1, "base_url": "https://custom.example/root"})
            self.assertNotIn("key", path.read_text(encoding="utf-8").lower())
            restarted = LocalSettingsStore(path, "https://default.example/v1")
            self.assertEqual(restarted.get_base_url(),
                             "https://custom.example/root")

    def test_store_invalid_file_falls_back_with_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text('{"version":1,"base_url":"file:///tmp/x"}',
                            encoding="utf-8")
            store = LocalSettingsStore(path, "https://default.example/v1")
            self.assertEqual(store.get_base_url(), "https://default.example/v1")
            self.assertTrue(store.load_warning)

    def test_webui_base_url_priority_is_explicit_env_saved_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = LocalSettingsStore(
                root / "settings.json", "https://default.example/video")
            settings.set_base_url("https://saved.example/video")
            app = WebUIApp(output_root=root / "saved", settings_store=settings)
            self.addCleanup(app.release_instance_lock)
            self.assertEqual(app.current_base_url(),
                             "https://saved.example/video")

            with mock.patch.dict(
                    "os.environ", {"VIDFAST_BASE_URL":
                                   "https://env.example/video"}):
                env_app = WebUIApp(
                    output_root=root / "env", settings_store=settings)
            self.addCleanup(env_app.release_instance_lock)
            self.assertEqual(env_app.current_base_url(),
                             "https://env.example/video")

            explicit = WebUIApp(
                output_root=root / "explicit", settings_store=settings,
                base_url="https://explicit.example/video")
            self.addCleanup(explicit.release_instance_lock)
            self.assertEqual(explicit.current_base_url(),
                             "https://explicit.example/video")

    def test_parser_accepts_initial_base_url(self):
        args = _build_parser().parse_args([
            "--base-url", "https://cli.example/video"])
        self.assertEqual(args.base_url, "https://cli.example/video")


class DomainTests(unittest.TestCase):
    def base_payload(self, **updates):
        payload = {
            "model": "minimax-h3",
            "prompt": "让 @图片 1 跟随 @视频 1 的动作",
            "duration": 5,
            "resolution": "768P",
            "aspect_ratio": "16:9",
            "generate_audio": True,
            "enhance_prompt": False,
            "save_name": "result.mp4",
            "assets": [
                {"field_id": "asset-image", "label": "图片 1",
                 "kind": "image", "role": "reference", "name": "face.png"},
                {"field_id": "asset-video", "label": "视频 1",
                 "kind": "video", "role": "reference", "name": "move.mp4"},
            ],
        }
        payload.update(updates)
        return payload

    def test_mentions_are_normalized(self):
        result = normalize_mentions(
            "让 @图片 1 跟随 @视频 2，并听 @音频 3",
            {"图片 1", "视频 2", "音频 3"})
        self.assertEqual(result, "让 图片 1 跟随 视频 2，并听 音频 3")

    def test_missing_mention_is_rejected(self):
        with self.assertRaises(WebUIError) as cm:
            normalize_mentions("使用 @图片 9", {"图片 1"})
        self.assertEqual(cm.exception.code, "invalid_reference")
        self.assertIn("图片 9", str(cm.exception))

    def test_valid_request_is_normalized(self):
        result = validate_job_request(self.base_payload())
        self.assertEqual(result["prompt"], "让 图片 1 跟随 视频 1 的动作")
        self.assertEqual(result["groups"]["reference_images"], ["asset-image"])
        self.assertEqual(result["groups"]["reference_videos"], ["asset-video"])
        self.assertEqual(result["save_name"], "result.mp4")

    def test_duplicate_labels_and_wrong_label_type_are_rejected(self):
        duplicate = self.base_payload(assets=[
            {"field_id": "a", "label": "图片 1", "kind": "image",
             "role": "reference", "name": "a.png"},
            {"field_id": "b", "label": "图片 1", "kind": "image",
             "role": "reference", "name": "b.png"},
        ])
        with self.assertRaises(WebUIError):
            validate_job_request(duplicate)

        wrong_type = self.base_payload(assets=[
            {"field_id": "a", "label": "视频 1", "kind": "image",
             "role": "reference", "name": "a.png"},
        ], prompt="p")
        with self.assertRaises(WebUIError):
            validate_job_request(wrong_type)

    def test_count_limits_are_enforced(self):
        assets = [
            {"field_id": f"v{i}", "label": f"视频 {i}", "kind": "video",
             "role": "reference", "name": f"{i}.mp4"}
            for i in range(1, 5)
        ]
        with self.assertRaises(WebUIError) as cm:
            validate_job_request(self.base_payload(assets=assets, prompt="p"))
        self.assertIn("参考视频最多 3", str(cm.exception))

    def test_h3_audio_requires_reference_image_or_video(self):
        audio = [{"field_id": "a", "label": "音频 1", "kind": "audio",
                  "role": "reference", "name": "voice.mp3"}]
        with self.assertRaises(WebUIError) as cm:
            validate_job_request(self.base_payload(assets=audio, prompt="p"))
        self.assertIn("音频", str(cm.exception))

    def test_first_last_frame_conflicts_with_h3_reference_mode(self):
        assets = [
            {"field_id": "first", "label": "图片 1", "kind": "image",
             "role": "first_frame", "name": "first.png"},
            {"field_id": "video", "label": "视频 1", "kind": "video",
             "role": "reference", "name": "move.mp4"},
        ]
        with self.assertRaises(WebUIError) as cm:
            validate_job_request(self.base_payload(assets=assets, prompt="p"))
        self.assertIn("互斥", str(cm.exception))

    def test_only_one_first_frame_is_allowed(self):
        assets = [
            {"field_id": "a", "label": "图片 1", "kind": "image",
             "role": "first_frame", "name": "a.png"},
            {"field_id": "b", "label": "图片 2", "kind": "image",
             "role": "first_frame", "name": "b.png"},
        ]
        with self.assertRaises(WebUIError):
            validate_job_request(self.base_payload(assets=assets, prompt="p"))

    def test_output_name_is_reduced_to_safe_mp4_basename(self):
        self.assertEqual(sanitize_output_name("../../我的 视频!!.mov"),
                         "我的_视频.mp4")
        self.assertEqual(sanitize_output_name(""), "vidfast-video.mp4")

    def test_invalid_scalar_types_are_validation_errors(self):
        for updates in (
                {"duration": "five"},
                {"duration": []},
                {"enhance_prompt": "yes"}):
            with self.subTest(updates=updates):
                with self.assertRaises(WebUIError) as cm:
                    validate_job_request(self.base_payload(**updates))
                self.assertEqual(cm.exception.code, "validation_error")
                self.assertEqual(cm.exception.status, 400)

    def test_seedance_accepts_watermark_and_rejects_h3_enhancement(self):
        payload = self.base_payload(
            model="seedance-2.0", prompt="p", assets=[],
            resolution="4k", aspect_ratio="adaptive",
            duration=13, watermark=True)
        payload.pop("enhance_prompt")
        result = validate_job_request(payload)
        self.assertEqual(result["duration"], 13)
        self.assertIs(result["watermark"], True)
        with self.assertRaises(WebUIError):
            validate_job_request(dict(payload, enhance_prompt=False))

    def test_h3_accepts_enhancement_and_rejects_seedance_watermark(self):
        payload = self.base_payload(duration=9, enhance_prompt=True)
        result = validate_job_request(payload)
        self.assertEqual(result["duration"], 9)
        self.assertIs(result["enhance_prompt"], True)
        with self.assertRaises(WebUIError):
            validate_job_request(dict(payload, watermark=False))

    def test_h3_sixth_image_requires_explicit_cost_confirmation(self):
        assets = [{
            "field_id": f"i{index}", "label": f"图片 {index}",
            "kind": "image", "role": "reference", "name": f"{index}.jpg",
        } for index in range(1, 7)]
        payload = self.base_payload(prompt="p", assets=assets)
        with self.assertRaisesRegex(WebUIError, "第 6 张"):
            validate_job_request(payload)
        payload["confirm_extra_image_cost"] = True
        self.assertTrue(
            validate_job_request(payload)["confirm_extra_image_cost"])

    def test_cost_confirmation_must_be_a_boolean(self):
        with self.assertRaisesRegex(WebUIError, "确认"):
            validate_job_request(self.base_payload(
                confirm_extra_image_cost="yes"))

    def test_both_models_accept_arbitrary_integer_duration_in_range(self):
        for model, resolution, ratio in (
                ("seedance-2.0", "720p", "adaptive"),
                ("minimax-h3", "768P", "16:9")):
            for duration in (4, 7, 11, 14, 15):
                payload = self.base_payload(
                    model=model, prompt="p", assets=[], duration=duration,
                    resolution=resolution, aspect_ratio=ratio)
                if model == "seedance-2.0":
                    payload.pop("enhance_prompt")
                    payload["watermark"] = False
                self.assertEqual(validate_job_request(payload)["duration"],
                                 duration)

    def test_job_store_keeps_latest_hundred(self):
        store = JobStore(limit=100)
        for index in range(101):
            store.put(str(index), {"status": "queued", "index": index})
        self.assertIsNone(store.get("0"))
        self.assertEqual(store.get("100")["index"], 100)

    def test_job_store_update_preserves_existing_fields(self):
        store = JobStore()
        store.put("job", {"status": "queued", "model": "minimax-h3"})
        result = store.update("job", status="running")
        self.assertEqual(result, {"status": "running", "model": "minimax-h3"})


class WebUIAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = WebUIApp(
            output_root=Path(self.tmp.name), key_loader=lambda: None)
        self.addCleanup(self.app.release_instance_lock)

    def test_public_media_report_never_contains_temporary_path(self):
        report = {
            "changed": True,
            "path": "/private/tmp/prepared/image.jpg",
            "source_path": "/private/tmp/source/image.png",
            "before": {
                "format": "png", "bytes": 8000000, "width": 2048,
                "height": 2048, "has_alpha": False,
                "path": "/private/tmp/source/image.png",
            },
            "after": {
                "format": "jpeg", "bytes": 3900000, "width": 2048,
                "height": 2048, "has_alpha": False,
                "path": "/private/tmp/prepared/image.jpg",
            },
            "quality": 85,
            "notices": [{
                "level": "warning", "code": "large_file",
                "message": "文件较大", "path": "/private/tmp/source/image.png",
            }],
        }
        public = self.app._public_media_report("图片 1", report)
        serialized = json.dumps(public, ensure_ascii=False)
        self.assertNotIn("path", serialized)
        self.assertNotIn("/private/tmp", serialized)
        self.assertEqual(public["label"], "图片 1")

    def test_redacted_response_error_stays_safe_in_history_and_public_job(self):
        client = VidFastVideoClient(api_key="test-key")
        raw = json.dumps({
            "Response": {"Error": {
                "Code": "Denied Authorization=Bearer equals-secret",
                "Message": (
                    "{\"Authorization\":\"Bearer json-secret\"}; "
                    "{\"api_key\":\"json-api-secret\"}; "
                    "Authorization: Bearer colon-secret"),
            }},
        }).encode("utf-8")
        with self.assertRaises(VidFastAPIError) as caught:
            client._check_response(400, raw)
        self.app._put_job("redacted-job", {
            "status": "failed",
            "model": "seedance-2.0",
            "error": str(caught.exception),
        })
        persisted = self.app.history.path.read_text(encoding="utf-8")
        public_json = json.dumps(
            self.app.public_job("redacted-job"), ensure_ascii=False)
        for serialized in (persisted, public_json):
            self.assertIn("[已隐藏]", serialized)
            for secret in (
                    "equals-secret", "json-secret", "json-api-secret",
                    "colon-secret"):
                self.assertNotIn(secret, serialized)

    def test_public_job_defensively_whitelists_and_sanitizes_runtime_record(self):
        self.app.jobs.put("runtime-job", {
            "status": "failed",
            "model": "seedance-2.0",
            "source_url": (
                "https://vod.example/out.mp4?token=runtime-secret#player"),
            "usage": {"OutputSeconds": 5, "api_key": "usage-secret"},
            "raw": {"Authorization": "Bearer raw-secret"},
            "_request": {"api_key": "request-secret"},
        })

        public = self.app.public_job("runtime-job")
        serialized = json.dumps(public, ensure_ascii=False)
        self.assertEqual(public["source_url"], "https://vod.example/out.mp4")
        self.assertEqual(public["usage"], {"OutputSeconds": 5})
        self.assertNotIn("raw", public)
        for secret in ("runtime-secret", "usage-secret", "raw-secret",
                       "request-secret"):
            self.assertNotIn(secret, serialized)

    def test_canvas_call_preserves_comfyui_validation_error(self):
        def fail():
            raise ComfyUIError(
                "invalid_graph", "连接的素材数量与工作流素材输入数量不一致")

        with self.assertRaises(WebUIError) as caught:
            self.app.canvas_call(fail)
        self.assertEqual(caught.exception.code, "invalid_graph")
        self.assertEqual(caught.exception.status, 400)
        self.assertIn("素材数量", str(caught.exception))


class HTTPBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.saved_keys = []
        self.app = WebUIApp(
            web_root=Path(__file__).with_name("webui"),
            output_root=Path(tempfile.mkdtemp(prefix="vidfast-webui-output-")),
            key_loader=lambda: None,
            key_saver=self.saved_keys.append,
        )
        self.server = create_server("127.0.0.1", 0, self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        result = (response.status, dict(response.getheaders()), data)
        connection.close()
        return result

    def get_json(self, path, headers=None):
        status, response_headers, raw = self.request("GET", path, headers=headers)
        return status, response_headers, json.loads(raw.decode("utf-8"))

    def post_json(self, path, payload, token=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-VidFast-Session"] = token
        return self.request(
            "POST", path, json.dumps(payload).encode("utf-8"), headers)

    def test_bootstrap_reports_configuration_without_key_value(self):
        status, headers, payload = self.get_json("/api/bootstrap")
        self.assertEqual(status, 200)
        self.assertFalse(payload["configured"])
        self.assertTrue(payload["session_token"])
        self.assertNotIn("api_key", json.dumps(payload))
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_security_headers_block_cross_origin_framing(self):
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("frame-ancestors 'none'",
                      headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_json_input_rejects_nan_and_infinity_constants(self):
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant):
                raw = ('{"base_url": ' + constant + '}').encode("utf-8")
                status, _, response = self.request(
                    "POST", "/api/config", raw, {
                        "Content-Type": "application/json",
                        "X-VidFast-Session": self.app.session_token,
                    })
                self.assertEqual(status, 400)
                self.assertEqual(
                    json.loads(response)["error"]["code"], "invalid_json")

    def test_json_output_never_serializes_nonfinite_numbers(self):
        original = self.app.bootstrap
        self.app.bootstrap = lambda: {"unsafe": float("nan")}
        try:
            status, _, raw = self.request("GET", "/api/bootstrap")
        finally:
            self.app.bootstrap = original
        self.assertEqual(status, 500)
        self.assertNotIn(b"NaN", raw)
        self.assertEqual(json.loads(raw)["error"]["code"], "server_error")

    def test_bootstrap_exposes_base_url_but_never_key(self):
        payload = self.app.bootstrap()
        self.assertEqual(payload["base_url"], DEFAULT_BASE_URL)
        self.assertNotIn("api_key", json.dumps(payload))

    def test_config_post_updates_url_and_optional_key_without_echo(self):
        status, _, raw = self.post_json(
            "/api/config",
            {"base_url": "https://other.example/video/",
             "api_key": "new-secret"},
            token=self.app.session_token)
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["base_url"], "https://other.example/video")
        self.assertNotIn(b"new-secret", raw)
        self.assertEqual(self.saved_keys, ["new-secret"])

    def test_first_config_requires_key_but_later_url_change_does_not(self):
        status, _, raw = self.post_json(
            "/api/config", {"base_url": "https://other.example/video"},
            token=self.app.session_token)
        self.assertEqual(status, 400)
        self.assertIn("API Key", json.loads(raw)["error"]["message"])

        self.app.save_key("existing-key")
        status, _, raw = self.post_json(
            "/api/config", {"base_url": "https://later.example/video"},
            token=self.app.session_token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["base_url"],
                         "https://later.example/video")

    def test_key_post_requires_session(self):
        status, _, raw = self.post_json("/api/key", {"api_key": "secret-key"})
        self.assertEqual(status, 403)
        self.assertNotIn(b"secret-key", raw)
        self.assertEqual(self.saved_keys, [])

    def test_key_post_saves_without_echoing_secret(self):
        status, _, raw = self.post_json(
            "/api/key", {"api_key": "secret-key"}, token=self.app.session_token)
        self.assertEqual(status, 200)
        self.assertEqual(self.saved_keys, ["secret-key"])
        self.assertNotIn(b"secret-key", raw)
        self.assertEqual(json.loads(raw), {"configured": True})

    def test_empty_key_is_rejected(self):
        status, _, raw = self.post_json(
            "/api/key", {"api_key": "  "}, token=self.app.session_token)
        self.assertEqual(status, 400)
        self.assertIn("不能为空", json.loads(raw)["error"]["message"])

    def test_wrong_host_is_rejected(self):
        status, _, raw = self.request(
            "GET", "/api/bootstrap", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        self.assertIn(b"invalid_host", raw)

    def test_static_files_have_fixed_routes_and_types(self):
        cases = {
            "/": "text/html",
            "/style.css": "text/css",
            "/app.js": "text/javascript",
        }
        for path, expected_type in cases.items():
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertIn(expected_type, headers["Content-Type"])
                self.assertTrue(body)

    def test_favicon_probe_is_silent(self):
        status, headers, body = self.request("GET", "/favicon.ico")
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")
        self.assertIn("image/x-icon", headers["Content-Type"])

    def test_path_traversal_is_not_served(self):
        status, _, _ = self.request("GET", "/../vidfast_video.py")
        self.assertEqual(status, 404)


class CanvasHTTPTests(unittest.TestCase):
    class DeferredThread:
        instances = []

        def __init__(self, target=None, daemon=None):
            self.target = target
            self.daemon = daemon
            self.started = False
            self.__class__.instances.append(self)

        def start(self):
            self.started = True

    PNG = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4nGNgYAAAAAMA"
        "ASsJTYQAAAAASUVORK5CYII=")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        web_root = root / "web"
        (web_root / "canvas" / "assets").mkdir(parents=True)
        (web_root / "index.html").write_text("quick", encoding="utf-8")
        (web_root / "style.css").write_text("body{}", encoding="utf-8")
        (web_root / "app.js").write_text("", encoding="utf-8")
        (web_root / "canvas" / "index.html").write_text(
            '<script type="module" src="/canvas/assets/app.js"></script>',
            encoding="utf-8")
        (web_root / "canvas" / "assets" / "app.js").write_text(
            "document.body.dataset.ready='1'", encoding="utf-8")
        self.DeferredThread.instances = []
        self.app = WebUIApp(
            web_root=web_root,
            output_root=root / "output",
            key_loader=lambda: "configured",
            thread_factory=self.DeferredThread,
        )
        self.server = create_server("127.0.0.1", 0, self.app)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def request(self, method, path, body=None, token=True, headers=None):
        request_headers = dict(headers or {})
        if token:
            request_headers["X-VidFast-Session"] = self.app.session_token
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=5)
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        raw = response.read()
        result = response.status, dict(response.getheaders()), raw
        connection.close()
        return result

    def json_request(self, method, path, payload=None, token=True, headers=None):
        request_headers = {"Content-Type": "application/json"}
        request_headers.update(headers or {})
        body = json.dumps(payload if payload is not None else {}).encode("utf-8")
        status, response_headers, raw = self.request(
            method, path, body, token=token, headers=request_headers)
        parsed = json.loads(raw.decode("utf-8")) if raw else None
        return status, response_headers, parsed

    @staticmethod
    def asset_multipart(project_id, filename, content_type, data):
        boundary = "----VidFastCanvasAsset"
        chunks = [
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="project_id"\r\n\r\n',
            project_id.encode(), b"\r\n",
            f"--{boundary}\r\n".encode(),
            (f'Content-Disposition: form-data; name="file"; '
             f'filename="{filename}"\r\n').encode(),
            f"Content-Type: {content_type}\r\n\r\n".encode(),
            data, b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        return b"".join(chunks), f"multipart/form-data; boundary={boundary}"

    def test_canvas_bootstrap_static_path_and_scoped_csp(self):
        status, _, payload = self.json_request(
            "GET", "/api/canvas/bootstrap", token=False)
        self.assertEqual(status, 200)
        self.assertEqual(payload["session_token"], self.app.session_token)
        self.assertNotIn("projects", payload)

        status, _, payload = self.json_request(
            "GET", "/api/canvas/bootstrap")
        self.assertEqual(status, 200)
        self.assertEqual(payload["projects"][0]["id"], "default")
        status, _, payload = self.json_request(
            "GET", "/api/canvas/assets", token=False)
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "invalid_session")

        status, headers, body = self.request("GET", "/", token=False)
        self.assertEqual((status, body), (200, b"quick"))
        self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        status, headers, body = self.request("GET", "/canvas/", token=False)
        self.assertEqual(status, 200)
        self.assertIn(b"/canvas/assets/app.js", body)
        csp = headers["Content-Security-Policy"]
        self.assertIn("style-src 'self' 'unsafe-inline'", csp)
        self.assertIn("script-src 'self'", csp)
        status, _, _ = self.request(
            "GET", "/canvas/../../vidfast_webui.py", token=False)
        self.assertEqual(status, 404)

    def test_all_canvas_writes_require_session_and_host_is_checked(self):
        routes = (
            ("POST", "/api/canvas/projects"),
            ("PUT", "/api/canvas/projects/default"),
            ("POST", "/api/canvas/projects/default/trash"),
            ("POST", "/api/canvas/projects/default/restore"),
            ("DELETE", "/api/canvas/projects/default"),
            ("POST", "/api/canvas/canvases"),
            ("PUT", "/api/canvas/canvases/c1"),
            ("POST", "/api/canvas/canvases/c1/duplicate"),
            ("POST", "/api/canvas/canvases/c1/rename"),
            ("POST", "/api/canvas/canvases/c1/move"),
            ("POST", "/api/canvas/canvases/c1/patch"),
            ("POST", "/api/canvas/canvases/c1/trash"),
            ("POST", "/api/canvas/canvases/c1/restore"),
            ("DELETE", "/api/canvas/canvases/c1"),
            ("POST", "/api/canvas/assets"),
            ("POST", "/api/canvas/assets/a1/trash"),
            ("POST", "/api/canvas/assets/a1/restore"),
            ("POST", "/api/canvas/assets/a1/rename"),
            ("POST", "/api/canvas/assets/a1/move"),
            ("DELETE", "/api/canvas/assets/a1"),
            ("POST", "/api/canvas/codex/requests"),
            ("POST", "/api/canvas/codex/requests/c1/r1/claim"),
            ("POST", "/api/canvas/codex/requests/c1/r1/fail"),
            ("POST", "/api/canvas/codex/requests/c1/r1/cancel"),
            ("POST", "/api/canvas/codex/requests/c1/r1/publish"),
            ("POST", "/api/canvas/comfyui/workflows"),
            ("POST", "/api/canvas/workflows/export"),
            ("POST", "/api/canvas/workflows/import"),
            ("PUT", "/api/canvas/comfyui/config"),
            ("PUT", "/api/canvas/llm/config"),
            ("POST", "/api/canvas/llm/run"),
            ("POST", "/api/canvas/runs/prepare"),
            ("POST", "/api/canvas/runs/submit"),
            ("POST", "/api/canvas/canvases/c1/results"),
        )
        for method, path in routes:
            with self.subTest(method=method, path=path):
                status, _, payload = self.json_request(
                    method, path, token=False)
                self.assertEqual(status, 403)
                self.assertEqual(payload["error"]["code"], "invalid_session")

        status, _, payload = self.json_request(
            "GET", "/api/canvas/bootstrap", token=False,
            headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "invalid_host")

    def test_native_llm_config_and_run_routes_are_private_and_return_saved_canvas(self):
        calls = []

        class FakeNativeLLM:
            def public_config(self):
                return {
                    "name": "本地测试 LLM", "base_url": "http://llm.test/v1",
                    "models": ["demo-chat"], "default_model": "demo-chat",
                    "configured": True,
                }

            def configure(self, payload):
                calls.append(("configure", payload))
                return self.public_config()

            def run(self, canvas_id, node_id=None):
                calls.append(("run", canvas_id, node_id))
                return {
                    "run_id": "run-1", "result_node_id": "result-1",
                    "text": "原生回复", "model": "demo-chat", "usage": None,
                    "canvas": {"id": canvas_id, "revision": 3, "nodes": []},
                }

        self.app.native_llm_service = FakeNativeLLM()
        status, _, bootstrap = self.json_request("GET", "/api/canvas/bootstrap")
        self.assertEqual(status, 200)
        self.assertEqual(bootstrap["llm_provider"]["default_model"], "demo-chat")
        self.assertNotIn("api_key", json.dumps(bootstrap).lower())

        config = {
            "name": "本地测试 LLM", "base_url": "http://llm.test/v1",
            "models": ["demo-chat"], "default_model": "demo-chat",
            "api_key": "secret",
        }
        status, _, public = self.json_request(
            "PUT", "/api/canvas/llm/config", config)
        self.assertEqual((status, public["configured"]), (200, True))
        self.assertNotIn("secret", json.dumps(public))

        status, _, result = self.json_request(
            "POST", "/api/canvas/llm/run",
            {"canvas_id": "canvas-1", "node_id": "llm-1"})
        self.assertEqual((status, result["text"]), (200, "原生回复"))
        self.assertEqual(result["canvas"]["revision"], 3)
        self.assertEqual(calls, [
            ("configure", config), ("run", "canvas-1", "llm-1"),
        ])

    def test_project_canvas_and_asset_lifecycle_with_conflict(self):
        status, _, project = self.json_request(
            "POST", "/api/canvas/projects", {"name": "广告镜头"})
        self.assertEqual(status, 201)
        project_id = project["id"]
        status, _, project = self.json_request(
            "PUT", f"/api/canvas/projects/{project_id}", {"name": "产品镜头"})
        self.assertEqual((status, project["name"]), (200, "产品镜头"))

        status, _, canvas = self.json_request(
            "POST", "/api/canvas/canvases",
            {"project_id": "default", "title": "主画布", "kind": "smart"})
        self.assertEqual(status, 201)
        self.assertEqual(canvas["kind"], "smart")
        canvas_id = canvas["id"]
        status, _, canvas = self.json_request(
            "POST", f"/api/canvas/canvases/{canvas_id}/rename",
            {"base_revision": 0, "title": "新主画布"})
        self.assertEqual((status, canvas["title"]), (200, "新主画布"))
        status, _, canvas = self.json_request(
            "POST", f"/api/canvas/canvases/{canvas_id}/move",
            {"base_revision": 1, "project_id": project_id})
        self.assertEqual((status, canvas["project_id"]), (200, project_id))
        status, _, canvas = self.json_request(
            "POST", f"/api/canvas/canvases/{canvas_id}/move",
            {"base_revision": 2, "project_id": "default"})
        self.assertEqual((status, canvas["revision"]), (200, 3))
        document = {
            "title": "主画布", "nodes": [], "edges": [],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        }
        status, _, saved = self.json_request(
            "PUT", f"/api/canvas/canvases/{canvas_id}",
            {"base_revision": 3, "document": document})
        self.assertEqual((status, saved["revision"]), (200, 4))
        status, _, conflict = self.json_request(
            "PUT", f"/api/canvas/canvases/{canvas_id}",
            {"base_revision": 3, "document": dict(document, title="stale")})
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"]["code"], "canvas_conflict")
        self.assertEqual(conflict["error"]["latest"]["title"], "主画布")
        self.assertNotIn("api_key", json.dumps(conflict).lower())
        status, _, fetched = self.json_request(
            "GET", f"/api/canvas/canvases/{canvas_id}")
        self.assertEqual((status, fetched["revision"]), (200, 4))
        status, _, copied = self.json_request(
            "POST", f"/api/canvas/canvases/{canvas_id}/duplicate",
            {"title": "副本"})
        self.assertEqual(status, 201)
        status, _, _ = self.json_request(
            "POST", f"/api/canvas/canvases/{copied['id']}/trash")
        self.assertEqual(status, 200)
        status, _, _ = self.json_request(
            "DELETE", f"/api/canvas/canvases/{copied['id']}")
        self.assertEqual(status, 204)
        status, _, _ = self.json_request(
            "POST", f"/api/canvas/canvases/{canvas_id}/trash")
        self.assertEqual(status, 200)
        status, _, restored = self.json_request(
            "POST", f"/api/canvas/canvases/{canvas_id}/restore")
        self.assertEqual((status, restored["deleted_at"]), (200, None))

        body, content_type = self.asset_multipart(
            "default", "pixel.png", "image/png", self.PNG)
        status, _, raw = self.request(
            "POST", "/api/canvas/assets", body,
            headers={"Content-Type": content_type})
        self.assertEqual(status, 201)
        asset = json.loads(raw.decode("utf-8"))
        asset_id = asset["id"]
        status, _, asset = self.json_request(
            "POST", f"/api/canvas/assets/{asset_id}/rename",
            {"display_name": "角色参考.png"})
        self.assertEqual((status, asset["display_name"]), (200, "角色参考.png"))
        status, _, asset = self.json_request(
            "POST", f"/api/canvas/assets/{asset_id}/move",
            {"project_id": project_id})
        self.assertEqual((status, asset["project_id"]), (200, project_id))
        status, _, blocked = self.json_request(
            "POST", f"/api/canvas/projects/{project_id}/trash")
        self.assertEqual(status, 409)
        self.assertEqual(blocked["error"]["code"], "project_not_empty")
        self.json_request(
            "POST", f"/api/canvas/assets/{asset_id}/move",
            {"project_id": "default"})
        status, _, listing = self.json_request("GET", "/api/canvas/assets")
        self.assertEqual((status, listing["assets"][0]["id"]), (200, asset_id))
        status, headers, content = self.request(
            "GET", f"/api/canvas/assets/{asset_id}/content", token=False)
        self.assertEqual((status, content), (200, self.PNG))
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertEqual(headers["Cache-Control"], "private, max-age=60")
        status, _, _ = self.json_request(
            "POST", f"/api/canvas/assets/{asset_id}/trash")
        self.assertEqual(status, 200)
        status, _, _ = self.json_request(
            "POST", f"/api/canvas/assets/{asset_id}/restore")
        self.assertEqual(status, 200)
        self.json_request("POST", f"/api/canvas/assets/{asset_id}/trash")
        status, _, _ = self.json_request(
            "DELETE", f"/api/canvas/assets/{asset_id}")
        self.assertEqual(status, 204)

        status, _, trashed = self.json_request(
            "POST", f"/api/canvas/projects/{project_id}/trash")
        self.assertEqual((status, trashed["deleted_at"] is not None), (200, True))
        status, _, listing = self.json_request(
            "GET", "/api/canvas/projects?deleted=true")
        self.assertEqual((status, listing["projects"][0]["id"]), (200, project_id))
        status, _, restored = self.json_request(
            "POST", f"/api/canvas/projects/{project_id}/restore")
        self.assertEqual((status, restored["deleted_at"]), (200, None))
        self.json_request("POST", f"/api/canvas/projects/{project_id}/trash")
        status, _, _ = self.json_request(
            "DELETE", f"/api/canvas/projects/{project_id}")
        self.assertEqual(status, 204)

    def test_structured_patch_route_is_revision_safe_and_idempotent(self):
        status, _, canvas = self.json_request(
            "POST", "/api/canvas/canvases",
            {"project_id": "default", "title": "Patch"})
        self.assertEqual(status, 201)
        path = f"/api/canvas/canvases/{canvas['id']}/patch"
        payload = {
            "base_revision": 0,
            "idempotency_key": "browser-request-1",
            "operations": [{"op": "add_nodes", "nodes": [{
                "id": "prompt-1", "type": "prompt",
                "position": {"x": 0, "y": 0},
                "data": {"text": "结构化补丁"},
            }]}],
        }

        status, _, first = self.json_request("POST", path, payload)
        status_replay, _, replay = self.json_request("POST", path, payload)

        self.assertEqual((status, status_replay), (200, 200))
        self.assertEqual(first, replay)
        self.assertEqual(first["revision"], 1)
        status, _, conflict = self.json_request("POST", path, {
            "base_revision": 0,
            "idempotency_key": "browser-request-2",
            "operations": [{"op": "move_nodes", "positions": {
                "prompt-1": {"x": 10, "y": 10},
            }}],
        })
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"]["code"], "canvas_conflict")

    def test_codex_request_http_lifecycle_uses_frozen_canvas(self):
        status, _, canvas = self.json_request(
            "POST", "/api/canvas/canvases",
            {"project_id": "default", "title": "Codex HTTP"})
        self.assertEqual(status, 201)
        status, _, canvas = self.json_request(
            "POST", f"/api/canvas/canvases/{canvas['id']}/patch", {
                "base_revision": 0,
                "idempotency_key": "add-http-prompt",
                "operations": [{"op": "add_nodes", "nodes": [{
                    "id": "prompt-http", "type": "prompt",
                    "position": {"x": 0, "y": 0},
                    "data": {"text": "生成一张纸船图"},
                }]}],
            })
        self.assertEqual(status, 200)

        status, _, request = self.json_request(
            "POST", "/api/canvas/codex/requests", {
                "canvas_id": canvas["id"], "node_ids": ["prompt-http"],
                "mode": "codex_image", "base_revision": canvas["revision"],
            })
        self.assertEqual((status, request["status"]), (201, "waiting_codex"))
        path = (f"/api/canvas/codex/requests/{canvas['id']}/"
                f"{request['run_id']}")
        status, _, fetched = self.json_request("GET", path)
        self.assertEqual((status, fetched["snapshot"]["revision"]), (200, 1))
        status, _, listing = self.json_request(
            "GET", f"/api/canvas/codex/requests?canvas_id={canvas['id']}")
        self.assertEqual((status, listing["requests"][0]["run_id"]),
                         (200, request["run_id"]))
        status, _, claimed = self.json_request("POST", path + "/claim")
        self.assertEqual((status, claimed["status"]), (200, "claimed"))
        status, _, failed = self.json_request(
            "POST", path + "/fail", {"error": "需要补充参考"})
        self.assertEqual((status, failed["status"]), (200, "failed"))
        status, _, cancelled = self.json_request("POST", path + "/cancel")
        self.assertEqual((status, cancelled["status"]), (200, "cancelled"))

    def test_video_run_prepare_submit_pending_and_idempotent_result(self):
        status, _, canvas = self.json_request(
            "POST", "/api/canvas/canvases",
            {"project_id": "default", "title": "Run"})
        self.assertEqual(status, 201)
        canvas_id = canvas["id"]
        document = {
            "title": "Run",
            "nodes": [
                {"id": "prompt1", "type": "prompt",
                 "position": {"x": 0, "y": 0},
                 "data": {"text": "一只纸船在水面漂流"}},
                {"id": "gen1", "type": "video_generation",
                 "position": {"x": 300, "y": 0},
                 "data": {"model_id": "seedance-2.0", "parameters": {
                     "duration": 5, "resolution": "720p",
                     "aspect_ratio": "16:9", "generate_audio": False,
                     "watermark": False}}},
            ],
            "edges": [{"id": "edge1", "source": "prompt1", "target": "gen1",
                       "sourceHandle": "output", "targetHandle": "prompt"}],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        }
        status, _, canvas = self.json_request(
            "PUT", f"/api/canvas/canvases/{canvas_id}",
            {"base_revision": 0, "document": document})
        self.assertEqual(status, 200)
        status, _, prepared = self.json_request(
            "POST", "/api/canvas/runs/prepare",
            {"canvas_id": canvas_id, "node_id": "gen1"})
        self.assertEqual(status, 200)
        status, _, submitted = self.json_request(
            "POST", "/api/canvas/runs/submit",
            {"token": prepared["token"], "snapshot": prepared["snapshot"]})
        self.assertEqual(status, 202)
        job_id = submitted["job_id"]
        run_id = submitted["run_id"]
        self.assertEqual(self.app.public_job(job_id)["run_id"], run_id)
        self.assertEqual(self.app.public_job(job_id)["source"], "canvas")

        self.app._update_job(
            job_id, status="succeeded", media_url=f"/media/{job_id}")
        status, _, pending = self.json_request(
            "GET", f"/api/canvas/canvases/{canvas_id}/pending-results")
        self.assertEqual((status, pending["results"][0]["run_id"]),
                         (200, run_id))
        status, _, added = self.json_request(
            "POST", f"/api/canvas/canvases/{canvas_id}/results",
            {"base_revision": canvas["revision"], "run_id": run_id})
        self.assertEqual((status, added["created"]), (200, True))
        status, _, repeated = self.json_request(
            "POST", f"/api/canvas/canvases/{canvas_id}/results",
            {"base_revision": canvas["revision"], "run_id": run_id})
        self.assertEqual((status, repeated["created"]), (200, False))

    def test_comfyui_workflow_import_prepare_and_submit_routes(self):
        workflow = {
            "schema_version": 1, "id": "local_test", "name": "本地测试",
            "prompt": {
                "4": {"class_type": "KSampler", "inputs": {"steps": 20}},
                "9": {"class_type": "SaveImage", "inputs": {"images": ["4", 0]}},
            },
            "bindings": {
                "steps": {"node_id": "4", "input": "steps", "type": "integer",
                          "min": 1, "max": 50},
            },
        }
        status, _, imported = self.json_request(
            "POST", "/api/canvas/comfyui/workflows", workflow)
        self.assertEqual((status, imported["id"]), (201, "local_test"))
        status, _, listing = self.json_request(
            "GET", "/api/canvas/comfyui/workflows")
        self.assertEqual((status, listing["workflows"][0]["name"]),
                         (200, "本地测试"))
        status, _, configured = self.json_request(
            "PUT", "/api/canvas/comfyui/config", {
                "base_urls": ["http://127.0.0.1:8188", "http://localhost:8189/"],
            })
        self.assertEqual((status, configured["base_urls"]), (200, [
            "http://127.0.0.1:8188", "http://localhost:8189",
        ]))

        status, _, canvas = self.json_request(
            "POST", "/api/canvas/canvases",
            {"project_id": "default", "title": "Comfy Run"})
        document = {
            "title": "Comfy Run", "composer": None,
            "nodes": [{
                "id": "comfy1", "type": "comfyui",
                "position": {"x": 0, "y": 0},
                "data": {"workflow_id": "local_test", "parameters": {"steps": 14}},
            }],
            "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1},
        }
        status, _, canvas = self.json_request(
            "PUT", f"/api/canvas/canvases/{canvas['id']}",
            {"base_revision": 0, "document": document})
        self.assertEqual(status, 200)
        status, _, prepared = self.json_request(
            "POST", "/api/canvas/runs/prepare",
            {"canvas_id": canvas["id"], "node_id": "comfy1"})
        self.assertEqual((status, prepared["snapshot"]["kind"]), (200, "comfyui"))
        status, _, submitted = self.json_request(
            "POST", "/api/canvas/runs/submit",
            {"token": prepared["token"], "snapshot": prepared["snapshot"]})
        self.assertEqual((status, submitted["status"]), (202, "queued"))
        self.assertEqual(
            self.app.history.get(submitted["job_id"])["provider"], "comfyui")

    def test_workflow_zip_http_round_trip_imports_managed_asset(self):
        asset = self.app.canvas_asset_store.import_bytes(
            "default", "package.png", "image/png", self.PNG)
        workflow = {
            "schema_version": 1, "title": "ZIP 工作流",
            "nodes": [{
                "id": "asset1", "type": "asset", "position": {"x": 0, "y": 0},
                "data": {"asset_id": asset["id"]},
            }],
            "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1},
        }
        body = json.dumps({
            "project_id": "default", "workflow": workflow,
        }).encode("utf-8")
        status, headers, archive = self.request(
            "POST", "/api/canvas/workflows/export", body,
            headers={"Content-Type": "application/json"})
        self.assertEqual((status, headers["Content-Type"]), (200, "application/zip"))

        package_body, content_type = self.asset_multipart(
            "default", "workflow.vidfast.zip", "application/zip", archive)
        status, _, imported = self.request(
            "POST", "/api/canvas/workflows/import", package_body,
            headers={"Content-Type": content_type})
        self.assertEqual(status, 201)
        document = json.loads(imported.decode("utf-8"))
        self.assertNotEqual(
            document["nodes"][0]["data"]["asset_id"], asset["id"])

    def test_oversized_asset_upload_is_rejected_before_body_read_or_persist(self):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=5)
        connection.putrequest("POST", "/api/canvas/assets", skip_host=True)
        connection.putheader("Host", f"127.0.0.1:{self.port}")
        connection.putheader("X-VidFast-Session", self.app.session_token)
        connection.putheader("Content-Type", "multipart/form-data; boundary=x")
        connection.putheader("Content-Length", str(202 * 1024 * 1024))
        connection.endheaders()
        response = connection.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        status = response.status
        connection.close()
        self.assertEqual(status, 413)
        self.assertEqual(payload["error"]["code"], "request_too_large")
        self.assertEqual(self.app.canvas_asset_store.list(), [])


class ProbeAPITests(unittest.TestCase):
    class DeferredThread:
        instances = []

        def __init__(self, target=None, daemon=None):
            self.target = target
            self.daemon = daemon
            self.started = False
            self.__class__.instances.append(self)

        def start(self):
            self.started = True

        def run(self):
            self.target()

    class FakeAdapter:
        supports_probe = True

    class FakeProbe:
        instances = []
        outcome = ProbeResult(5 * 1024 * 1024, 4 * 1024 * 1024, 7, None)

        def __init__(self, adapter, work_dir, **limits):
            self.adapter = adapter
            self.work_dir = Path(work_dir)
            self.limits = limits
            self.__class__.instances.append(self)

        def run(self, cancel_event, on_progress):
            on_progress("uploading", {
                "attempt": 1,
                "requested_bytes": 1024 * 1024,
            })
            if cancel_event.is_set():
                raise ProbeCancelled("用户已取消检测")
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.DeferredThread.instances = []
        self.FakeProbe.instances = []
        self.FakeProbe.outcome = ProbeResult(
            5 * 1024 * 1024, 4 * 1024 * 1024, 7, None)
        self.client_urls = []
        self.adapter_models = []

        def client_factory(base_url=None):
            self.client_urls.append(base_url)
            owner = self

            class FakeClient:
                def _adapter(self, model):
                    owner.adapter_models.append(model)
                    return owner.FakeAdapter()

            return FakeClient()

        root = Path(self.tmp.name)
        self.capabilities = CapabilityStore(root / "capabilities.json")
        self.app = WebUIApp(
            web_root=Path(__file__).with_name("webui"),
            output_root=root / "output",
            base_url="https://first.example/v1/",
            key_loader=lambda: "configured",
            client_factory=client_factory,
            thread_factory=self.DeferredThread,
            capability_store=self.capabilities,
            probe_factory=self.FakeProbe,
        )
        self.server = create_server("127.0.0.1", 0, self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def request(self, method, path, payload=None, token=True):
        body = None
        headers = {}
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["X-VidFast-Session"] = self.app.session_token
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        parsed = json.loads(raw.decode("utf-8")) if raw else None
        return response.status, parsed

    def start_seedance(self):
        status, payload = self.request(
            "POST", "/api/probe", {"model": "seedance-2.0"})
        self.assertEqual(status, 202)
        return payload

    def test_bootstrap_config_and_failed_job_never_start_probe(self):
        status, _ = self.request("GET", "/api/bootstrap", token=False)
        self.assertEqual(status, 200)
        status, _ = self.request("POST", "/api/config", {
            "base_url": "https://later.example/v1",
            "api_key": "",
        })
        self.assertEqual(status, 200)
        status, _ = self.request("POST", "/api/jobs", {"bad": "body"})
        self.assertEqual(status, 400)
        self.assertEqual(self.FakeProbe.instances, [])
        self.assertEqual(self.DeferredThread.instances, [])

    def test_all_probe_endpoints_require_session(self):
        cases = (
            ("POST", "/api/probe", {"model": "seedance-2.0"}),
            ("GET", "/api/probe", None),
            ("DELETE", "/api/probe", None),
            ("DELETE", "/api/capabilities?model=seedance-2.0", None),
        )
        for method, path, payload in cases:
            with self.subTest(method=method, path=path):
                status, response = self.request(
                    method, path, payload, token=False)
                self.assertEqual(status, 403)
                self.assertEqual(response["error"]["code"], "invalid_session")
        self.assertEqual(self.FakeProbe.instances, [])

    def test_h3_is_refused_before_client_or_tasks_adapter_is_built(self):
        status, payload = self.request(
            "POST", "/api/probe", {"model": "minimax-h3"})
        self.assertEqual(status, 400)
        self.assertIn("不支持", payload["error"]["message"])
        self.assertEqual(self.client_urls, [])
        self.assertEqual(self.adapter_models, [])

    def test_probe_payload_accepts_only_the_model_field(self):
        status, payload = self.request("POST", "/api/probe", {
            "model": "seedance-2.0", "base_url": "https://evil.example",
        })
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "validation_error")
        self.assertEqual(self.client_urls, [])

    def test_second_concurrent_probe_returns_conflict(self):
        first = self.start_seedance()
        self.assertEqual(first["status"], "running")
        self.assertTrue(self.DeferredThread.instances[0].started)
        status, payload = self.request(
            "POST", "/api/probe", {"model": "seedance-2.0"})
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"]["code"], "probe_running")
        self.assertEqual(len(self.FakeProbe.instances), 1)

    def test_success_uses_captured_url_and_writes_only_safe_public_state(self):
        started = self.start_seedance()
        probe_id = started["probe_id"]
        self.app._base_url = "https://later.example/v1"
        self.DeferredThread.instances[0].run()

        record = self.capabilities.get(
            "https://first.example/v1", "seedance-2.0", "multipart", "image")
        self.assertEqual(record["observed_bytes"], 5 * 1024 * 1024)
        self.assertIsNone(self.capabilities.get(
            "https://later.example/v1", "seedance-2.0", "multipart", "image"))
        self.assertEqual(self.client_urls, ["https://first.example/v1"])
        self.assertEqual(self.adapter_models, ["seedance-2.0"])
        status, state = self.request("GET", "/api/probe")
        self.assertEqual(status, 200)
        self.assertEqual(state["probe_id"], probe_id)
        self.assertEqual(state["status"], "succeeded")
        self.assertEqual(state["safe_bytes"], 4 * 1024 * 1024)
        serialized = json.dumps(state)
        self.assertNotIn("api_key", serialized.lower())
        self.assertNotIn("authorization", serialized.lower())
        self.assertNotIn("probe.bmp", serialized)

    def test_restart_bootstrap_exposes_only_current_url_safe_capabilities(self):
        self.capabilities.put(
            "https://first.example/v1", "seedance-2.0", "multipart", "image",
            5 * 1024 * 1024, 4 * 1024 * 1024)
        self.capabilities.put(
            "https://other.example/v1", "seedance-2.0", "multipart", "image",
            8 * 1024 * 1024, 6 * 1024 * 1024)
        restarted = WebUIApp(
            web_root=Path(__file__).with_name("webui"),
            output_root=Path(self.tmp.name) / "restart-output",
            base_url="https://first.example/v1/",
            key_loader=lambda: "configured",
            capability_store=CapabilityStore(self.capabilities.path),
        )
        self.addCleanup(restarted.release_instance_lock)

        payload = restarted.bootstrap()
        capabilities = payload["image_capabilities"]
        self.assertEqual(set(capabilities), {"seedance-2.0", "minimax-h3"})
        seedance = capabilities["seedance-2.0"]
        self.assertEqual(seedance["registry_default"], {
            "hard_bytes": 5 * 1024 * 1024,
            "safe_bytes": 4 * 1024 * 1024,
            "source": "observed",
        })
        self.assertEqual(set(seedance["last_valid"]), {
            "observed_bytes", "safe_bytes", "checked_at", "source",
        })
        self.assertEqual(seedance["last_valid"]["observed_bytes"],
                         5 * 1024 * 1024)
        self.assertEqual(seedance["last_valid"]["source"], "manual_probe")
        self.assertIsNone(capabilities["minimax-h3"]["last_valid"])
        serialized = json.dumps(payload)
        self.assertNotIn("other.example", serialized)
        for marker in ("api_key", "authorization", "_upload_dir", "signed_url"):
            self.assertNotIn(marker, serialized.lower())

    def test_failed_probe_preserves_previous_capability(self):
        self.capabilities.put(
            "https://first.example/v1", "seedance-2.0", "multipart", "image",
            6 * 1024 * 1024, 4800000)
        self.FakeProbe.outcome = ProbeInconclusive("网络或响应无法确定上限")
        self.start_seedance()
        self.DeferredThread.instances[0].run()
        record = self.capabilities.get(
            "https://first.example/v1", "seedance-2.0", "multipart", "image")
        self.assertEqual(record["observed_bytes"], 6 * 1024 * 1024)
        status, state = self.request("GET", "/api/probe")
        self.assertEqual(status, 200)
        self.assertEqual(state["status"], "failed")

    def test_delete_probe_requests_cancellation_without_starting_upload(self):
        self.start_seedance()
        status, state = self.request("DELETE", "/api/probe")
        self.assertEqual(status, 200)
        self.assertEqual(state["status"], "cancelling")
        self.DeferredThread.instances[0].run()
        status, state = self.request("GET", "/api/probe")
        self.assertEqual(status, 200)
        self.assertEqual(state["status"], "cancelled")
        self.assertIsNone(self.capabilities.get(
            "https://first.example/v1", "seedance-2.0", "multipart", "image"))

    def test_success_commit_and_cancel_are_linearized_by_probe_lock(self):
        class BlockingStore:
            def __init__(self, delegate):
                self.delegate = delegate
                self.entered = threading.Event()
                self.release = threading.Event()

            def put(self, *args):
                self.entered.set()
                if not self.release.wait(5):
                    raise RuntimeError("test timed out waiting to release store")
                return self.delegate.put(*args)

        blocking = BlockingStore(self.capabilities)
        self.app.capabilities = blocking
        self.app.capability_store = blocking
        self.start_seedance()
        worker = threading.Thread(
            target=self.DeferredThread.instances[0].run, daemon=True)
        worker.start()
        self.assertTrue(blocking.entered.wait(2))

        cancellation = {}
        cancel_done = threading.Event()

        def cancel_request():
            cancellation["response"] = self.request("DELETE", "/api/probe")
            cancel_done.set()

        canceller = threading.Thread(target=cancel_request, daemon=True)
        canceller.start()
        cancel_completed_before_commit = cancel_done.wait(0.2)
        blocking.release.set()
        worker.join(2)
        canceller.join(2)

        self.assertFalse(cancel_completed_before_commit)
        self.assertFalse(worker.is_alive())
        self.assertFalse(canceller.is_alive())
        self.assertEqual(cancellation["response"][0], 200)
        self.assertEqual(cancellation["response"][1]["status"], "succeeded")
        self.assertEqual(self.app.probe_state()["status"], "succeeded")
        self.assertIsNotNone(self.capabilities.get(
            "https://first.example/v1", "seedance-2.0", "multipart", "image"))

    def test_probe_failure_text_cannot_put_forged_group_id_in_public_state(self):
        self.FakeProbe.outcome = ProbeInconclusive(
            "group-bad\r\nAuthorization: Bearer forged-secret")
        self.start_seedance()
        self.DeferredThread.instances[0].run()
        state = json.dumps(self.app.probe_state(), ensure_ascii=False)
        self.assertNotIn("forged-secret", state)
        self.assertNotIn("Authorization", state)

    def test_typed_probe_failure_exposes_code_and_cleanup_warning(self):
        self.FakeProbe.outcome = ProbeAuthenticationError().with_cleanup_warning(
            "临时素材组未能删除：group-safe")
        self.start_seedance()
        self.DeferredThread.instances[0].run()

        state = self.app.probe_state()
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["error_code"], "authentication_failed")
        self.assertEqual(state["error"], "鉴权失败")
        self.assertEqual(
            state["cleanup_warning"], "临时素材组未能删除：group-safe")

    def test_probe_cache_failure_keeps_result_cleanup_warning(self):
        class FailingStore:
            def put(self, *_args):
                raise OSError("/private/tmp/capabilities-secret.json")

        self.FakeProbe.outcome = ProbeResult(
            5 * 1024 * 1024, 4 * 1024 * 1024, 7,
            "临时素材组未能删除：group-safe")
        self.app.capabilities = FailingStore()
        self.start_seedance()
        self.DeferredThread.instances[0].run()

        state = self.app.probe_state()
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["error_code"], ProbeCacheError.code)
        self.assertEqual(state["error"], "检测结果保存失败")
        self.assertEqual(
            state["cleanup_warning"], "临时素材组未能删除：group-safe")
        self.assertNotIn("capabilities-secret", json.dumps(state))

    def test_delete_capability_clears_only_current_url_image_record(self):
        for base_url in ("https://first.example/v1", "https://other.example/v1"):
            self.capabilities.put(
                base_url, "seedance-2.0", "multipart", "image",
                5 * 1024 * 1024, 4 * 1024 * 1024)
        status, payload = self.request(
            "DELETE", "/api/capabilities?model=seedance-2.0")
        self.assertEqual(status, 200)
        self.assertTrue(payload["cleared"])
        self.assertIsNone(self.capabilities.get(
            "https://first.example/v1", "seedance-2.0", "multipart", "image"))
        self.assertIsNotNone(self.capabilities.get(
            "https://other.example/v1", "seedance-2.0", "multipart", "image"))


class JobAPITests(unittest.TestCase):
    class DeferredThread:
        instances = []

        def __init__(self, target=None, daemon=None):
            self.target = target
            self.daemon = daemon
            self.started = False
            self.__class__.instances.append(self)

        def start(self):
            self.started = True

        def run(self):
            self.target()

    class FakeClient:
        def __init__(self, result, calls):
            self.result = result
            self.calls = calls

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return dict(self.result)

        def download_video(self, _url, save_path):
            path = Path(save_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fake-video")
            return str(path)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = []
        self.prepared_calls = []
        self.binary_calls = []
        self.client_base_urls = []
        self.client_result = {
            "success": True, "model": "minimax-h3", "task_id": "T-real",
            "status": "FINISH", "video_url": "https://example.com/out.mp4",
            "usage": {"OutputSeconds": 5}, "error": None, "raw": {},
        }
        self.DeferredThread.instances = []
        def make_client(base_url=None):
            self.client_base_urls.append(base_url)
            return self.FakeClient(self.client_result, self.calls)

        self.app = WebUIApp(
            web_root=Path(__file__).with_name("webui"),
            output_root=Path(self.tmp.name) / "output",
            key_loader=lambda: "configured",
            key_saver=lambda _key: None,
            client_factory=make_client,
            thread_factory=self.DeferredThread,
        )
        self.prepare_patcher = mock.patch(
            "vidfast_webui.prepare_image", side_effect=self.fake_prepare_image)
        self.check_binary_patcher = mock.patch(
            "vidfast_webui.check_binary_media",
            side_effect=self.fake_check_binary_media)
        self.prepare_image_mock = self.prepare_patcher.start()
        self.check_binary_mock = self.check_binary_patcher.start()
        self.addCleanup(self.prepare_patcher.stop)
        self.addCleanup(self.check_binary_patcher.stop)
        self.server = create_server("127.0.0.1", 0, self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def fake_prepare_image(self, path, rule, work_dir, output_resolution,
                           output_aspect_ratio=None):
        path = Path(path)
        self.prepared_calls.append((
            path, rule, Path(work_dir), output_resolution,
            output_aspect_ratio))
        info = {
            "format": path.suffix.lstrip(".") or "png",
            "bytes": path.stat().st_size,
            "width": 1024,
            "height": 1024,
            "has_alpha": False,
        }
        return types.SimpleNamespace(
            path=path,
            public_dict=lambda: {
                "changed": False, "before": dict(info), "after": dict(info),
                "quality": None, "notices": [],
            },
        )

    def fake_check_binary_media(self, path, rule):
        self.binary_calls.append((Path(path), rule))
        hard_bytes = rule.get("transport", {}).get("hard_bytes")
        if hard_bytes is not None and Path(path).stat().st_size > hard_bytes:
            raise MediaError("文件大小超过模型允许上限")
        return ()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        raw = response.read()
        result = response.status, dict(response.getheaders()), raw
        connection.close()
        return result

    @staticmethod
    def multipart_body(request_payload, files):
        boundary = "----VidFastWebUITest"
        chunks = []
        request_json = json.dumps(request_payload, ensure_ascii=False).encode("utf-8")
        chunks.extend([
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="request"\r\n',
            b"Content-Type: application/json\r\n\r\n",
            request_json, b"\r\n",
        ])
        for field_id, filename, content_type, data in files:
            chunks.extend([
                f"--{boundary}\r\n".encode(),
                (f'Content-Disposition: form-data; name="{field_id}"; '
                 f'filename="{filename}"\r\n').encode(),
                f"Content-Type: {content_type}\r\n\r\n".encode(),
                data, b"\r\n",
            ])
        chunks.append(f"--{boundary}--\r\n".encode())
        return b"".join(chunks), f"multipart/form-data; boundary={boundary}"

    def payload(self):
        return {
            "model": "minimax-h3",
            "prompt": "让 @图片 1 跟随 @视频 1",
            "duration": 5,
            "resolution": "768P",
            "aspect_ratio": "16:9",
            "generate_audio": True,
            "save_name": "演示.mp4",
            "assets": [
                {"field_id": "asset-image", "label": "图片 1", "kind": "image",
                 "role": "reference", "name": "face.png"},
                {"field_id": "asset-video", "label": "视频 1", "kind": "video",
                 "role": "reference", "name": "move.mp4"},
            ],
        }

    def test_canvas_job_copies_managed_assets_and_preserves_source(self):
        managed_root = Path(self.tmp.name) / "managed-assets" / "default"
        managed_root.mkdir(parents=True)
        managed = managed_root / "image1.png"
        managed.write_bytes(b"managed-original")
        request = {
            "model": "seedance-2.0", "prompt": "让 图片 1 转身",
            "duration": 5, "resolution": "720p", "aspect_ratio": "16:9",
            "generate_audio": False, "watermark": False,
            "save_name": "canvas.mp4", "confirm_extra_image_cost": True,
            "assets": [{
                "field_id": "canvas_asset_1", "label": "图片 1",
                "kind": "image", "role": "reference", "name": "image1.png",
            }],
        }
        observed = {}

        def fake_prepare(descriptors, _rule_resolver, work_dir,
                         _resolution, _aspect_ratio, **_kwargs):
            descriptor = descriptors[0]
            copied = Path(descriptor["path"])
            observed["copied"] = copied
            observed["work_dir"] = Path(work_dir)
            self.assertNotEqual(copied, managed)
            self.assertEqual(copied.read_bytes(), b"managed-original")
            self.assertEqual(copied.stat().st_mode & 0o777, 0o600)
            self.assertEqual(copied.parent, Path(work_dir))
            return {"canvas_asset_1": str(copied)}, []

        with mock.patch(
                "vidfast_webui.prepare_media_assets",
                side_effect=fake_prepare):
            job_id = self.app.start_canvas_job(
                request,
                {"canvas_asset_1": managed},
                {"source": "canvas", "canvas_id": "c1",
                 "node_id": "gen1", "run_id": "run1",
                 "confirmation_token": "must-not-persist"},
            )

        runtime = self.app.jobs.get(job_id)
        self.assertEqual(runtime["source"], "canvas")
        self.assertEqual(runtime["run_id"], "run1")
        self.assertNotIn("confirmation_token", runtime)
        self.assertTrue(observed["work_dir"].is_dir())
        self.DeferredThread.instances[-1].run()
        self.assertEqual(managed.read_bytes(), b"managed-original")
        self.assertTrue(managed.is_file())
        self.assertFalse(observed["work_dir"].exists())
        persisted = self.app.history.path.read_text(encoding="utf-8")
        self.assertNotIn("must-not-persist", persisted)
        self.assertNotIn(str(managed), persisted)

    def post_job(self, payload=None, files=None, token=True):
        body, content_type = self.multipart_body(
            payload or self.payload(), files or [
                ("asset-image", "face.png", "image/png", b"png"),
                ("asset-video", "move.mp4", "video/mp4", b"mp4"),
            ])
        headers = {"Content-Type": content_type}
        if token:
            headers["X-VidFast-Session"] = self.app.session_token
        return self.request("POST", "/api/jobs", body, headers)

    def post_preflight(self, payload=None, files=None, token=True):
        body, content_type = self.multipart_body(
            payload or self.payload(), files or [
                ("asset-image", "face.png", "image/png", b"png"),
                ("asset-video", "move.mp4", "video/mp4", b"mp4"),
            ])
        headers = {"Content-Type": content_type}
        if token:
            headers["X-VidFast-Session"] = self.app.session_token
        return self.request("POST", "/api/preflight", body, headers)

    def get_job(self, job_id):
        status, _, raw = self.request("GET", f"/api/jobs/{job_id}")
        return status, json.loads(raw.decode("utf-8"))

    def mutate_job(self, method, path):
        return self.request(method, path, headers={
            "X-VidFast-Session": self.app.session_token,
        })

    def test_job_post_requires_session(self):
        status, _, raw = self.post_job(token=False)
        self.assertEqual(status, 403)
        self.assertEqual(self.calls, [])
        self.assertIn(b"invalid_session", raw)

    def test_job_multipart_request_rejects_nan_constant(self):
        payload = self.payload()
        payload["duration"] = float("nan")
        status, _, raw = self.post_job(payload=payload)
        response = json.loads(raw)
        self.assertEqual(status, 400)
        self.assertEqual(response["error"]["code"], "invalid_json")
        self.assertEqual(self.prepared_calls, [])
        self.assertEqual(self.DeferredThread.instances, [])

    def test_preflight_multipart_request_rejects_infinity_constant(self):
        payload = self.payload()
        payload["duration"] = float("inf")
        status, _, raw = self.post_preflight(payload=payload)
        response = json.loads(raw)
        self.assertEqual(status, 400)
        self.assertEqual(response["error"]["code"], "invalid_json")
        self.assertEqual(self.prepared_calls, [])
        self.assertEqual(self.DeferredThread.instances, [])

    def test_multipart_requests_reject_overflowed_json_number(self):
        payload = self.payload()
        payload["prompt"] = "OVERFLOW"
        body, content_type = self.multipart_body(payload, [
            ("asset-image", "face.png", "image/png", b"png"),
            ("asset-video", "move.mp4", "video/mp4", b"mp4"),
        ])
        body = body.replace(
            b'"prompt": "OVERFLOW"', b'"prompt": 1e999')
        for path in ("/api/jobs", "/api/preflight"):
            with self.subTest(path=path):
                status, _, raw = self.request("POST", path, body, {
                    "Content-Type": content_type,
                    "X-VidFast-Session": self.app.session_token,
                })
                response = json.loads(raw)
                self.assertEqual(status, 400)
                self.assertEqual(response["error"]["code"], "invalid_json")
        self.assertEqual(self.prepared_calls, [])
        self.assertEqual(self.DeferredThread.instances, [])

    def test_valid_job_returns_queued_id_without_running_inline(self):
        status, _, raw = self.post_job()
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(status, 202)
        self.assertRegex(payload["job_id"], r"^[A-Za-z0-9_-]+$")
        self.assertEqual(self.calls, [])
        self.assertTrue(self.DeferredThread.instances[0].started)
        job_status, job = self.get_job(payload["job_id"])
        self.assertEqual(job_status, 200)
        self.assertEqual(job["status"], "queued")
        self.assertNotIn("_upload_dir", job)

    def test_preflight_processes_each_uploaded_file_once_before_worker(self):
        status, _, raw = self.post_job()
        self.assertEqual(status, 202)
        job_id = json.loads(raw)["job_id"]
        self.assertEqual(len(self.prepared_calls), 1)
        self.assertEqual(len(self.binary_calls), 1)
        runtime = self.app.jobs.get(job_id)
        prepared_source = self.prepared_calls[0][0]
        self.assertEqual(
            Path(runtime["_file_paths"]["asset-image"]), prepared_source)
        self.assertTrue(prepared_source.is_file())
        self.assertEqual(runtime["media_reports"][0]["label"], "图片 1")
        self.assertFalse(runtime["media_reports"][0]["changed"])
        self.assertEqual(len(self.DeferredThread.instances), 1)

    def test_non_generating_preflight_uses_ratio_and_4k_recommendation(self):
        payload = {
            "model": "seedance-2.0", "prompt": "p", "duration": 5,
            "resolution": "4k", "aspect_ratio": "16:9",
            "generate_audio": False, "watermark": False,
            "assets": [{
                "field_id": "asset-image", "label": "图片 1",
                "kind": "image", "role": "reference", "name": "face.png",
            }],
        }
        status, _, raw = self.post_preflight(
            payload=payload,
            files=[("asset-image", "face.png", "image/png", b"png")])
        self.assertEqual(status, 200, raw)
        response = json.loads(raw)
        self.assertEqual(response["media_reports"][0]["label"], "图片 1")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.DeferredThread.instances, [])
        self.assertEqual(self.prepared_calls[0][3], "4k")
        self.assertEqual(self.prepared_calls[0][4], "16:9")
        self.assertEqual(
            self.prepared_calls[0][1]["recommended"]
            ["long_edge_min_by_resolution"]["4k"], 3840)

    def test_deleted_queued_job_still_cleans_uploads_when_worker_runs(self):
        status, _, raw = self.post_job()
        self.assertEqual(status, 202)
        job_id = json.loads(raw)["job_id"]
        upload_dir = Path(self.app.jobs.get(job_id)["_upload_dir"])
        self.assertTrue(upload_dir.is_dir())

        delete_status, _, _ = self.mutate_job(
            "DELETE", f"/api/jobs/{job_id}")
        self.assertEqual(delete_status, 204)
        self.assertIsNone(self.app.jobs.get(job_id))

        self.DeferredThread.instances[0].run()
        self.assertFalse(upload_dir.exists())

    def test_optimized_image_path_and_report_are_passed_to_worker(self):
        def optimize(path, rule, work_dir, output_resolution,
                     output_aspect_ratio=None):
            self.prepared_calls.append(
                (Path(path), rule, Path(work_dir), output_resolution))
            destination = Path(work_dir) / "optimized.jpg"
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"jpeg")
            return types.SimpleNamespace(
                path=destination,
                public_dict=lambda: {
                    "changed": True,
                    "before": {"format": "png", "bytes": 8000000,
                               "width": 2048, "height": 2048,
                               "has_alpha": False},
                    "after": {"format": "jpeg", "bytes": 4,
                              "width": 2048, "height": 2048,
                              "has_alpha": False},
                    "quality": 85, "notices": [],
                },
            )

        self.prepare_image_mock.side_effect = optimize
        status, _, raw = self.post_job()
        self.assertEqual(status, 202)
        job_id = json.loads(raw)["job_id"]
        runtime = self.app.jobs.get(job_id)
        optimized = Path(runtime["_file_paths"]["asset-image"])
        self.assertEqual(optimized.name, "optimized.jpg")
        self.assertTrue(optimized.is_file())
        self.assertTrue(runtime["media_reports"][0]["changed"])
        self.DeferredThread.instances[0].run()
        self.assertEqual(Path(self.calls[0]["reference_images"][0]).name,
                         "optimized.jpg")
        self.assertFalse(Path(runtime["_upload_dir"]).exists())

    def test_media_error_is_safe_and_cleans_before_worker_launch(self):
        self.prepare_image_mock.side_effect = MediaError("图片元数据不完整")
        body, content_type = self.multipart_body(self.payload(), [
            ("asset-image", "face.png", "image/png", b"png"),
            ("asset-video", "move.mp4", "video/mp4", b"mp4"),
        ])
        upload_dir = Path(self.tmp.name) / "failed-preflight"
        upload_dir.mkdir()
        with mock.patch("vidfast_webui.tempfile.mkdtemp",
                        return_value=str(upload_dir)):
            with self.assertRaises(WebUIError) as caught:
                self.app.create_job(content_type, body)
        self.assertEqual(caught.exception.code, "media_invalid")
        self.assertIn("图片元数据不完整", str(caught.exception))
        self.assertFalse(upload_dir.exists())
        self.assertEqual(self.DeferredThread.instances, [])

    def test_preworker_cleanup_failure_is_visible_without_private_path(self):
        self.prepare_image_mock.side_effect = MediaError("图片元数据不完整")
        body, content_type = self.multipart_body(self.payload(), [
            ("asset-image", "face.png", "image/png", b"png"),
            ("asset-video", "move.mp4", "video/mp4", b"mp4"),
        ])
        upload_dir = Path(self.tmp.name) / "private-failed-preflight"
        upload_dir.mkdir()
        with mock.patch("vidfast_webui.tempfile.mkdtemp",
                        return_value=str(upload_dir)), \
                mock.patch("vidfast_webui.shutil.rmtree",
                           side_effect=OSError(str(upload_dir))):
            caught = None
            try:
                self.app.create_job(content_type, body)
            except Exception as exc:
                caught = exc
        self.assertIsInstance(caught, WebUIError)
        self.assertIn("本地临时文件清理失败", str(caught))
        self.assertNotIn(str(upload_dir), str(caught))
        shutil.rmtree(upload_dir, ignore_errors=True)

    def test_cleanup_failure_does_not_override_paid_task_success(self):
        status, _, raw = self.post_job()
        self.assertEqual(status, 202)
        job_id = json.loads(raw)["job_id"]
        upload_dir = Path(self.app.jobs.get(job_id)["_upload_dir"])
        cleanup_error = None
        with mock.patch("vidfast_webui.shutil.rmtree",
                        side_effect=OSError(str(upload_dir))):
            try:
                self.DeferredThread.instances[0].run()
            except Exception as exc:
                cleanup_error = exc
        self.assertIsNone(cleanup_error)
        public = self.app.public_job(job_id)
        self.assertEqual(public["status"], "succeeded")
        self.assertEqual(
            public["cleanup_warning"], "本地临时文件清理失败，请稍后重试")
        self.assertNotIn(str(upload_dir), json.dumps(public, ensure_ascii=False))
        shutil.rmtree(upload_dir, ignore_errors=True)

    def test_media_reports_are_persisted_without_local_paths(self):
        status, _, raw = self.post_job()
        self.assertEqual(status, 202)
        job_id = json.loads(raw)["job_id"]
        persisted = self.app.history.get(job_id)
        self.assertEqual(persisted["media_reports"][0]["label"], "图片 1")
        tasks_text = (self.app.output_root / "tasks.json").read_text(
            encoding="utf-8")
        runtime = self.app.jobs.get(job_id)
        for private_path in runtime["_file_paths"].values():
            self.assertNotIn(str(private_path), tasks_text)
        self.assertNotIn(runtime["_upload_dir"], tasks_text)

    def test_each_job_keeps_base_url_captured_at_submission(self):
        status, _, raw = self.post_job()
        self.assertEqual(status, 202)
        first_id = json.loads(raw)["job_id"]
        self.app.save_config("https://new.example/video")
        self.DeferredThread.instances[0].run()
        self.assertEqual(self.client_base_urls[0], DEFAULT_BASE_URL)
        self.assertEqual(self.app.public_job(first_id)["base_url"], DEFAULT_BASE_URL)

        status, _, raw = self.post_job()
        self.assertEqual(status, 202)
        second_id = json.loads(raw)["job_id"]
        self.DeferredThread.instances[1].run()
        self.assertEqual(self.client_base_urls[1], "https://new.example/video")
        self.assertEqual(self.app.public_job(second_id)["base_url"],
                         "https://new.example/video")

    def test_unknown_file_field_is_rejected(self):
        status, _, raw = self.post_job(files=[
            ("asset-image", "face.png", "image/png", b"png"),
            ("asset-video", "move.mp4", "video/mp4", b"mp4"),
            ("unexpected", "x.png", "image/png", b"x"),
        ])
        self.assertEqual(status, 400)
        self.assertIn("unexpected", json.loads(raw)["error"]["message"])

    def test_request_file_mismatch_is_rejected(self):
        status, _, raw = self.post_job(files=[
            ("asset-image", "face.png", "image/png", b"png"),
        ])
        self.assertEqual(status, 400)
        self.assertIn("不匹配", json.loads(raw)["error"]["message"])

    def test_large_declared_body_is_rejected_before_read(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.putrequest("POST", "/api/jobs")
        connection.putheader("Host", f"127.0.0.1:{self.port}")
        connection.putheader("X-VidFast-Session", self.app.session_token)
        connection.putheader("Content-Type", "multipart/form-data; boundary=x")
        connection.putheader("Content-Length", str(513 * 1024 * 1024))
        connection.endheaders()
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        self.assertEqual(response.status, 413)
        self.assertIn(b"request_too_large", raw)

    def test_missing_content_length_is_rejected(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.putrequest("POST", "/api/jobs")
        connection.putheader("Host", f"127.0.0.1:{self.port}")
        connection.putheader("X-VidFast-Session", self.app.session_token)
        connection.putheader("Content-Type", "multipart/form-data; boundary=x")
        connection.endheaders()
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        self.assertEqual(response.status, 411)
        self.assertIn(b"length_required", raw)

    def test_duplicate_multipart_file_field_is_rejected(self):
        status, _, raw = self.post_job(files=[
            ("asset-image", "face.png", "image/png", b"png"),
            ("asset-image", "face.png", "image/png", b"png"),
            ("asset-video", "move.mp4", "video/mp4", b"mp4"),
        ])
        self.assertEqual(status, 400)
        self.assertIn("重复", json.loads(raw)["error"]["message"])

    def test_malformed_request_json_is_rejected(self):
        boundary = "----VidFastWebUITest"
        body = (
            f"--{boundary}\r\n".encode()
            + b'Content-Disposition: form-data; name="request"\r\n'
            + b"Content-Type: application/json\r\n\r\nnot-json\r\n"
            + f"--{boundary}--\r\n".encode())
        status, _, raw = self.request("POST", "/api/jobs", body, {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "X-VidFast-Session": self.app.session_token,
        })
        self.assertEqual(status, 400)
        self.assertIn(b"invalid_json", raw)

    def test_uploaded_filename_must_match_declared_extension(self):
        status, _, raw = self.post_job(files=[
            ("asset-image", "face.exe", "application/octet-stream", b"png"),
            ("asset-video", "move.mp4", "video/mp4", b"mp4"),
        ])
        self.assertEqual(status, 400)
        self.assertIn("文件名", json.loads(raw)["error"]["message"])

    def test_binary_file_size_limit_is_enforced_during_preflight(self):
        original_file_rule = self.app._file_rule

        def small_video_rule(model, kind):
            rule = original_file_rule(model, kind)
            if kind == "video":
                rule["transport"]["hard_bytes"] = 2
            return rule

        with mock.patch.object(
                self.app, "_file_rule", side_effect=small_video_rule):
            status, _, raw = self.post_job()
        self.assertEqual(status, 400)
        payload = json.loads(raw)
        self.assertEqual(payload["error"]["code"], "media_invalid")
        self.assertIn("上限", payload["error"]["message"])

    def test_background_success_maps_files_and_cleans_uploads(self):
        status, _, raw = self.post_job()
        self.assertEqual(status, 202)
        job_id = json.loads(raw)["job_id"]
        self.DeferredThread.instances[0].run()
        _, job = self.get_job(job_id)
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(job["task_id"], "T-real")
        self.assertEqual(job["media_url"], f"/media/{job_id}")
        call = self.calls[0]
        self.assertEqual(call["prompt"], "让 图片 1 跟随 视频 1")
        self.assertEqual(len(call["reference_images"]), 1)
        self.assertEqual(len(call["reference_videos"]), 1)
        upload_parent = Path(call["reference_images"][0]).parent
        self.assertFalse(upload_parent.exists())
        self.assertTrue(Path(job["saved_path"]).is_file())

    def test_background_failure_is_safe_and_cleans_uploads(self):
        self.client_result = {
            "success": False, "model": "minimax-h3", "task_id": "T-fail",
            "status": "FAIL", "video_url": None, "usage": None,
            "error": "内容安全审核未通过", "raw": {},
        }
        _, _, raw = self.post_job()
        job_id = json.loads(raw)["job_id"]
        upload_dir = Path(self.app.jobs.get(job_id)["_upload_dir"])
        self.DeferredThread.instances[0].run()
        _, job = self.get_job(job_id)
        self.assertEqual(job["status"], "failed")
        self.assertIn("内容安全", job["error"])
        self.assertFalse(upload_dir.exists())

    def test_download_failure_preserves_paid_task_recovery_data(self):
        class DownloadFailClient(self.FakeClient):
            def download_video(self, _url, _save_path):
                raise VidFastAPIError("临时下载失败")

        self.app.client_factory = lambda: DownloadFailClient(
            self.client_result, self.calls)
        _, _, raw = self.post_job()
        job_id = json.loads(raw)["job_id"]
        upload_dir = Path(self.app.jobs.get(job_id)["_upload_dir"])
        self.DeferredThread.instances[0].run()
        _, job = self.get_job(job_id)
        self.assertEqual(job["status"], "download_failed")
        self.assertEqual(job["task_id"], "T-real")
        self.assertEqual(job["provider_status"], "FINISH")
        self.assertEqual(job["source_url"], "https://example.com/out.mp4")
        self.assertEqual(job["usage"], {"OutputSeconds": 5})
        self.assertIn("已生成", job["error"])
        self.assertFalse(upload_dir.exists())

    def test_signed_video_url_is_ephemeral_during_download(self):
        signed = "https://vod.example/out.mp4?token=ephemeral-secret#player"
        observed = []
        self.client_result["video_url"] = signed
        app = self.app

        class ObservingClient(self.FakeClient):
            def download_video(inner_self, url, save_path):
                observed.append({
                    "download_url": url,
                    "persisted_url": app.history.list()[0]["source_url"],
                    "public_url": app.public_job(
                        app.history.list()[0]["id"])["source_url"],
                })
                return super().download_video(url, save_path)

        self.app.client_factory = lambda: ObservingClient(
            self.client_result, self.calls)
        _, _, raw = self.post_job()
        job_id = json.loads(raw)["job_id"]
        self.DeferredThread.instances[0].run()

        self.assertEqual(observed[0]["download_url"], signed)
        self.assertEqual(
            observed[0]["persisted_url"], "https://vod.example/out.mp4")
        self.assertEqual(
            observed[0]["public_url"], "https://vod.example/out.mp4")
        self.assertEqual(
            self.app.jobs.get(job_id)["source_url"],
            "https://vod.example/out.mp4")
        self.assertNotIn(
            "ephemeral-secret",
            self.app.history.path.read_text(encoding="utf-8"))

    def test_platform_task_id_and_lifecycle_are_persisted_early(self):
        observed = []
        app = self.app

        class LifecycleClient(self.FakeClient):
            def generate(inner_self, **kwargs):
                kwargs["on_task"]("T-early")
                persisted = app.history.list()[0]
                observed.append((persisted["status"], persisted["task_id"]))
                return dict(inner_self.result)

            def download_video(inner_self, url, save_path):
                observed.append((app.history.list()[0]["status"], url))
                return super().download_video(url, save_path)

        self.app.client_factory = lambda: LifecycleClient(
            self.client_result, self.calls)
        _, _, raw = self.post_job()
        job_id = json.loads(raw)["job_id"]
        self.DeferredThread.instances[0].run()
        self.assertEqual(observed[0], ("running", "T-early"))
        self.assertEqual(observed[1][0], "downloading")
        persisted = self.app.history.get(job_id)
        self.assertEqual(persisted["status"], "succeeded")
        self.assertEqual(persisted["task_id"], "T-real")
        self.assertNotIn("_request", json.dumps(persisted))

    def test_refresh_does_not_start_second_worker_for_active_submission(self):
        _, _, raw = self.post_job()
        job_id = json.loads(raw)["job_id"]
        self.app._update_job(job_id, status="running", task_id="T-active")
        before = len(self.DeferredThread.instances)
        result = self.app.refresh_job(job_id)
        self.assertEqual(result["status"], "running")
        self.assertEqual(len(self.DeferredThread.instances), before)

    def test_history_write_failure_does_not_stop_paid_task_tracking(self):
        _, _, raw = self.post_job()
        job_id = json.loads(raw)["job_id"]
        with mock.patch.object(
                self.app.history, "update",
                side_effect=OSError("history disk unavailable")):
            self.DeferredThread.instances[0].run()
        runtime = self.app.jobs.get(job_id)
        self.assertEqual(runtime["status"], "succeeded")
        self.assertEqual(runtime["task_id"], "T-real")
        self.assertIn("任务历史", self.app.history_warning)

    def test_job_list_is_newest_first_and_never_exposes_private_fields(self):
        self.app.history.put("older", {
            "status": "succeeded", "model": "minimax-h3",
            "prompt": "旧任务", "created_at": 100,
            "_request": {"secret": "must-not-leak"},
        })
        self.app.history.put("newer", {
            "status": "running", "model": "seedance-2.0",
            "prompt": "新任务", "created_at": 200,
            "task_id": "T-new",
        })
        status, _, raw = self.request("GET", "/api/jobs")
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in payload["jobs"][:2]],
                         ["newer", "older"])
        self.assertNotIn("must-not-leak", raw.decode("utf-8"))

    def test_delete_job_requires_session_and_keeps_downloaded_video(self):
        video = self.app.output_root / "keep.mp4"
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"video")
        self.app.history.put("delete-me", {
            "status": "succeeded", "model": "minimax-h3",
            "prompt": "删除记录", "created_at": 100,
            "saved_path": str(video),
        })
        self.app.jobs.put("delete-me", self.app.history.get("delete-me"))

        denied, _, _ = self.request("DELETE", "/api/jobs/delete-me")
        self.assertEqual(denied, 403)
        status, _, raw = self.mutate_job("DELETE", "/api/jobs/delete-me")
        self.assertEqual(status, 204)
        self.assertEqual(raw, b"")
        self.assertIsNone(self.app.history.get("delete-me"))
        self.assertTrue(video.is_file())

    def test_refresh_job_requires_task_id_and_starts_recovery(self):
        self.app.history.put("refresh-me", {
            "status": "failed", "model": "minimax-h3",
            "prompt": "刷新任务", "created_at": 100,
            "task_id": "T-refresh",
        })
        self.app.jobs.put("refresh-me", self.app.history.get("refresh-me"))
        before = len(self.DeferredThread.instances)
        status, _, raw = self.mutate_job(
            "POST", "/api/jobs/refresh-me/refresh")
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(status, 202)
        self.assertEqual(payload["job_id"], "refresh-me")
        self.assertEqual(payload["status"], "running")
        self.assertEqual(len(self.DeferredThread.instances), before + 1)

        self.app.history.put("no-id", {
            "status": "interrupted", "model": "minimax-h3",
            "prompt": "无 ID", "created_at": 90,
        })
        missing_id, _, _ = self.mutate_job(
            "POST", "/api/jobs/no-id/refresh")
        not_found, _, _ = self.mutate_job(
            "POST", "/api/jobs/missing/refresh")
        self.assertEqual(missing_id, 400)
        self.assertEqual(not_found, 404)


class RecoveryTests(unittest.TestCase):
    class DeferredThread:
        instances = []

        def __init__(self, target=None, daemon=None):
            self.target = target
            self.daemon = daemon
            self.__class__.instances.append(self)

        def start(self):
            return None

        def run(self):
            self.target()

    class RecoveryClient:
        def __init__(self):
            self.generate_calls = 0
            self.query_calls = []
            self.download_calls = []

        def generate(self, **_kwargs):
            self.generate_calls += 1
            raise AssertionError("恢复任务不得调用 generate")

        def query_task(self, model, task_id):
            self.query_calls.append((model, task_id))
            return {"Response": {"AigcVideoTask": {
                "TaskId": task_id, "Status": "FINISH", "ErrCode": 0,
                "Output": {
                    "FileInfos": [{"FileUrl": "https://vod.example/recovered.mp4"}],
                    "Usage": {"OutputSeconds": 5},
                }}}}

        def _is_terminal(self, model, query):
            return VidFastVideoClient(api_key="offline")._is_terminal(model, query)

        def _finalize(self, model, task_id, query):
            return VidFastVideoClient(api_key="offline")._finalize(
                model, task_id, query)

        def download_video(self, url, save_path):
            self.download_calls.append((url, save_path))
            path = Path(save_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"recovered")
            return str(path)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "output"
        self.client = self.RecoveryClient()
        self.client_base_urls = []
        self.DeferredThread.instances = []

    def make_app(self):
        def make_client(base_url=None):
            self.client_base_urls.append(base_url)
            return self.client

        app = WebUIApp(
            web_root=Path(__file__).with_name("webui"),
            output_root=self.output,
            key_loader=lambda: "configured",
            key_saver=lambda _key: None,
            client_factory=make_client,
            thread_factory=self.DeferredThread,
        )
        self.addCleanup(app.release_instance_lock)
        return app

    def test_restart_resumes_platform_task_without_generate(self):
        first = self.make_app()
        first.history.put("j1", {
            "status": "running", "model": "minimax-h3", "prompt": "恢复任务",
            "task_id": "T-recover", "save_name": "recovered.mp4",
            "created_at": 100, "base_url": "https://old.example/video",
        })

        first.release_instance_lock()
        restarted = self.make_app()
        self.assertEqual(restarted.public_job("j1")["status"], "running")
        restarted.resume_jobs()
        self.assertEqual(len(self.DeferredThread.instances), 1)
        self.DeferredThread.instances[0].run()

        self.assertEqual(self.client.generate_calls, 0)
        self.assertEqual(
            self.client.query_calls, [("minimax-h3", "T-recover")])
        self.assertEqual(self.client_base_urls[-1],
                         "https://old.example/video")
        recovered = restarted.public_job("j1")
        self.assertEqual(recovered["status"], "succeeded")
        self.assertTrue(Path(recovered["saved_path"]).is_file())
        self.assertEqual(restarted.history.get("j1")["status"], "succeeded")

    def test_restart_preserves_canvas_provenance_without_resubmitting(self):
        first = self.make_app()
        first.history.put("canvas-job", {
            "status": "running", "model": "minimax-h3",
            "prompt": "恢复画布任务", "task_id": "T-canvas",
            "save_name": "canvas.mp4", "created_at": 100,
            "source": "canvas", "canvas_id": "c1",
            "node_id": "gen1", "run_id": "run1",
            "confirmation_token": "never-on-disk",
        })
        first.release_instance_lock()

        restarted = self.make_app()
        restarted.resume_jobs()
        self.DeferredThread.instances[0].run()

        self.assertEqual(self.client.generate_calls, 0)
        self.assertEqual(
            self.client.query_calls, [("minimax-h3", "T-canvas")])
        recovered = restarted.public_job("canvas-job")
        self.assertEqual({key: recovered[key] for key in (
            "source", "canvas_id", "node_id", "run_id")}, {
                "source": "canvas", "canvas_id": "c1",
                "node_id": "gen1", "run_id": "run1",
            })
        persisted = restarted.history.path.read_text(encoding="utf-8")
        self.assertNotIn("confirmation_token", persisted)
        self.assertNotIn("never-on-disk", persisted)

    def test_restart_marks_unsubmitted_jobs_interrupted(self):
        first = self.make_app()
        first.history.put("j1", {
            "status": "submitting", "model": "minimax-h3",
            "prompt": "未取得 ID", "task_id": None})
        first.release_instance_lock()
        restarted = self.make_app()
        self.assertEqual(restarted.public_job("j1")["status"], "interrupted")
        restarted.resume_jobs()
        self.assertEqual(self.DeferredThread.instances, [])

    def test_restart_can_finish_download_from_saved_output_url_without_task_id(self):
        first = self.make_app()
        first.history.put("j-source", {
            "status": "downloading", "model": "minimax-h3",
            "prompt": "只恢复下载", "task_id": None,
            "source_url": "https://vod.example/already-finished.mp4",
            "save_name": "source-only.mp4", "created_at": 100,
        })
        first.release_instance_lock()
        restarted = self.make_app()
        restarted.resume_jobs()
        self.assertEqual(len(self.DeferredThread.instances), 1)
        self.DeferredThread.instances[0].run()
        recovered = restarted.public_job("j-source")
        self.assertEqual(recovered["status"], "succeeded")
        self.assertEqual(self.client.query_calls, [])
        self.assertEqual(
            self.client.download_calls[0][0],
            "https://vod.example/already-finished.mp4")


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output_root = Path(self.tmp.name) / "output"
        self.output_root.mkdir()
        self.video = self.output_root / "video.mp4"
        self.video.write_bytes(b"0123456789")
        self.app = WebUIApp(
            web_root=Path(__file__).with_name("webui"),
            output_root=self.output_root,
            key_loader=lambda: None,
            key_saver=lambda _key: None,
        )
        self.server = create_server("127.0.0.1", 0, self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def request(self, path, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        body = response.read()
        result = response.status, dict(response.getheaders()), body
        connection.close()
        return result

    def put_job(self, job_id="job", status="succeeded", saved_path=None):
        self.app.jobs.put(job_id, {
            "status": status,
            "saved_path": str(saved_path or self.video),
            "media_url": f"/media/{job_id}",
        })

    def test_unknown_and_unfinished_jobs_are_not_playable(self):
        self.assertEqual(self.request("/media/missing")[0], 404)
        self.put_job(status="running")
        self.assertEqual(self.request("/media/job")[0], 404)

    def test_path_outside_output_root_is_rejected(self):
        outside = Path(self.tmp.name) / "outside.mp4"
        outside.write_bytes(b"secret")
        self.put_job(saved_path=outside)
        status, _, _ = self.request("/media/job")
        self.assertEqual(status, 403)

    def test_full_video_response(self):
        self.put_job()
        status, headers, body = self.request("/media/job")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"0123456789")
        self.assertEqual(headers["Content-Type"], "video/mp4")
        self.assertEqual(headers["Accept-Ranges"], "bytes")
        self.assertEqual(headers["Content-Length"], "10")

    def test_single_byte_range_response(self):
        self.put_job()
        status, headers, body = self.request(
            "/media/job", headers={"Range": "bytes=1-3"})
        self.assertEqual(status, 206)
        self.assertEqual(body, b"123")
        self.assertEqual(headers["Content-Range"], "bytes 1-3/10")
        self.assertEqual(headers["Content-Length"], "3")

    def test_multiple_or_invalid_ranges_are_rejected(self):
        self.put_job()
        self.assertEqual(self.request(
            "/media/job", headers={"Range": "bytes=0-1,3-4"})[0], 416)
        self.assertEqual(self.request(
            "/media/job", headers={"Range": "bytes=99-100"})[0], 416)


class StaticContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).with_name("webui")
        cls.html = (root / "index.html").read_text(encoding="utf-8")
        cls.css = (root / "style.css").read_text(encoding="utf-8")
        cls.js = (root / "app.js").read_text(encoding="utf-8")

    def test_html_contains_complete_composer_contract(self):
        required_ids = [
            "app", "app-header", "status-panel", "result-video", "composer",
            "prompt", "asset-strip", "asset-input", "add-assets", "model-select",
            "settings-toggle", "settings-panel", "send-button", "confirm-dialog",
            "key-dialog", "error-banner", "task-sidebar", "task-list",
            "task-toggle", "sidebar-backdrop", "history-warning",
        ]
        for element_id in required_ids:
            with self.subTest(element_id=element_id):
                self.assertIn(f'id="{element_id}"', self.html)
        self.assertIn('accept="image/*,video/*,audio/*"', self.html)
        self.assertIn('aria-label="添加图片、视频或音频"', self.html)

    def test_registry_parameter_mount_and_probe_controls_exist(self):
        for element_id in (
                "model-parameters", "probe-model", "probe-start",
                "probe-cancel", "probe-reset", "probe-status",
                "probe-progress", "probe-last-result"):
            with self.subTest(element_id=element_id):
                self.assertIn(f'id="{element_id}"', self.html)

    def test_frontend_renders_only_supported_parameters_from_bootstrap(self):
        self.assertIn("function renderModelParameters", self.js)
        self.assertIn("model.parameters", self.js)
        self.assertIn("function buildParameterInput", self.js)
        for parameter_type in (
                'case "integer"', 'case "select"', 'case "boolean"',
                'case "text"', 'case "textarea"'):
            self.assertIn(parameter_type, self.js)
        self.assertIn("不支持的参数控件类型", self.js)
        self.assertNotIn('id="seedance-duration"', self.html)
        self.assertNotIn('id="h3-duration"', self.html)
        self.assertNotIn("innerHTML", self.js)

    def test_model_switching_persists_independent_registry_values(self):
        self.assertIn("modelValues: {}", self.js)
        self.assertIn("state.modelValues[model.id]", self.js)
        self.assertIn("input.dataset.parameterName", self.js)
        self.assertIn("persistModelParameters", self.js)

    def test_probe_requires_confirmation_and_polls_every_two_seconds(self):
        self.assertRegex(self.js, r"probeStart\.addEventListener")
        self.assertIn("window.confirm", self.js)
        self.assertIn("预计 6–8 次素材上传，不创建视频任务", self.js)
        self.assertIn('fetch("/api/probe"', self.js)
        self.assertIn("scheduleProbePoll", self.js)
        self.assertIn("function scheduleProbePoll(delay = 2000)", self.js)
        self.assertIn("window.setTimeout(pollProbe, delay)", self.js)
        self.assertNotRegex(self.js, r"saveConfig[\s\S]{0,400}startProbe\(")

    def test_probe_ui_explains_h3_and_renders_all_stages(self):
        self.assertIn("使用注册表实测上限 ${formatBinaryLimit(rule.hard_bytes)}", self.js)
        self.assertNotIn(
            '"使用注册表实测上限 30MiB；任务接口不用于探测"',
            self.js)
        for token in ("连接", "认证", "创建临时素材组", "尺寸测试", "清理临时素材组", "保存结果"):
            self.assertIn(token, self.js)
        self.assertIn("cleanup_warning", self.js)
        self.assertIn('method: "DELETE"', self.js)

    def test_image_asset_roles_are_user_selectable_and_registry_driven(self):
        for token in (
                "function imageRoleOptions", "function updateAssetRole",
                'first_frame_max', 'last_frame_max',
                'roleSelect.className = "asset-role"',
                'roleSelect.addEventListener("change"',
                'role: asset.role'):
            with self.subTest(token=token):
                self.assertIn(token, self.js)
        for label in ("参考图", "首帧", "尾帧"):
            self.assertIn(label, self.js)
        self.assertIn("other.role === nextRole", self.js)
        self.assertIn("首尾帧模式与 Reference 模式互斥", self.js)

    def test_probe_terminal_state_keeps_last_stage_and_valid_result_context(self):
        self.assertIn("probeStagesById: {}", self.js)
        self.assertIn("state.probeStagesById[probe.probe_id]", self.js)
        self.assertIn("保留上次有效结果", self.js)

    def test_probe_reads_persisted_capability_and_reset_restores_default(self):
        for token in (
                "bootstrap.image_capabilities", "registry_default",
                "last_valid", "checked_at", "source",
                "refreshConnectionCapabilities",
                "上次有效检测", "当前使用注册表默认"):
            self.assertIn(token, self.js)
        self.assertIn("capability.last_valid = null", self.js)
        self.assertRegex(
            self.js,
            r"keyStatus\.addEventListener[\s\S]{0,500}"
            r"refreshConnectionCapabilities\(")

    def test_probe_start_error_remains_visible_after_controls_reset(self):
        self.assertRegex(
            self.js,
            r"catch \(error\) \{\s+renderProbePanel\(\);\s+"
            r"els\.probeStatus\.textContent = `无法开始检测")

    def test_page_lifecycle_does_not_stop_persistent_polling(self):
        self.assertNotIn("stopClientPolling", self.js)
        self.assertNotRegex(
            self.js,
            r"addEventListener\([\"']pagehide[\"']")

    def test_probe_and_media_report_styles_are_responsive(self):
        for selector in (
                ".media-report", ".media-notice-warning",
                ".media-notice-error", ".probe-panel",
                ".probe-progress", ".probe-cleanup-warning"):
            self.assertIn(selector, self.css)
        self.assertRegex(
            self.css,
            r"@media \(max-width:\s*640px\)[\s\S]+\.probe-actions[\s\S]+min-height:\s*44px")

    def test_readme_documents_registry_media_probe_and_proxy_workflows(self):
        readme = Path(__file__).with_name("README.md").read_text(encoding="utf-8")
        for token in (
                "<4MiB", "URL 模式", "10–30MiB", "q90", "q85", "q80",
                "不会覆盖原文件", "第 6 张", "6–8 次", "临时素材组",
                "H3 不支持", "model_registry.json", "Python 适配器",
                "重启 WebUI"):
            with self.subTest(token=token):
                self.assertIn(token, readme)

    def test_css_has_intentional_tokens_accessibility_and_responsiveness(self):
        for token in ("--canvas", "--surface", "--ink", "--muted", "--line", "--accent"):
            self.assertIn(token, self.css)
        self.assertIn(":focus-visible", self.css)
        self.assertIn("@media (max-width:", self.css)
        self.assertIn("prefers-reduced-motion", self.css)
        self.assertNotIn("linear-gradient", self.css)

    def test_mobile_grid_items_cannot_expand_composer(self):
        self.assertRegex(
            self.css, r"#composer\s*\{[^}]*min-width:\s*0")
        self.assertRegex(
            self.css, r"\.settings-panel\s*>\s*label\s*\{[^}]*min-width:\s*0")

    def test_javascript_uses_monotonic_kind_counters(self):
        self.assertIn("counters: { image: 0, video: 0, audio: 0 }", self.js)
        self.assertRegex(
            self.js, r"function nextNumber\(kind\)[\s\S]+counters\[kind\] \+= 1")
        self.assertIn("state.assets = state.assets.filter", self.js)
        self.assertNotRegex(self.js, r"assets\.forEach\([^)]*index[^)]*\).*label")

    def test_javascript_inserts_mentions_and_submits_with_session_header(self):
        self.assertIn("function insertMention", self.js)
        self.assertIn("`@${asset.label}`", self.js)
        self.assertIn('"X-VidFast-Session": state.sessionToken', self.js)
        self.assertIn('fetch("/api/jobs"', self.js)
        self.assertIn("/api/jobs/${jobId}", self.js)
        self.assertIn("setTimeout", self.js)

    def test_model_settings_are_registry_driven_and_integer_inputs_are_free_form(self):
        self.assertIn('id="model-parameters"', self.html)
        self.assertNotIn('id="seedance-settings"', self.html)
        self.assertNotIn('id="h3-settings"', self.html)
        for token in (
                'input.type = "number"', 'input.min = String(parameter.min)',
                'input.max = String(parameter.max)', 'input.step = "1"'):
            self.assertIn(token, self.js)
        self.assertNotIn('id="duration-select"', self.html)

    def test_connection_dialog_contains_editable_base_url(self):
        self.assertIn('id="base-url-input"', self.html)
        self.assertIn('type="url"', self.html)
        self.assertIn('/api/config', self.js)
        self.assertNotIn('fetch("/api/key"', self.js)

    def test_active_model_request_uses_only_registered_fields(self):
        self.assertIn("for (const parameter of model.parameters)", self.js)
        self.assertIn("request[parameter.name] = values[parameter.name]", self.js)
        self.assertNotIn('request.watermark = controls.watermark.checked', self.js)
        self.assertNotIn('request.enhance_prompt = controls.enhance.checked', self.js)

    def test_paid_confirmation_poll_recovery_and_shortcut_are_present(self):
        for text in ("提示词", "素材编号", "保存文件", "预计输出费用"):
            self.assertIn(text, self.js)
        self.assertIn("function billingSummary", self.js)
        self.assertIn("warnings.per_second_rates", self.js)
        self.assertIn("pollFailures", self.js)
        self.assertIn("重新查询", self.js)
        self.assertIn("event.metaKey || event.ctrlKey", self.js)
        self.assertIn("formatBytes", self.js)
        self.assertIn("kindForModel", self.js)
        self.assertIn("rule.extensions", self.js)

    def test_h3_extra_image_cost_requires_explicit_browser_confirmation(self):
        self.assertIn("confirm_extra_image_cost", self.js)
        self.assertIn("window.confirm", self.js)
        self.assertIn("第 ${imageCostAfter + 1} 张起每张图片约 ${imageCostEach} 元", self.js)
        self.assertIn("本次有 ${extraImages} 张额外图片", self.js)
        self.assertRegex(
            self.js,
            r"state\.assets\.filter\(\(asset\) => asset\.kind === \"image\"\)")

    def test_registry_metadata_drives_asset_limits_without_legacy_limits(self):
        self.assertNotIn("bootstrap.limits", self.js)
        for token in (
                'model.assets[kind].max_count',
                'model.modes',
                'warnings.image_cost_after',
                'warnings.image_cost_each'):
            self.assertIn(token, self.js)

    def test_registry_parameter_renderer_does_not_use_legacy_model_shapes(self):
        for legacy in ("model.resolutions", "model.ratios", "model.defaults"):
            self.assertNotIn(legacy, self.js)
        self.assertIn("function renderModelParameters", self.js)
        self.assertIn("function buildParameterInput", self.js)

    def test_media_reports_have_a_safe_rendering_mount_and_changed_details(self):
        self.assertIn('id="media-reports"', self.html)
        for token in (
                "job.media_reports", "media-report-card", "优化前",
                "输出格式", "质量 q", "尺寸"):
            self.assertIn(token, self.js)
        self.assertIn(".media-report-card", self.css)
        self.assertNotIn("report.path", self.js)

    def test_media_reports_are_attached_to_the_matching_original_asset_card(self):
        for token in (
                "function applyMediaReportsToAssets", "asset.mediaReport",
                "job.assets", "report.label === jobAsset.label",
                "asset-preflight"):
            self.assertIn(token, self.js)
        self.assertIn(".asset-preflight", self.css)

    def test_static_assets_have_no_remote_dependency(self):
        combined = self.html + self.css + self.js
        self.assertNotRegex(combined, r"(?:src|href)=[\"']https?://")
        self.assertNotIn("@import url", self.css)

    def test_task_sidebar_has_history_actions_and_no_platform_branding(self):
        combined = self.html + self.js
        self.assertNotIn("端脑", combined)
        self.assertIn('fetch("/api/jobs")', self.js)
        self.assertIn('method: "DELETE"', self.js)
        self.assertIn("/refresh`", self.js)
        self.assertIn("jobLabels", self.js)
        self.assertIn("renderTaskList", self.js)
        self.assertIn("sidebar-open", self.js)
        self.assertIn("const selected = state.selectedJobId === jobId", self.js)
        self.assertIn("if (selected) renderJob(job)", self.js)
        self.assertIn("state.activeJob && activeJob && !isActiveJob(activeJob)", self.js)
        self.assertRegex(
            self.css, r"@media \(max-width:\s*760px\)[\s\S]+#task-sidebar")

    def test_frontend_derives_extensions_modes_labels_and_costs_from_registry(self):
        for token in (
                "function kindForModel", "model.assets", ".extensions",
                "model.modes", "model.warnings", "modelLabelFor"):
            self.assertIn(token, self.js)
        self.assertNotIn('request.model === "seedance-2.0"', self.js)
        self.assertNotIn('request.model === "minimax-h3"', self.js)
        self.assertNotIn('selected.id === "minimax-h3"', self.js)

    def test_frontend_schedules_non_generating_preflight_on_relevant_changes(self):
        for token in (
                'fetch("/api/preflight"', "scheduleMediaPreflight",
                "runMediaPreflight", "applyPreflightReports"):
            self.assertIn(token, self.js)
        self.assertRegex(
            self.js,
            r"input\.addEventListener\(\"input\"[\s\S]{0,180}"
            r"scheduleMediaPreflight\(")
        self.assertRegex(
            self.js,
            r"async function openConfirmation\([\s\S]{0,300}"
            r"await runMediaPreflight\(")

    def test_frontend_revalidates_public_video_url_before_link_sink(self):
        self.assertIn("function safeHTTPURL", self.js)
        self.assertIn("function safeLocalMediaURL", self.js)
        self.assertIn('["http:", "https:"]', self.js)
        self.assertIn("url.username || url.password", self.js)
        self.assertIn('raw !== raw.trim()', self.js)
        self.assertIn('authority[1].includes("%")', self.js)
        self.assertIn('url.search = ""', self.js)
        self.assertIn('url.hash = ""', self.js)
        self.assertNotIn("recovery.href = job.source_url", self.js)
        self.assertNotIn(
            "els.resultVideo.src = job.media_url ||", self.js)

    def test_probe_poll_retries_transient_get_failures_with_bounded_backoff(self):
        self.assertIn("probePollFailures", self.js)
        self.assertRegex(
            self.js,
            r"probeIsActive\(state\.probeState\)[\s\S]{0,220}"
            r"scheduleProbePoll\(")
        self.assertRegex(self.js, r"probePollFailures\s*<=\s*5")


class LauncherTests(unittest.TestCase):
    def test_parser_defaults_to_loopback(self):
        args = _build_parser().parse_args([])
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 8765)
        self.assertFalse(args.no_browser)
        self.assertFalse(hasattr(args, "allow_remote"))

    def test_non_loopback_is_always_rejected(self):
        with self.assertRaises(WebUIError) as cm:
            _validate_bind_host("0.0.0.0")
        self.assertIn("仅允许本机", str(cm.exception))

    def test_server_factory_itself_rejects_non_loopback_bind(self):
        app = mock.Mock()
        app.allowed_hosts = set()
        with self.assertRaises(WebUIError) as caught:
            create_server("0.0.0.0", 0, app)
        self.assertEqual(caught.exception.code, "remote_bind_denied")
        app.acquire_instance_lock.assert_not_called()

    def test_server_url_uses_bound_ephemeral_port(self):
        server = mock.Mock(server_address=("127.0.0.1", 43210))
        self.assertEqual(_server_url(server, "127.0.0.1"),
                         "http://127.0.0.1:43210/")

    def test_no_browser_suppresses_open_and_server_closes(self):
        class FakeServer:
            server_address = ("127.0.0.1", 43210)

            def __init__(self):
                self.closed = False

            def serve_forever(self):
                raise KeyboardInterrupt

            def server_close(self):
                self.closed = True

        fake = FakeServer()
        browser_open = mock.Mock()
        printer = mock.Mock()
        args = _build_parser().parse_args(["--port", "0", "--no-browser"])
        result = run_server(
            args, server_factory=lambda _host, _port: fake,
            browser_open=browser_open, printer=printer)
        self.assertEqual(result, 0)
        browser_open.assert_not_called()
        self.assertTrue(fake.closed)
        printed = "\n".join(call.args[0] for call in printer.call_args_list)
        self.assertIn("http://127.0.0.1:43210/", printed)

    def test_server_exposes_application_and_launcher_resumes_jobs(self):
        app = mock.Mock()
        app.allowed_hosts = set()
        server = create_server("127.0.0.1", 0, app)
        self.addCleanup(server.server_close)
        self.assertIs(server.application, app)

        class FakeServer:
            server_address = ("127.0.0.1", 43210)
            application = mock.Mock()

            def serve_forever(self):
                raise KeyboardInterrupt

            def server_close(self):
                return None

        fake = FakeServer()
        args = _build_parser().parse_args(["--no-browser"])
        run_server(args, server_factory=lambda _host, _port: fake,
                   browser_open=mock.Mock(), printer=mock.Mock())
        fake.application.resume_jobs.assert_called_once_with()

    def test_second_server_for_same_output_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            first_app = WebUIApp(output_root=output)
            first_app.history.put("untouched", {
                "status": "queued", "task_id": None, "prompt": "q"})
            first = create_server("127.0.0.1", 0, first_app)
            self.addCleanup(first.server_close)
            with self.assertRaises(WebUIError) as cm:
                WebUIApp(output_root=output)
            self.assertIn("已经在运行", str(cm.exception))
            self.assertEqual(
                first_app.history.get("untouched")["status"], "queued")


if __name__ == "__main__":
    unittest.main(verbosity=2)
