#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VidFast 结构化画布补丁的离线测试。"""

import tempfile
import unittest
from pathlib import Path

from vidfast_canvas_graph import CanvasGraphService
from vidfast_canvas_store import CanvasStore, CanvasStoreError


def prompt(node_id="prompt-1", text="A"):
    return {
        "id": node_id,
        "type": "prompt",
        "position": {"x": 10, "y": 20},
        "data": {"text": text},
    }


class CanvasGraphServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ids = iter(("project-1", "canvas-1"))
        self.store = CanvasStore(
            Path(self.tmp.name), clock=lambda: 100,
            id_factory=lambda: next(ids))
        self.canvas = self.store.create_canvas("default", "补丁画布")
        self.graph = CanvasGraphService(self.store)

    def test_patch_is_revision_checked_and_idempotent(self):
        operations = [{"op": "add_nodes", "nodes": [prompt()]}]

        first = self.graph.apply(
            self.canvas["id"], 0, operations, "request-1")
        replay = self.graph.apply(
            self.canvas["id"], 0, operations, "request-1")

        self.assertEqual(first, replay)
        self.assertEqual(first["revision"], 1)
        self.assertEqual(len(first["nodes"]), 1)
        with self.assertRaises(CanvasStoreError) as caught:
            self.graph.apply(
                self.canvas["id"], 0,
                [{"op": "move_nodes", "positions": {
                    "prompt-1": {"x": 2, "y": 3},
                }}],
                "request-2",
            )
        self.assertEqual(caught.exception.code, "canvas_conflict")

    def test_patch_operations_compose_into_one_revision(self):
        generation = {
            "id": "generation-1", "type": "video_generation",
            "position": {"x": 200, "y": 20},
            "data": {"model_id": "seedance-2.0", "parameters": {}},
        }
        saved = self.graph.apply(self.canvas["id"], 0, [
            {"op": "add_nodes", "nodes": [prompt(), generation]},
            {"op": "update_nodes", "updates": [{
                "id": "prompt-1", "data": {"text": "B"},
            }]},
            {"op": "move_nodes", "positions": {
                "generation-1": {"x": 320, "y": 80},
            }},
            {"op": "connect_nodes", "edges": [{
                "id": "edge-1", "source": "prompt-1",
                "target": "generation-1", "sourceHandle": "output",
                "targetHandle": "prompt",
            }]},
        ], "request-1")

        self.assertEqual(saved["revision"], 1)
        self.assertEqual(saved["nodes"][0]["data"]["text"], "B")
        self.assertEqual(saved["nodes"][1]["position"], {"x": 320, "y": 80})
        self.assertEqual(saved["edges"][0]["id"], "edge-1")

        deleted = self.graph.apply(saved["id"], 1, [{
            "op": "delete_nodes", "ids": ["prompt-1"],
        }], "request-2")
        self.assertEqual(
            [node["id"] for node in deleted["nodes"]], ["generation-1"])
        self.assertEqual(deleted["edges"], [])

    def test_invalid_batch_writes_nothing_and_reused_key_cannot_change_payload(self):
        operations = [
            {"op": "add_nodes", "nodes": [prompt()]},
            {"op": "unknown"},
        ]
        with self.assertRaises(CanvasStoreError) as caught:
            self.graph.apply(self.canvas["id"], 0, operations, "request-1")
        self.assertEqual(caught.exception.code, "invalid_patch")
        self.assertEqual(self.store.get_canvas(self.canvas["id"])["nodes"], [])

        self.graph.apply(
            self.canvas["id"], 0,
            [{"op": "add_nodes", "nodes": [prompt()]}], "request-2")
        with self.assertRaises(CanvasStoreError) as caught:
            self.graph.apply(
                self.canvas["id"], 0,
                [{"op": "add_nodes", "nodes": [prompt("prompt-2")]}],
                "request-2")
        self.assertEqual(caught.exception.code, "idempotency_mismatch")

    def test_project_and_codex_binding_metadata_are_patched_atomically(self):
        project = self.store.create_project("目标")
        saved = self.graph.apply(self.canvas["id"], 0, [
            {"op": "set_project", "project_id": project["id"]},
            {"op": "set_codex_binding", "binding": {
                "status": "prompt_ready", "prompt_version": 1,
                "last_handoff_at": None,
            }},
        ], "request-1")

        self.assertEqual(saved["project_id"], project["id"])
        self.assertEqual(saved["codex_binding"]["status"], "prompt_ready")
        self.assertEqual(saved["revision"], 1)


if __name__ == "__main__":
    unittest.main()
