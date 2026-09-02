#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VidFast 原生画布项目与文档仓库的离线测试。"""

import json
import tempfile
import unittest
from pathlib import Path

from vidfast_canvas_store import CanvasStore, CanvasStoreError


EMPTY_DOCUMENT = {
    "title": "镜头方案",
    "nodes": [],
    "edges": [],
    "viewport": {"x": 10, "y": 20, "zoom": 1.25},
}


class CanvasStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = 1000
        ids = iter(("p2", "c1", "c2", "copy1", "n-copy", "e-copy"))
        self.store = CanvasStore(
            self.root,
            clock=lambda: self.now,
            id_factory=lambda: next(ids),
        )

    def test_default_project_and_canvas_revision_round_trip(self):
        projects = self.store.list_projects()
        self.assertEqual(projects, [{
            "id": "default", "name": "默认项目", "created_at": 1000,
            "updated_at": 1000, "deleted_at": None,
        }])
        canvas = self.store.create_canvas("default", "镜头方案")
        self.assertEqual(canvas["revision"], 0)

        saved = self.store.save_canvas(canvas["id"], 0, EMPTY_DOCUMENT)

        self.assertEqual(saved["revision"], 1)
        self.assertEqual(self.store.get_canvas(canvas["id"]), saved)
        path = self.root / "canvases" / f"{canvas['id']}.json"
        self.assertFalse(Path(str(path) + ".tmp").exists())
        self.assertEqual(
            path.stat().st_mode & 0o777,
            0o600,
        )

    def test_long_lived_store_observes_project_created_by_another_process(self):
        other = CanvasStore(
            self.root, clock=lambda: 1001, id_factory=lambda: "external-project")
        other.create_project("MCP 创建")

        self.assertIn(
            "external-project", {item["id"] for item in self.store.list_projects()})

    def test_schema_one_data_migrates_to_classic_without_losing_graph(self):
        legacy_root = self.root / "legacy"
        (legacy_root / "canvases").mkdir(parents=True)
        projects = {
            "schema_version": 1,
            "projects": [{
                "id": "default", "name": "默认项目",
                "created_at": 900, "updated_at": 900, "deleted_at": None,
            }],
        }
        legacy_canvas = {
            "schema_version": 1,
            "id": "legacy-canvas",
            "project_id": "default",
            "title": "旧画布",
            "revision": 3,
            "nodes": [{
                "id": "prompt-1", "type": "prompt",
                "position": {"x": 12, "y": 34},
                "data": {"text": "保留这段提示词"},
            }],
            "edges": [],
            "viewport": {"x": 1, "y": 2, "zoom": 1.5},
            "created_at": 900,
            "updated_at": 950,
            "deleted_at": None,
        }
        (legacy_root / "projects.json").write_text(
            json.dumps(projects, ensure_ascii=False), encoding="utf-8")
        canvas_path = legacy_root / "canvases" / "legacy-canvas.json"
        canvas_path.write_text(
            json.dumps(legacy_canvas, ensure_ascii=False), encoding="utf-8")

        reopened = CanvasStore(
            legacy_root, clock=lambda: 1001, id_factory=lambda: "unused")
        canvas = reopened.get_canvas("legacy-canvas")

        self.assertEqual(canvas["schema_version"], 2)
        self.assertEqual(canvas["kind"], "classic")
        self.assertEqual(canvas["codex_binding"], {
            "status": "unbound",
            "prompt_version": 1,
            "last_handoff_at": None,
        })
        self.assertIsNone(canvas["composer"])
        self.assertEqual(canvas["nodes"], legacy_canvas["nodes"])
        self.assertEqual(
            json.loads((legacy_root / "projects.json").read_text(
                encoding="utf-8"))["schema_version"],
            2,
        )
        self.assertEqual(
            json.loads(canvas_path.read_text(
                encoding="utf-8"))["schema_version"],
            2,
        )

    def test_create_canvas_requires_classic_or_smart_kind(self):
        classic = self.store.create_canvas("default", "普通", "classic")
        smart = self.store.create_canvas("default", "智能", "smart")

        self.assertEqual(classic["kind"], "classic")
        self.assertEqual(smart["kind"], "smart")
        self.assertEqual(smart["codex_binding"]["status"], "unbound")
        self.assertIsNone(smart["composer"])
        with self.assertRaises(CanvasStoreError) as caught:
            self.store.create_canvas("default", "错误", "other")
        self.assertEqual(caught.exception.code, "invalid_canvas_kind")

    def test_smart_composer_round_trips_and_classic_rejects_it(self):
        smart = self.store.create_canvas("default", "智能", "smart")
        composer = {
            "mode": "codex_image",
            "prompt": "雨夜街道",
            "parameters": {"size": "1536x1024", "count": 2},
            "selected_asset_ids": ["asset-1"],
        }

        saved = self.store.save_canvas(
            smart["id"], 0, dict(EMPTY_DOCUMENT, composer=composer))

        self.assertEqual(saved["composer"], composer)
        classic = self.store.create_canvas("default", "普通", "classic")
        with self.assertRaises(CanvasStoreError) as caught:
            self.store.save_canvas(
                classic["id"], 0, dict(EMPTY_DOCUMENT, composer=composer))
        self.assertEqual(caught.exception.code, "invalid_canvas")

    def test_native_llm_composer_and_result_source_round_trip(self):
        smart = self.store.create_canvas("default", "原生 LLM", "smart")
        document = dict(EMPTY_DOCUMENT, composer={
            "mode": "vidfast_llm",
            "prompt": "整理镜头",
            "parameters": {"model": "demo-chat", "temperature": 0.4},
            "selected_asset_ids": [],
        }, nodes=[{
            "id": "result-1", "type": "result", "position": {"x": 0, "y": 0},
            "data": {
                "run_id": "run-1", "completed_at": 1000,
                "source": "native_llm", "output_kind": "text", "text": "结果",
            },
        }])

        saved = self.store.save_canvas(smart["id"], 0, document)

        self.assertEqual(saved["composer"]["mode"], "vidfast_llm")
        self.assertEqual(saved["nodes"][0]["data"]["source"], "native_llm")

    def test_asset_kind_round_trips_for_typed_canvas_connections(self):
        canvas = self.store.create_canvas("default", "素材类型")
        saved = self.store.save_canvas(canvas["id"], 0, {
            "title": "素材类型",
            "nodes": [{
                "id": "asset-1",
                "type": "asset",
                "position": {"x": 0, "y": 0},
                "data": {
                    "asset_id": "managed-1",
                    "display_name": "参考图.png",
                    "kind": "image",
                },
            }],
            "edges": [],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        })

        self.assertEqual(saved["nodes"][0]["data"]["kind"], "image")

        invalid = dict(EMPTY_DOCUMENT, nodes=[{
            "id": "asset-2", "type": "asset", "position": {"x": 0, "y": 0},
            "data": {"asset_id": "managed-2", "kind": "document"},
        }])
        with self.assertRaisesRegex(CanvasStoreError, "素材类型"):
            self.store.save_canvas(canvas["id"], 1, invalid)

    def test_stale_revision_returns_latest_without_overwrite(self):
        canvas = self.store.create_canvas("default", "A")
        remote = dict(EMPTY_DOCUMENT, title="remote")
        self.store.save_canvas(canvas["id"], 0, remote)

        with self.assertRaises(CanvasStoreError) as caught:
            self.store.save_canvas(
                canvas["id"], 0, dict(EMPTY_DOCUMENT, title="stale"))

        self.assertEqual(caught.exception.code, "canvas_conflict")
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.latest["title"], "remote")
        self.assertEqual(self.store.get_canvas(canvas["id"])["title"], "remote")

    def test_project_lifecycle_requires_trash_and_empty_project(self):
        project = self.store.create_project("P")
        renamed = self.store.rename_project(project["id"], "新项目")
        self.assertEqual(renamed["name"], "新项目")
        canvas = self.store.create_canvas(project["id"], "C")

        with self.assertRaisesRegex(CanvasStoreError, "仍包含画布"):
            self.store.purge_project(project["id"])

        self.store.trash_canvas(canvas["id"])
        self.store.purge_canvas(canvas["id"])
        with self.assertRaisesRegex(CanvasStoreError, "先移入回收站"):
            self.store.purge_project(project["id"])
        trashed = self.store.trash_project(project["id"])
        self.assertEqual(trashed["deleted_at"], 1000)
        self.assertNotIn(project["id"], {
            item["id"] for item in self.store.list_projects()})
        self.assertEqual(
            self.store.restore_project(project["id"])["deleted_at"], None)
        self.store.trash_project(project["id"])
        self.store.purge_project(project["id"])
        with self.assertRaises(CanvasStoreError) as caught:
            self.store.rename_project(project["id"], "不存在")
        self.assertEqual(caught.exception.code, "project_not_found")

    def test_canvas_trash_restore_and_filters(self):
        canvas = self.store.create_canvas("default", "C")
        trashed = self.store.trash_canvas(canvas["id"])
        self.assertEqual(trashed["deleted_at"], 1000)
        self.assertEqual(self.store.list_canvases(), [])
        self.assertEqual(
            self.store.list_canvases(deleted=True)[0]["id"], canvas["id"])
        with self.assertRaises(CanvasStoreError) as caught:
            self.store.get_canvas(canvas["id"])
        self.assertEqual(caught.exception.code, "canvas_not_found")
        self.assertEqual(
            self.store.get_canvas(canvas["id"], deleted=True)["id"],
            canvas["id"],
        )
        restored = self.store.restore_canvas(canvas["id"])
        self.assertIsNone(restored["deleted_at"])
        self.assertEqual(self.store.get_canvas(canvas["id"])["id"], canvas["id"])

    def test_canvas_rename_and_move_require_current_revision(self):
        project = self.store.create_project("目标项目")
        canvas = self.store.create_canvas("default", "原名", "smart")

        renamed = self.store.rename_canvas(canvas["id"], 0, "新名称")
        moved = self.store.move_canvas(
            canvas["id"], renamed["revision"], project["id"])

        self.assertEqual(moved["title"], "新名称")
        self.assertEqual(moved["project_id"], project["id"])
        self.assertEqual(moved["revision"], 2)
        self.assertEqual(moved["kind"], "smart")
        with self.assertRaises(CanvasStoreError) as caught:
            self.store.move_canvas(canvas["id"], 0, "default")
        self.assertEqual(caught.exception.code, "canvas_conflict")

    def test_deleted_projects_have_an_explicit_listing(self):
        project = self.store.create_project("待恢复")
        self.store.trash_project(project["id"])

        self.assertNotIn(project["id"], {
            item["id"] for item in self.store.list_projects()})
        self.assertEqual(
            self.store.list_projects(deleted=True)[0]["id"], project["id"])

    def test_duplicate_clears_paid_run_state_and_keeps_unique_graph_ids(self):
        canvas = self.store.create_canvas("default", "Original")
        saved = self.store.save_canvas(canvas["id"], 0, {
            "title": "Original",
            "nodes": [
                {"id": "asset-1", "type": "asset", "position": {"x": 0, "y": 0},
                 "data": {"asset_id": "a1"}},
                {"id": "gen-1", "type": "video_generation",
                 "position": {"x": 100, "y": 0},
                 "data": {"model_id": "seedance-2.0", "run_id": "r1",
                          "task_id": "t1", "status": "succeeded"}},
                {"id": "result-1", "type": "result",
                 "position": {"x": 200, "y": 0},
                 "data": {"run_id": "r1", "task_id": "t1",
                          "media_url": "/media/j1"}},
            ],
            "edges": [{"id": "edge-1", "source": "asset-1", "target": "gen-1"}],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        })

        copied = self.store.duplicate_canvas(saved["id"], "Copy")

        self.assertEqual(copied["title"], "Copy")
        self.assertEqual(copied["revision"], 0)
        self.assertNotEqual(copied["id"], saved["id"])
        self.assertEqual(
            [node["type"] for node in copied["nodes"]],
            ["asset", "video_generation"],
        )
        generation = copied["nodes"][1]
        for key in ("run_id", "task_id", "status"):
            self.assertNotIn(key, generation["data"])
        self.assertEqual(len({node["id"] for node in copied["nodes"]}), 2)
        self.assertEqual(len({edge["id"] for edge in copied["edges"]}), 1)

    def test_document_schema_rejects_unknown_types_duplicate_ids_and_nan(self):
        canvas = self.store.create_canvas("default", "C")
        invalid_documents = (
            dict(EMPTY_DOCUMENT, nodes=[{
                "id": "n1", "type": "unknown",
                "position": {"x": 0, "y": 0}, "data": {},
            }]),
            dict(EMPTY_DOCUMENT, nodes=[
                {"id": "n1", "type": "prompt", "position": {"x": 0, "y": 0}, "data": {}},
                {"id": "n1", "type": "prompt", "position": {"x": 1, "y": 1}, "data": {}},
            ]),
            dict(EMPTY_DOCUMENT, viewport={"x": float("nan"), "y": 0, "zoom": 1}),
        )
        for document in invalid_documents:
            with self.subTest(document=document):
                with self.assertRaises(CanvasStoreError) as caught:
                    self.store.save_canvas(canvas["id"], 0, document)
                self.assertEqual(caught.exception.code, "invalid_canvas")

    def test_names_ids_and_default_project_are_protected(self):
        with self.assertRaises(CanvasStoreError):
            self.store.create_project(" ")
        with self.assertRaises(CanvasStoreError):
            self.store.create_project("x" * 61)
        with self.assertRaises(CanvasStoreError):
            self.store.get_canvas("../../secret")
        with self.assertRaises(CanvasStoreError):
            self.store.trash_project("default")

    def test_node_data_is_closed_and_cannot_persist_credentials_or_paths(self):
        canvas = self.store.create_canvas("default", "C")
        unsafe_nodes = (
            {"id": "p1", "type": "prompt", "position": {"x": 0, "y": 0},
             "data": {"text": "hello", "api_key": "secret"}},
            {"id": "g1", "type": "video_generation",
             "position": {"x": 0, "y": 0},
             "data": {"model_id": "seedance-2.0",
                      "parameters": {"authorization": "Bearer secret"}}},
            {"id": "a1", "type": "asset", "position": {"x": 0, "y": 0},
             "data": {"asset_id": "managed", "path": "/Users/alice/private.png"}},
        )
        for node in unsafe_nodes:
            with self.subTest(node_type=node["type"]):
                with self.assertRaises(CanvasStoreError) as caught:
                    self.store.save_canvas(canvas["id"], 0, {
                        "title": "C", "nodes": [node], "edges": [],
                        "viewport": {"x": 0, "y": 0, "zoom": 1},
                    })
                self.assertEqual(caught.exception.code, "invalid_canvas")

    def test_schema_two_accepts_complete_node_set_and_rejects_unknown_fields(self):
        canvas = self.store.create_canvas("default", "完整节点")
        nodes = [
            {"id": "llm1", "type": "llm", "position": {"x": 0, "y": 0},
             "data": {"prompt": "整理镜头", "system_prompt": "简洁",
                      "model": "codex", "parameters": {"temperature": 0.4}}},
            {"id": "image1", "type": "image_generation",
             "position": {"x": 200, "y": 0},
             "data": {"prompt": "纸船", "model": "codex-image",
                      "parameters": {"quality": "high"}}},
            {"id": "comfy1", "type": "comfyui", "position": {"x": 400, "y": 0},
             "data": {"workflow_id": "upscale", "parameters": {"scale": 2}}},
            {"id": "group1", "type": "group", "position": {"x": 0, "y": 200},
             "data": {"label": "第一幕", "color": "blue"}},
            {"id": "loop1", "type": "loop", "position": {"x": 200, "y": 200},
             "data": {"iterations": 3, "label": "三版"}},
        ]
        document = {
            "title": canvas["title"], "nodes": nodes, "edges": [],
            "viewport": canvas["viewport"],
        }

        saved = self.store.save_canvas(canvas["id"], 0, document)

        self.assertEqual([node["type"] for node in saved["nodes"]], [
            "llm", "image_generation", "comfyui", "group", "loop"])
        bad = dict(document, nodes=[{
            **nodes[0], "data": {**nodes[0]["data"], "api_key": "secret"},
        }])
        with self.assertRaises(CanvasStoreError):
            self.store.save_canvas(canvas["id"], saved["revision"], bad)

    def test_loop_iterations_are_bounded(self):
        for iterations in (0, 21):
            with self.subTest(iterations=iterations):
                canvas = self.store.create_canvas("default", f"循环 {iterations}")
                with self.assertRaises(CanvasStoreError):
                    self.store.save_canvas(canvas["id"], 0, {
                        "title": canvas["title"], "edges": [],
                        "viewport": canvas["viewport"],
                        "nodes": [{
                            "id": "loop1", "type": "loop",
                            "position": {"x": 0, "y": 0},
                            "data": {"iterations": iterations},
                        }],
                    })

    def test_corrupt_canvas_is_backed_up_and_not_replaced(self):
        canvas = self.store.create_canvas("default", "C")
        path = self.root / "canvases" / f"{canvas['id']}.json"
        path.write_bytes(b"{ definitely invalid")

        with self.assertRaises(CanvasStoreError) as caught:
            self.store.get_canvas(canvas["id"])

        self.assertEqual(caught.exception.code, "canvas_corrupt")
        self.assertEqual(caught.exception.status, 500)
        self.assertFalse(path.exists())
        backups = list(path.parent.glob(f"{canvas['id']}.corrupt-1000.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b"{ definitely invalid")

    def test_unknown_schema_leaves_original_bytes_unchanged(self):
        canvas = self.store.create_canvas("default", "C")
        path = self.root / "canvases" / f"{canvas['id']}.json"
        raw = b'{"schema_version":99,"private":"keep-exactly"}'
        path.write_bytes(raw)

        with self.assertRaises(CanvasStoreError) as caught:
            self.store.get_canvas(canvas["id"])

        self.assertEqual(caught.exception.code, "unsupported_canvas_schema")
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(list(path.parent.glob("*.corrupt-*.json")), [])

    def test_projects_file_corruption_is_reported_without_empty_rewrite(self):
        projects_path = self.root / "projects.json"
        projects_path.write_bytes(b"broken")

        with self.assertRaises(CanvasStoreError) as caught:
            CanvasStore(self.root, clock=lambda: 1001, id_factory=lambda: "unused")

        self.assertEqual(caught.exception.code, "projects_corrupt")
        self.assertFalse(projects_path.exists())
        backup = self.root / "projects.corrupt-1001.json"
        self.assertEqual(backup.read_bytes(), b"broken")


if __name__ == "__main__":
    unittest.main()
