#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""画布图校验、运行快照、付费确认和结果协调测试。"""

import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path

from vidfast_canvas_assets import CanvasAssetStore
from vidfast_canvas_service import (
    CanvasRunService,
    CanvasServiceError,
    ConfirmationStore,
    canonical_snapshot,
)
from vidfast_canvas_store import CanvasStore
from vidfast_registry import DEFAULT_REGISTRY


CONTENT = {
    "image": b"image-content",
    "video": b"video-content",
    "audio": b"audio-content",
}
MIMES = {
    ".png": "image/png",
    ".mp4": "video/mp4",
    ".wav": "audio/wav",
}


class CanvasRunServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = [1000]
        canvas_ids = iter(f"c{i}" for i in range(1, 31))
        self.canvases = CanvasStore(
            self.root / "canvases",
            clock=lambda: self.now[0],
            id_factory=lambda: next(canvas_ids),
        )
        asset_ids = iter(["image1"] + [f"asset{i}" for i in range(2, 31)])
        self.assets = CanvasAssetStore(
            self.root / "assets",
            self.canvases,
            clock=lambda: self.now[0],
            id_factory=lambda: next(asset_ids),
            mime_probe=lambda path: MIMES[path.suffix.lower()],
        )
        run_ids = iter(f"run{i}" for i in range(1, 30))
        confirmations = ConfirmationStore(
            b"test-session-secret",
            clock=lambda: self.now[0],
            ttl=300,
        )
        self.service = CanvasRunService(
            self.canvases,
            self.assets,
            registry=DEFAULT_REGISTRY,
            confirmations=confirmations,
            clock=lambda: self.now[0],
            id_factory=lambda: next(run_ids),
        )

    def _asset(self, kind, filename):
        mime = MIMES[Path(filename).suffix]
        return self.assets.import_bytes(
            "default", filename, mime, CONTENT[kind])

    @staticmethod
    def _node(node_id, node_type, data, x=0, y=0):
        return {
            "id": node_id, "type": node_type,
            "position": {"x": x, "y": y}, "data": data,
        }

    @staticmethod
    def _edge(edge_id, source, target_handle, target="gen1"):
        return {
            "id": edge_id, "source": source, "target": target,
            "sourceHandle": "output", "targetHandle": target_handle,
        }

    def _save_graph(self, nodes, edges, title="Run"):
        canvas = self.canvases.create_canvas("default", title)
        return self.canvases.save_canvas(canvas["id"], 0, {
            "title": title, "nodes": nodes, "edges": edges,
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        })

    def _basic_graph(self, model="seedance-2.0", asset=None,
                     handle="reference_image"):
        asset = asset or self._asset("image", "face.png")
        nodes = [
            self._node("prompt1", "prompt", {"text": "让 @图片 1 缓慢转身"}),
            self._node("asset1", "asset", {"asset_id": asset["id"]}, x=20),
            self._node("gen1", "video_generation", {
                "model_id": model,
                "parameters": {"duration": 5, "resolution": "720p",
                               "aspect_ratio": "16:9",
                               "generate_audio": False, "watermark": False},
            }, x=100),
        ]
        edges = [
            self._edge("edge-prompt", "prompt1", "prompt"),
            self._edge("edge-asset", "asset1", handle),
        ]
        return nodes, edges

    def _prepared(self):
        nodes, edges = self._basic_graph()
        canvas = self._save_graph(nodes, edges)
        return self.service.prepare_run(canvas["id"], "gen1", "session-a")

    def test_prepare_run_normalizes_graph_without_paths_or_secrets(self):
        prepared = self._prepared()

        self.assertEqual(prepared["snapshot"]["canvas_id"], "c1")
        self.assertEqual(prepared["snapshot"]["node_id"], "gen1")
        self.assertEqual(prepared["request"]["model"], "seedance-2.0")
        self.assertEqual(prepared["request"]["assets"][0]["role"], "reference")
        self.assertEqual(prepared["asset_ids"], {"canvas_asset_1": "image1"})
        self.assertEqual(prepared["summary"]["media_reports"][0]["name"],
                         "face.png")
        self.assertIn("平台 token", prepared["summary"]["warnings"][0])
        self.assertEqual(
            prepared["summary"]["estimated_extra_image_cost"], 0)
        self.assertEqual(len(prepared["token"]), 43)
        rendered = json.dumps(prepared, ensure_ascii=False).lower()
        self.assertNotIn("path", rendered)
        self.assertNotIn("api_key", rendered)
        self.assertNotIn(str(self.root).lower(), rendered)
        self.assertEqual(
            canonical_snapshot(prepared["snapshot"]),
            canonical_snapshot(copy.deepcopy(prepared["snapshot"])),
        )

    def test_invalid_typed_connections_and_duplicate_prompt_are_rejected(self):
        image = self._asset("image", "face.png")
        cases = []

        nodes, edges = self._basic_graph(asset=image)
        edges[1] = self._edge("edge-bad", "prompt1", "reference_image")
        cases.append((nodes, edges, "连线"))

        nodes, edges = self._basic_graph(asset=image)
        nodes.append(self._node("result1", "result", {"run_id": "old"}))
        edges[1] = self._edge("edge-result", "result1", "reference_video")
        cases.append((nodes, edges, "结果节点"))

        nodes, edges = self._basic_graph(asset=image)
        nodes.append(self._node("prompt2", "prompt", {"text": "第二段"}))
        edges.append(self._edge("edge-prompt2", "prompt2", "prompt"))
        cases.append((nodes, edges, "一个提示词"))

        for index, (nodes, edges, message) in enumerate(cases):
            with self.subTest(message=message):
                canvas = self._save_graph(nodes, edges, f"bad-{index}")
                with self.assertRaisesRegex(CanvasServiceError, message):
                    self.service.prepare_run(canvas["id"], "gen1", "session")

    def test_duplicate_first_frame_is_rejected(self):
        first = self._asset("image", "first.png")
        second = self._asset("image", "second.png")
        nodes, edges = self._basic_graph(asset=first, handle="first_frame")
        nodes.append(self._node("asset2", "asset", {"asset_id": second["id"]}))
        edges.append(self._edge("edge-second", "asset2", "first_frame"))
        canvas = self._save_graph(nodes, edges)

        with self.assertRaisesRegex(CanvasServiceError, "首帧"):
            self.service.prepare_run(canvas["id"], "gen1", "session")

    def test_h3_audio_requires_visual(self):
        audio = self._asset("audio", "voice.wav")
        nodes = [
            self._node("prompt1", "prompt", {"text": "人物说话"}),
            self._node("asset1", "asset", {"asset_id": audio["id"]}),
            self._node("gen1", "video_generation", {
                "model_id": "minimax-h3",
                "parameters": {"duration": 5, "resolution": "768P",
                               "aspect_ratio": "16:9",
                               "generate_audio": True,
                               "enhance_prompt": False},
            }),
        ]
        edges = [
            self._edge("edge-prompt", "prompt1", "prompt"),
            self._edge("edge-audio", "asset1", "reference_audio"),
        ]
        canvas = self._save_graph(nodes, edges)

        with self.assertRaisesRegex(CanvasServiceError, "音频必须搭配"):
            self.service.prepare_run(canvas["id"], "gen1", "session")

    def test_h3_extra_image_cost_is_calculated_in_server_summary(self):
        images = [self._asset("image", f"face-{index}.png")
                  for index in range(6)]
        nodes = [self._node("prompt1", "prompt", {"text": "六张参考图"})]
        nodes.extend(
            self._node(f"asset{index}", "asset", {"asset_id": asset["id"]})
            for index, asset in enumerate(images, 1))
        nodes.append(self._node("gen1", "video_generation", {
            "model_id": "minimax-h3",
            "parameters": {
                "duration": 5, "resolution": "768P", "aspect_ratio": "16:9",
                "generate_audio": True, "enhance_prompt": False,
            },
        }))
        edges = [self._edge("edge-prompt", "prompt1", "prompt")]
        edges.extend(
            self._edge(f"edge-{index}", f"asset{index}", "reference_image")
            for index in range(1, 7))
        canvas = self._save_graph(nodes, edges)

        prepared = self.service.prepare_run(canvas["id"], "gen1", "session")

        self.assertEqual(
            prepared["summary"]["estimated_extra_image_cost"], 0.2)
        self.assertIn("额外计费", prepared["summary"]["warnings"][-1])

    def test_missing_asset_and_missing_managed_content_are_rejected(self):
        nodes, edges = self._basic_graph()
        nodes[1]["data"]["asset_id"] = "missing"
        canvas = self._save_graph(nodes, edges)
        with self.assertRaisesRegex(CanvasServiceError, "素材不存在"):
            self.service.prepare_run(canvas["id"], "gen1", "session")

    def test_consume_returns_frozen_request_asset_mapping_and_provenance(self):
        prepared = self._prepared()

        consumed = self.service.consume_run(
            prepared["token"], prepared["snapshot"], "session-a")

        self.assertEqual(consumed["request"], prepared["request"])
        self.assertEqual(consumed["asset_ids"], prepared["asset_ids"])
        self.assertEqual(consumed["provenance"], {
            "source": "canvas", "canvas_id": "c1",
            "node_id": "gen1", "run_id": "run1",
        })

    def test_consume_rechecks_managed_asset_integrity_after_confirmation(self):
        prepared = self._prepared()
        path, _mime = self.assets.resolve_content("image1")
        path.write_bytes(b"tampered-after-preflight")

        with self.assertRaises(CanvasServiceError) as caught:
            self.service.consume_run(
                prepared["token"], prepared["snapshot"], "session-a")

        self.assertEqual(caught.exception.code, "asset_changed")

    def test_confirmation_rejects_expiry_replay_wrong_session_and_changes(self):
        prepared = self._prepared()
        self.now[0] = 1301
        with self.assertRaises(CanvasServiceError) as expired:
            self.service.consume_run(
                prepared["token"], prepared["snapshot"], "session-a")
        self.assertEqual(expired.exception.code, "confirmation_invalid")

        self.now[0] = 1000
        for mutation, session in (
            (lambda value: value, "session-b"),
            (lambda value: value.update(prompt="changed") or value, "session-a"),
            (lambda value: value["assets"][0].update(sha256="0" * 64) or value,
             "session-a"),
        ):
            prepared = self._prepared()
            changed = mutation(copy.deepcopy(prepared["snapshot"]))
            with self.assertRaises(CanvasServiceError) as caught:
                self.service.consume_run(prepared["token"], changed, session)
            self.assertEqual(caught.exception.code, "confirmation_invalid")

        prepared = self._prepared()
        self.service.consume_run(
            prepared["token"], prepared["snapshot"], "session-a")
        with self.assertRaises(CanvasServiceError) as replay:
            self.service.consume_run(
                prepared["token"], prepared["snapshot"], "session-a")
        self.assertEqual(replay.exception.code, "confirmation_invalid")

    def test_confirmation_is_single_use_under_concurrent_consumption(self):
        prepared = self._prepared()
        barrier = threading.Barrier(3)
        successes = []
        failures = []

        def consume():
            barrier.wait()
            try:
                successes.append(self.service.consume_run(
                    prepared["token"], prepared["snapshot"], "session-a"))
            except CanvasServiceError as error:
                failures.append(error.code)

        threads = [threading.Thread(target=consume) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join()

        self.assertEqual(len(successes), 1)
        self.assertEqual(failures, ["confirmation_invalid"])

    def test_pending_results_and_result_reconciliation_are_idempotent(self):
        nodes, edges = self._basic_graph()
        canvas = self._save_graph(nodes, edges)
        jobs = [
            {"id": "job1", "status": "succeeded", "source": "canvas",
             "canvas_id": canvas["id"], "node_id": "gen1", "run_id": "run-safe",
             "task_id": "provider-task", "updated_at": 1100,
             "media_url": "/media/job1"},
            {"id": "other", "status": "succeeded", "source": "quick",
             "canvas_id": canvas["id"], "node_id": "gen1", "run_id": "ignored"},
            {"id": "native", "status": "succeeded", "source": "canvas",
             "provider": "comfyui", "canvas_id": canvas["id"],
             "node_id": "gen1", "run_id": "already-native", "updated_at": 1101},
        ]
        pending = self.service.pending_results(canvas["id"], jobs)
        self.assertEqual([item["run_id"] for item in pending], ["run-safe"])

        added = self.service.mark_result_added(
            canvas["id"], canvas["revision"], "run-safe", jobs)

        self.assertTrue(added["created"])
        self.assertEqual(added["result"]["id"], "result-run-safe")
        self.assertEqual(added["canvas"]["edges"][-1]["sourceHandle"],
                         "video_result")
        self.assertEqual(added["result"]["data"], {
            "run_id": "run-safe", "task_id": "job1",
            "media_url": "/media/job1", "completed_at": 1100,
        })
        self.assertEqual(added["canvas"]["revision"], canvas["revision"] + 1)
        repeated = self.service.mark_result_added(
            canvas["id"], canvas["revision"], "run-safe", jobs)
        self.assertFalse(repeated["created"])
        self.assertEqual(
            repeated["canvas"]["revision"], added["canvas"]["revision"])
        self.assertEqual(self.service.pending_results(canvas["id"], jobs), [])


class ConfirmationStoreTests(unittest.TestCase):
    def test_canonical_snapshot_rejects_nan(self):
        with self.assertRaises(ValueError):
            canonical_snapshot({"value": float("nan")})


if __name__ == "__main__":
    unittest.main()
