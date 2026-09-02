#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VidFast 与 Codex 本地任务邮箱的离线测试。"""

import json
import tempfile
import unittest
from pathlib import Path

from vidfast_canvas_assets import CanvasAssetStore
from vidfast_canvas_store import CanvasStore
from vidfast_codex_mailbox import CodexMailbox, CodexMailboxError


PNG_BYTES = b"\x89PNG\r\n\x1a\nmailbox-image"


class CodexMailboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        canvas_ids = iter(("canvas-1", "canvas-smart"))
        self.canvases = CanvasStore(
            self.root, clock=lambda: 1000,
            id_factory=lambda: next(canvas_ids))
        asset_ids = iter(("asset-1", "asset-2", "asset-3"))
        self.assets = CanvasAssetStore(
            self.root, self.canvases, clock=lambda: 1000,
            id_factory=lambda: next(asset_ids),
            mime_probe=lambda _path: "image/png")
        canvas = self.canvases.create_canvas("default", "Codex 协作")
        self.canvas = self.canvases.save_canvas(canvas["id"], 0, {
            "title": "Codex 协作",
            "nodes": [{
                "id": "prompt-1", "type": "prompt",
                "position": {"x": 10, "y": 20},
                "data": {"text": "画一艘纸船"},
            }],
            "edges": [],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        })
        run_ids = iter(("run-1", "run-2", "run-3"))
        self.mailbox = CodexMailbox(
            self.root, self.canvases, self.assets,
            clock=lambda: 1000, id_factory=lambda: next(run_ids))

    def _request(self):
        return self.mailbox.create_request(
            self.canvas["id"], ["prompt-1"], "codex_image",
            self.canvas["revision"])

    def _write_delivery(self, request, *, with_image=True, node_id="prompt-1"):
        delivery = (
            self.root / "codex" / self.canvas["id"] /
            "deliveries" / request["run_id"])
        files = delivery / "files"
        files.mkdir(parents=True)
        (delivery / "result.md").write_text(
            "纸船漂浮在雨夜街道。", encoding="utf-8")
        manifest_files = []
        if with_image:
            (files / "result.png").write_bytes(PNG_BYTES)
            manifest_files.append({
                "path": "files/result.png", "mime_type": "image/png",
            })
        manifest = {
            "schema_version": 1,
            "canvas_id": self.canvas["id"],
            "node_id": node_id,
            "run_id": request["run_id"],
            "output_kind": "image" if with_image else "text",
            "text_file": "result.md",
            "files": manifest_files,
            "summary": "Codex 完成交付",
            "created_at": 1000,
        }
        (delivery / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        (delivery / "READY").write_bytes(b"")
        return delivery

    def test_request_freezes_revision_graph_and_survives_reopen(self):
        request = self._request()

        self.assertEqual(request["status"], "waiting_codex")
        self.assertEqual(request["canvas_revision"], 1)
        self.assertEqual(request["snapshot"]["nodes"][0]["id"], "prompt-1")
        request_path = (
            self.root / "codex" / self.canvas["id"] /
            "requests" / "run-1.json")
        self.assertEqual(json.loads(request_path.read_text(encoding="utf-8")), request)
        context = request_path.parents[1] / "context.md"
        self.assertIn(self.canvas["id"], context.read_text(encoding="utf-8"))
        reopened = CodexMailbox(
            self.root, self.canvases, self.assets, clock=lambda: 1001)
        self.assertEqual(
            reopened.get_request(self.canvas["id"], "run-1"), request)

    def test_request_snapshot_is_dependency_ordered_and_rejects_cycles(self):
        latest = self.canvases.get_canvas(self.canvas["id"])
        nodes = [
            {"id": "image-1", "type": "image_generation",
             "position": {"x": 400, "y": 0},
             "data": {"prompt": "", "parameters": {}}},
            {"id": "prompt-1", "type": "prompt",
             "position": {"x": 0, "y": 0}, "data": {"text": "纸船"}},
            {"id": "llm-1", "type": "llm", "position": {"x": 200, "y": 0},
             "data": {"prompt": "", "parameters": {}}},
        ]
        latest = self.canvases.save_canvas(latest["id"], latest["revision"], {
            "title": latest["title"], "nodes": nodes,
            "edges": [
                {"id": "e1", "source": "prompt-1", "target": "llm-1"},
                {"id": "e2", "source": "llm-1", "target": "image-1"},
            ],
            "viewport": latest["viewport"],
        })

        request = self.mailbox.create_request(
            latest["id"], ["image-1", "llm-1", "prompt-1"],
            "workflow", latest["revision"])

        self.assertEqual(
            [node["id"] for node in request["snapshot"]["nodes"]],
            ["prompt-1", "llm-1", "image-1"],
        )

        cyclic = self.canvases.get_canvas(latest["id"])
        cyclic = self.canvases.save_canvas(cyclic["id"], cyclic["revision"], {
            "title": cyclic["title"], "nodes": nodes,
            "edges": [
                {"id": "e1", "source": "prompt-1", "target": "llm-1"},
                {"id": "e2", "source": "llm-1", "target": "image-1"},
                {"id": "e3", "source": "image-1", "target": "prompt-1"},
            ], "viewport": cyclic["viewport"],
        })
        with self.assertRaises(CodexMailboxError) as caught:
            self.mailbox.create_request(
                cyclic["id"], ["prompt-1", "llm-1", "image-1"],
                "workflow", cyclic["revision"])
        self.assertEqual(caught.exception.code, "workflow_cycle")

    def test_claim_fail_cancel_are_durable_closed_transitions(self):
        request = self._request()
        claimed = self.mailbox.claim_request(
            self.canvas["id"], request["run_id"])
        self.assertEqual(claimed["status"], "claimed")
        failed = self.mailbox.fail_request(
            self.canvas["id"], request["run_id"], "生成未完成")
        self.assertEqual((failed["status"], failed["error"]), (
            "failed", "生成未完成"))
        cancelled = self.mailbox.cancel_request(
            self.canvas["id"], request["run_id"])
        self.assertEqual(cancelled["status"], "cancelled")
        with self.assertRaises(CodexMailboxError) as caught:
            self.mailbox.claim_request(self.canvas["id"], request["run_id"])
        self.assertEqual(caught.exception.code, "request_not_claimable")

    def test_ready_text_and_png_import_once_and_append_result(self):
        request = self._request()
        self.mailbox.claim_request(self.canvas["id"], request["run_id"])
        self._write_delivery(request)

        first = self.mailbox.publish_delivery(
            self.canvas["id"], request["run_id"])
        second = self.mailbox.publish_delivery(
            self.canvas["id"], request["run_id"])

        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertTrue(first["attached"])
        canvas = self.canvases.get_canvas(self.canvas["id"])
        results = [
            node for node in canvas["nodes"]
            if node["type"] == "result" and
            node["data"].get("run_id") == request["run_id"]
        ]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["data"]["text"], "纸船漂浮在雨夜街道。")
        self.assertEqual(len(results[0]["data"]["asset_ids"]), 1)
        imported = self.assets.get(results[0]["data"]["asset_ids"][0])
        self.assertEqual(imported["display_name"], "result.png")

    def test_deleted_source_imports_assets_as_unattached_result(self):
        request = self._request()
        self.mailbox.claim_request(self.canvas["id"], request["run_id"])
        latest = self.canvases.get_canvas(self.canvas["id"])
        self.canvases.save_canvas(latest["id"], latest["revision"], {
            "title": latest["title"], "nodes": [], "edges": [],
            "viewport": latest["viewport"],
        })
        self._write_delivery(request)

        result = self.mailbox.publish_delivery(
            self.canvas["id"], request["run_id"])

        self.assertFalse(result["attached"])
        self.assertEqual(
            self.mailbox.list_unattached(self.canvas["id"])[0]["run_id"],
            request["run_id"],
        )
        self.assertEqual(len(self.assets.list(project_id="default")), 1)

    def test_smart_composer_only_request_appends_unconnected_result(self):
        smart = self.canvases.create_canvas(
            "default", "智能出图", kind="smart")
        smart = self.canvases.save_canvas(smart["id"], 0, {
            "title": smart["title"],
            "composer": {
                "mode": "codex_image",
                "prompt": "雨夜里的一艘纸船",
                "parameters": {},
                "selected_asset_ids": [],
            },
            "nodes": [], "edges": [],
            "viewport": smart["viewport"],
        })
        mailbox = CodexMailbox(
            self.root, self.canvases, self.assets,
            clock=lambda: 1000, id_factory=lambda: "smart-run")
        request = mailbox.create_request(
            smart["id"], [], "codex_image", smart["revision"])
        delivery = self.root / "codex" / smart["id"] / "deliveries" / "smart-run"
        delivery.mkdir(parents=True)
        (delivery / "result.md").write_text("智能画布结果", encoding="utf-8")
        (delivery / "manifest.json").write_text(json.dumps({
            "schema_version": 1, "canvas_id": smart["id"],
            "node_id": None, "run_id": request["run_id"],
            "output_kind": "text", "text_file": "result.md", "files": [],
            "summary": "完成", "created_at": 1000,
        }, ensure_ascii=False), encoding="utf-8")
        (delivery / "READY").write_bytes(b"")

        result = mailbox.publish_delivery(smart["id"], request["run_id"])

        self.assertTrue(result["attached"])
        saved = self.canvases.get_canvas(smart["id"])
        self.assertEqual(saved["nodes"][0]["data"]["text"], "智能画布结果")
        self.assertEqual(saved["edges"], [])

    def test_cancelled_late_delivery_is_quarantined(self):
        request = self._request()
        self.mailbox.cancel_request(self.canvas["id"], request["run_id"])
        self._write_delivery(request, with_image=False)

        with self.assertRaises(CodexMailboxError) as caught:
            self.mailbox.publish_delivery(self.canvas["id"], request["run_id"])

        self.assertEqual(caught.exception.code, "request_cancelled_delivery")
        saved = self.mailbox.get_request(self.canvas["id"], request["run_id"])
        self.assertEqual(saved["status"], "quarantined")

    def test_symlink_delivery_is_quarantined_without_import(self):
        request = self._request()
        self.mailbox.claim_request(self.canvas["id"], request["run_id"])
        delivery = self._write_delivery(request, with_image=False)
        outside = self.root / "outside.png"
        outside.write_bytes(PNG_BYTES)
        (delivery / "files" / "result.png").symlink_to(outside)
        manifest = json.loads((delivery / "manifest.json").read_text(
            encoding="utf-8"))
        manifest["files"] = [{
            "path": "files/result.png", "mime_type": "image/png",
        }]
        (delivery / "manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8")

        with self.assertRaises(CodexMailboxError) as caught:
            self.mailbox.publish_delivery(
                self.canvas["id"], request["run_id"])

        self.assertEqual(caught.exception.code, "delivery_unsafe_path")
        saved = self.mailbox.get_request(self.canvas["id"], request["run_id"])
        self.assertEqual(saved["status"], "quarantined")
        self.assertEqual(self.assets.list(), [])

    def test_recover_ready_deliveries_after_restart(self):
        request = self._request()
        self.mailbox.claim_request(self.canvas["id"], request["run_id"])
        self._write_delivery(request)
        reopened = CodexMailbox(
            self.root, self.canvases, self.assets, clock=lambda: 1001)

        recovered = reopened.recover_ready_deliveries()

        self.assertEqual(recovered[0]["run_id"], request["run_id"])
        self.assertEqual(
            reopened.get_request(
                self.canvas["id"], request["run_id"])["status"],
            "imported",
        )


if __name__ == "__main__":
    unittest.main()
