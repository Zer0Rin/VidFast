#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VidFast WebUI 持久任务仓库的离线测试。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vidfast_task_store import PersistentTaskStore


class PersistentTaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "tasks.json"
        self.now = 1000
        self.store = PersistentTaskStore(
            self.path, limit=100, clock=lambda: self.now)

    def test_put_writes_versioned_json_and_reloads(self):
        self.store.put("j1", {
            "status": "running", "model": "minimax-h3",
            "prompt": "一个测试任务", "task_id": "T1",
            "created_at": 900,
        })
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["jobs"][0]["id"], "j1")
        self.assertFalse(Path(str(self.path) + ".tmp").exists())

        reloaded = PersistentTaskStore(self.path)
        self.assertEqual(reloaded.get("j1")["task_id"], "T1")
        self.assertEqual(reloaded.get("j1")["prompt"], "一个测试任务")

    def test_long_lived_store_observes_external_job_updates(self):
        other = PersistentTaskStore(self.path, clock=lambda: 1001)
        other.put("mcp-job", {
            "status": "running", "provider": "comfyui", "task_id": "prompt-1",
        })
        self.assertEqual(self.store.get("mcp-job")["task_id"], "prompt-1")
        other.update("mcp-job", status="succeeded")
        self.assertEqual(self.store.list()[0]["status"], "succeeded")

    def test_history_file_is_only_readable_by_current_user(self):
        self.store.put("j1", {"status": "running", "prompt": "private"})
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_private_raw_and_input_urls_are_not_persisted(self):
        self.store.put("j1", {
            "status": "running", "prompt": "p", "task_id": "T1",
            "_request": {"secret": True},
            "_upload_dir": "/private/tmp/upload",
            "raw": {"Input": {"Url": "https://signed-input.example/x"}},
            "source_url": "https://output.example/video.mp4",
            "assets": [{
                "label": "图片 1", "kind": "image", "name": "face.png",
                "path": "/private/tmp/face.png", "signed_url": "secret",
            }],
        })
        text = self.path.read_text(encoding="utf-8")
        self.assertNotIn("_request", text)
        self.assertNotIn("_upload_dir", text)
        self.assertNotIn('"raw"', text)
        self.assertNotIn("signed-input", text)
        self.assertNotIn("/private/tmp", text)
        self.assertNotIn('"signed_url"', text)
        self.assertIn("https://output.example/video.mp4", text)
        asset = json.loads(text)["jobs"][0]["assets"][0]
        self.assertEqual(asset, {
            "label": "图片 1", "kind": "image", "name": "face.png"})

    def test_canvas_provenance_is_closed_and_sanitized(self):
        record = self.store.put("j1", {
            "status": "running", "source": "canvas", "canvas_id": "c1",
            "node_id": "n1", "run_id": "r1",
            "confirmation_token": "confirmation-secret",
            "snapshot_hash": "hash-secret",
            "asset_paths": {"a": "/Users/alice/private.png"},
        })
        self.assertEqual({key: record[key] for key in (
            "source", "canvas_id", "node_id", "run_id")}, {
                "source": "canvas", "canvas_id": "c1",
                "node_id": "n1", "run_id": "r1",
            })
        persisted = self.path.read_text(encoding="utf-8")
        for marker in (
                "confirmation_token", "confirmation-secret", "snapshot_hash",
                "hash-secret", "asset_paths", "/Users/alice"):
            self.assertNotIn(marker, persisted)

    def test_invalid_provenance_values_serialize_to_none(self):
        invalid = self.store.put("j1", {
            "source": "admin", "canvas_id": "../../canvas",
            "node_id": "node.with.dot", "run_id": "r" * 129,
        })
        self.assertEqual({key: invalid[key] for key in (
            "source", "canvas_id", "node_id", "run_id")}, {
                "source": None, "canvas_id": None,
                "node_id": None, "run_id": None,
            })
        quick = self.store.put("j2", {"source": "quick"})
        self.assertEqual(quick["source"], "quick")

    def test_comfyui_job_fields_are_closed_and_persisted(self):
        record = self.store.put("j1", {
            "status": "succeeded", "provider": "comfyui",
            "workflow_id": "upscale_portrait",
            "result_asset_ids": ["asset1", "../bad", "asset2"],
            "attached": True,
        })
        self.assertEqual(record["provider"], "comfyui")
        self.assertEqual(record["workflow_id"], "upscale_portrait")
        self.assertEqual(record["result_asset_ids"], ["asset1", "asset2"])
        self.assertIs(record["attached"], True)

    def test_public_record_and_disk_defensively_sanitize_allowed_fields(self):
        signed = "https://vod.example/result.mp4?token=signed-secret#player"
        record = {
            "status": "failed",
            "model": "seedance-2.0",
            "prompt": "api_key=prompt-secret draw a lighthouse",
            "task_id": "T1",
            "provider_status": "Authorization=Bearer status-secret",
            "error": (
                "fetch https://cdn.example/x?signature=error-secret; "
                "Authorization: Bearer terminal-secret; " + "x" * 4000),
            "usage": {
                "completion_tokens": 9,
                "details": {
                    "cached_tokens": 2,
                    "api_key": "nested-secret",
                },
                "Authorization": "Bearer usage-secret",
                "message": "usage-message-secret",
            },
            "source_url": signed,
            "unknown": {"api_key": "unknown-secret"},
        }
        public = self.store.public_record("j1", record)
        self.store.put("j1", record)
        persisted = json.loads(
            self.path.read_text(encoding="utf-8"))["jobs"][0]
        for value in (public, persisted):
            rendered = json.dumps(value, ensure_ascii=False)
            for secret in (
                    "prompt-secret", "status-secret", "error-secret",
                    "terminal-secret", "nested-secret", "usage-secret",
                    "usage-message-secret", "signed-secret",
                    "unknown-secret"):
                self.assertNotIn(secret, rendered)
            self.assertNotIn("unknown", value)
            self.assertEqual(
                value["source_url"], "https://vod.example/result.mp4")
            self.assertLessEqual(len(value["error"]), 512)
            self.assertEqual(value["usage"], {
                "completion_tokens": 9,
                "details": {"cached_tokens": 2},
            })

    def test_invalid_or_credentialed_result_urls_are_not_public_or_persisted(self):
        for index, source_url in enumerate((
                "javascript:alert(1)",
                "/relative/out.mp4",
                "//vod.example/out.mp4",
                "https://user:pass@vod.example/out.mp4",
                "https://vod.example\t.evil/out.mp4",
                "https://vod.example\\@evil.example/out.mp4",
                "https://user%3Apass%40evil.example/out.mp4",
                "https://%2F%2Fevil.example/out.mp4",
                "https://vod.example/\ud800",
        )):
            with self.subTest(source_url=source_url):
                job_id = f"j{index}"
                result = self.store.put(job_id, {
                    "status": "download_failed", "source_url": source_url,
                })
                self.assertIsNone(result["source_url"])
                self.assertIsNone(self.store.public_record(
                    job_id, {"source_url": source_url})["source_url"])

    def test_loaded_allowed_fields_are_sanitized_before_public_access(self):
        self.path.write_text(json.dumps({
            "version": 1,
            "jobs": [{
                "id": "j1", "status": "failed",
                "error": "Authorization=Bearer loaded-secret",
                "source_url": "https://vod.example/x?token=loaded-signature",
                "usage": {"OutputSeconds": 4, "api_key": "usage-secret"},
            }],
        }), encoding="utf-8")
        loaded = PersistentTaskStore(self.path)
        record = loaded.get("j1")
        rendered = json.dumps(record, ensure_ascii=False)
        self.assertNotIn("loaded-secret", rendered)
        self.assertNotIn("loaded-signature", rendered)
        self.assertNotIn("usage-secret", rendered)
        self.assertEqual(record["source_url"], "https://vod.example/x")
        self.assertEqual(record["usage"], {"OutputSeconds": 4})

        # Loading is also a security migration boundary: an old v1 file may
        # already contain values that the current serializer no longer allows.
        # Do not leave those secrets on disk until some unrelated mutation.
        persisted = self.path.read_text(encoding="utf-8")
        self.assertNotIn("loaded-secret", persisted)
        self.assertNotIn("loaded-signature", persisted)
        self.assertNotIn("usage-secret", persisted)
        migrated = json.loads(persisted)["jobs"][0]
        self.assertEqual(migrated["source_url"], "https://vod.example/x")
        self.assertEqual(migrated["usage"], {"OutputSeconds": 4})

    def test_failed_security_migration_keeps_valid_history_available(self):
        self.path.write_text(json.dumps({
            "version": 1,
            "jobs": [{
                "id": "j1", "status": "failed",
                "error": "api_key=old-secret",
            }],
        }), encoding="utf-8")
        with mock.patch.object(
                PersistentTaskStore, "_persist_locked",
                side_effect=OSError("disk full")):
            loaded = PersistentTaskStore(self.path)

        self.assertIsNotNone(loaded.get("j1"))
        self.assertNotIn("old-secret", loaded.get("j1")["error"])
        self.assertTrue(self.path.exists())
        self.assertEqual(list(self.root.glob("tasks.corrupt-*.json")), [])
        self.assertIn("无法安全更新", loaded.load_warning)

    def test_cleanup_warning_is_explicitly_persisted_and_redacted(self):
        record = self.store.put("j1", {
            "status": "succeeded",
            "cleanup_warning": (
                "本地临时文件清理失败；"
                "Authorization=Bearer cleanup-secret"),
        })
        self.assertIn("本地临时文件清理失败", record["cleanup_warning"])
        self.assertNotIn("cleanup-secret", record["cleanup_warning"])
        persisted = self.path.read_text(encoding="utf-8")
        self.assertIn("cleanup_warning", persisted)
        self.assertNotIn("cleanup-secret", persisted)

    def test_quoted_credentials_with_spaces_are_fully_redacted(self):
        record = self.store.put("j1", {
            "status": "failed",
            "error": (
                '{"api_key":"multi word secret"}; '
                '{"Authorization":"Bearer another secret value"}; '
                '{"refresh_token":"refresh secret value"}; '
                '{"private_key":"private secret value"}'),
        })
        self.assertNotIn("multi word secret", record["error"])
        self.assertNotIn("another secret value", record["error"])
        self.assertNotIn("refresh secret value", record["error"])
        self.assertNotIn("private secret value", record["error"])
        self.assertNotIn("word secret", record["error"])

    def test_lone_surrogate_is_replaced_before_json_persistence(self):
        record = self.store.put("j1", {
            "status": "failed",
            "error": "provider sent \ud800 api_key=surrogate-secret",
            "source_url": "https://vod.example/\ud800",
            "usage": {"tokens\ud800": 7, "tokens": 3},
        })
        self.assertIn("\ufffd", record["error"])
        self.assertNotIn("surrogate-secret", record["error"])
        self.assertIsNone(record["source_url"])
        self.assertEqual(record["usage"], {"tokens": 3})
        persisted = self.path.read_text(encoding="utf-8")
        self.assertIn("\ufffd", persisted)

    def test_media_reports_are_whitelisted_and_strip_all_paths(self):
        self.store.put("j1", {
            "status": "queued", "prompt": "p",
            "media_reports": [{
                "label": "图片 1", "changed": True,
                "path": "/private/tmp/prepared.jpg",
                "before": {
                    "format": "png", "bytes": 8000000, "width": 2048,
                    "height": 2048, "has_alpha": False,
                    "path": "/private/tmp/source.png",
                },
                "after": {
                    "format": "jpeg", "bytes": 3900000, "width": 2048,
                    "height": 2048, "has_alpha": False,
                    "path": "/private/tmp/prepared.jpg",
                },
                "quality": 85,
                "notices": [{
                    "level": "warning", "code": "large_file",
                    "message": "文件较大", "path": "/private/tmp/source.png",
                }],
            }],
        })
        text = self.path.read_text(encoding="utf-8")
        self.assertNotIn("/private/tmp", text)
        self.assertNotIn('"path"', text)
        report = json.loads(text)["jobs"][0]["media_reports"][0]
        self.assertEqual(report, {
            "label": "图片 1", "changed": True,
            "before": {
                "format": "png", "bytes": 8000000, "width": 2048,
                "height": 2048, "has_alpha": False,
            },
            "after": {
                "format": "jpeg", "bytes": 3900000, "width": 2048,
                "height": 2048, "has_alpha": False,
            },
            "quality": 85,
            "notices": [{
                "level": "warning", "code": "large_file",
                "message": "文件较大",
            }],
        })

    def test_list_is_newest_first_and_limit_is_enforced(self):
        for index in range(101):
            self.now = 1000 + index
            self.store.put(f"j{index}", {
                "status": "succeeded", "prompt": str(index)})
        jobs = self.store.list()
        self.assertEqual(len(jobs), 100)
        self.assertEqual(jobs[0]["id"], "j100")
        self.assertEqual(jobs[-1]["id"], "j1")
        self.assertIsNone(self.store.get("j0"))

    def test_update_is_persisted_and_returns_defensive_copy(self):
        self.store.put("j1", {"status": "queued", "prompt": "p"})
        self.now = 1010
        result = self.store.update("j1", status="running", task_id="T1")
        result["status"] = "tampered"
        self.assertEqual(self.store.get("j1")["status"], "running")
        self.assertEqual(
            PersistentTaskStore(self.path).get("j1")["task_id"], "T1")

    def test_remove_does_not_delete_generated_video(self):
        video = self.root / "result.mp4"
        video.write_bytes(b"video")
        self.store.put("j1", {
            "status": "succeeded", "saved_path": str(video)})
        self.assertTrue(self.store.remove("j1"))
        self.assertIsNone(self.store.get("j1"))
        self.assertTrue(video.exists())
        self.assertFalse(self.store.remove("missing"))

    def test_corrupt_file_is_backed_up_and_reports_warning(self):
        self.path.write_text("not-json", encoding="utf-8")
        store = PersistentTaskStore(self.path, clock=lambda: 1234)
        self.assertEqual(store.list(), [])
        self.assertIn("损坏", store.load_warning)
        backups = list(self.root.glob("tasks.corrupt-1234.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "not-json")
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)

    def test_restart_marks_only_unsubmitted_work_interrupted(self):
        self.store.put("queued", {
            "status": "queued", "task_id": None, "prompt": "q"})
        self.store.put("submitting", {
            "status": "submitting", "task_id": None, "prompt": "s"})
        self.store.put("running", {
            "status": "running", "task_id": "T1", "prompt": "r"})
        changed = self.store.mark_interrupted()
        self.assertEqual(set(changed), {"queued", "submitting"})
        self.assertEqual(self.store.get("queued")["status"], "interrupted")
        self.assertEqual(self.store.get("submitting")["status"], "interrupted")
        self.assertEqual(self.store.get("running")["status"], "running")


if __name__ == "__main__":
    unittest.main(verbosity=2)
