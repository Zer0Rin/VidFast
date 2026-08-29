#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import tempfile
import unittest
from pathlib import Path

from vidfast_canvas_assets import CanvasAssetStore
from vidfast_canvas_service import CanvasRunService, ConfirmationStore
from vidfast_canvas_store import CanvasStore
from vidfast_canvas_video import CanvasVideoExecutor
from vidfast_task_store import PersistentTaskStore


class FakeVideoClient:
    def __init__(self):
        self.generate_calls = 0
        self.query_calls = 0

    def generate(self, **arguments):
        self.generate_calls += 1
        arguments["on_task"]("platform-1")
        return {
            "success": True, "task_id": "platform-1", "status": "Success",
            "video_url": "https://example.test/video.mp4?token=secret", "usage": {},
        }

    def download_video(self, _url, save_path):
        Path(save_path).write_bytes(b"fake mp4 bytes")
        return str(save_path)

    def query_task(self, _model, _task_id):
        self.query_calls += 1
        return {"status": "Success"}

    def _is_terminal(self, _model, _query):
        return True

    def _finalize(self, _model, task_id, _query):
        return {
            "success": True, "task_id": task_id, "status": "Success",
            "video_url": "https://example.test/video.mp4", "usage": {},
        }


class CanvasVideoExecutorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name)
        canvas_root = self.output / "canvas"
        ids = iter(("project1", "canvas1"))
        self.store = CanvasStore(canvas_root, id_factory=ids.__next__)
        self.store.create_project("视频项目")
        canvas = self.store.create_canvas("project1", "视频画布")
        self.store.save_canvas(canvas["id"], 0, {
            "title": "视频画布", "composer": None,
            "nodes": [
                {"id": "prompt1", "type": "prompt", "position": {"x": 0, "y": 0},
                 "data": {"text": "一艘纸船"}},
                {"id": "video1", "type": "video_generation", "position": {"x": 300, "y": 0},
                 "data": {"model_id": "seedance-2.0", "parameters": {
                     "duration": 5, "resolution": "720p", "aspect_ratio": "16:9",
                     "generate_audio": False, "watermark": False,
                 }}},
            ],
            "edges": [{"id": "edge1", "source": "prompt1", "target": "video1",
                       "sourceHandle": "output", "targetHandle": "prompt"}],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        })
        asset_ids = iter(("videoasset1", "videoasset2"))
        self.assets = CanvasAssetStore(
            canvas_root, self.store, id_factory=asset_ids.__next__,
            mime_probe=lambda _path: "video/mp4")
        self.tasks = PersistentTaskStore(self.output / "tasks.json")
        self.runs = CanvasRunService(
            self.store, self.assets,
            confirmations=ConfirmationStore(b"v" * 32),
            id_factory=iter(("run1",)).__next__,
        )
        self.fake = FakeVideoClient()
        self.executor = CanvasVideoExecutor(
            self.output, self.runs, self.store, self.assets, self.tasks,
            client_factory=lambda: self.fake,
            id_factory=iter(("job1",)).__next__, poll_interval=0,
        )

    def test_prepare_submit_execute_downloads_into_assets_and_result_node(self):
        prepared = self.executor.prepare_run("canvas1", "video1", "mcp")
        queued = self.executor.submit_run(
            prepared["token"], prepared["snapshot"], "mcp")
        self.assertEqual(queued, {"job_id": "job1", "run_id": "run1", "status": "queued"})
        completed = self.executor.execute("job1")
        self.assertEqual(completed["status"], "succeeded")
        self.assertEqual(completed["task_id"], "platform-1")
        self.assertEqual(completed["provider"], "video")
        canvas = self.store.get_canvas("canvas1")
        result = next(node for node in canvas["nodes"] if node["type"] == "result")
        self.assertEqual(result["data"]["source"], "video")
        self.assertEqual(result["data"]["asset_ids"], ["videoasset1"])

    def test_saved_platform_id_recovers_by_query_without_generate(self):
        prepared = self.executor.prepare_run("canvas1", "video1", "mcp")
        self.executor.submit_run(prepared["token"], prepared["snapshot"], "mcp")
        state = self.executor._load_state("job1")
        self.executor._save_state(state, status="running", task_id="platform-1")
        self.tasks.update("job1", status="running", task_id="platform-1")
        self.executor.execute("job1")
        self.assertEqual(self.fake.generate_calls, 0)
        self.assertEqual(self.fake.query_calls, 1)


if __name__ == "__main__":
    unittest.main()
