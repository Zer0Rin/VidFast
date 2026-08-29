#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local ComfyUI workflow contract tests."""

import base64
import tempfile
import unittest
from pathlib import Path

from vidfast_canvas_assets import CanvasAssetStore
from vidfast_canvas_service import ConfirmationStore
from vidfast_canvas_store import CanvasStore
from vidfast_comfyui import ComfyUIError, ComfyUIService
from vidfast_task_store import PersistentTaskStore


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4nGNgYAAAAAMA"
    "ASsJTYQAAAAASUVORK5CYII=")


class FakeComfyUI:
    def __init__(self):
        self.uploads = []
        self.prompt_payloads = []
        self.history_calls = []
        self.downloads = []

    def upload(self, filename, data, content_type):
        self.uploads.append((filename, data, content_type))
        return {"name": f"vidfast/{filename}"}

    def submit(self, prompt, client_id):
        self.prompt_payloads.append({"prompt": prompt, "client_id": client_id})
        return "prompt-1"

    def history(self, prompt_id):
        self.history_calls.append(prompt_id)
        return {
            "outputs": {
                "9": {"images": [{
                    "filename": "result.png", "subfolder": "", "type": "output",
                }]},
            },
        }

    def download(self, item):
        self.downloads.append(dict(item))
        return PNG, "image/png"


class ComfyUIServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.canvas_root = self.root / "canvas"
        self.store = CanvasStore(
            self.canvas_root,
            clock=lambda: 1000,
            id_factory=iter(("project1", "canvas1")).__next__,
        )
        self.project = self.store.create_project("Comfy 项目")
        self.canvas = self.store.create_canvas(
            self.project["id"], "Comfy 画布", "classic")
        asset_ids = iter(("asset1", "output1", "output2"))
        self.assets = CanvasAssetStore(
            self.canvas_root, self.store, clock=lambda: 1000,
            id_factory=asset_ids.__next__, mime_probe=lambda _path: "image/png")
        self.input_asset = self.assets.import_bytes(
            self.project["id"], "input.png", "image/png", PNG)
        self.store.save_canvas(self.canvas["id"], 0, {
            "title": "Comfy 画布",
            "composer": None,
            "nodes": [
                {"id": "asset-node", "type": "asset", "position": {"x": 0, "y": 0},
                 "data": {"asset_id": self.input_asset["id"]}},
                {"id": "comfy-node", "type": "comfyui", "position": {"x": 300, "y": 0},
                 "data": {"workflow_id": "upscale", "parameters": {"steps": 12}}},
            ],
            "edges": [{"id": "edge1", "source": "asset-node", "target": "comfy-node"}],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        })
        self.tasks = PersistentTaskStore(
            self.root / "tasks.json", clock=lambda: 1000)
        self.fake = FakeComfyUI()
        self.service = ComfyUIService(
            self.canvas_root, self.store, self.assets, self.tasks,
            client_factory=lambda _url: self.fake,
            confirmations=ConfirmationStore(
                b"c" * 32, clock=lambda: 1000, ttl=300),
            clock=lambda: 1000,
            id_factory=iter(("run1", "job1")).__next__,
            poll_interval=0,
        )
        self.workflow = {
            "schema_version": 1,
            "id": "upscale",
            "name": "高清放大",
            "prompt": {
                "3": {"class_type": "LoadImage", "inputs": {"image": "input.png"}},
                "4": {"class_type": "KSampler", "inputs": {"steps": 20, "image": ["3", 0]}},
                "9": {"class_type": "SaveImage", "inputs": {"images": ["4", 0]}},
            },
            "bindings": {
                "input_image": {"node_id": "3", "input": "image", "type": "asset", "kind": "image"},
                "steps": {"node_id": "4", "input": "steps", "type": "integer", "min": 1, "max": 50},
            },
        }

    def test_workflow_import_list_prepare_submit_and_output_import(self):
        registered = self.service.register_workflow(self.workflow)
        self.assertEqual(registered["id"], "upscale")
        self.assertEqual(self.service.list_workflows()[0]["name"], "高清放大")

        prepared = self.service.prepare_run("canvas1", "comfy-node", "session1")
        self.assertEqual(prepared["summary"]["model"], "ComfyUI · 高清放大")
        self.assertEqual(prepared["summary"]["parameters"], {"steps": 12})
        job = self.service.submit_run(
            prepared["token"], prepared["snapshot"], "session1")
        self.assertEqual(job, {"job_id": "job1", "run_id": "run1", "status": "queued"})

        completed = self.service.execute("job1")
        self.assertEqual(completed["status"], "succeeded")
        self.assertEqual(completed["task_id"], "prompt-1")
        self.assertEqual(len(self.fake.prompt_payloads), 1)
        prompt = self.fake.prompt_payloads[0]["prompt"]
        self.assertEqual(prompt["3"]["inputs"]["image"], "vidfast/input.png")
        self.assertEqual(prompt["4"]["inputs"]["steps"], 12)
        self.assertEqual(len(self.assets.list(project_id="project1")), 2)
        canvas = self.store.get_canvas("canvas1")
        results = [node for node in canvas["nodes"] if node["type"] == "result"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["data"]["source"], "comfyui")
        self.assertEqual(results[0]["data"]["asset_ids"], ["output1"])

    def test_confirmation_is_single_use_and_snapshot_is_immutable(self):
        self.service.register_workflow(self.workflow)
        prepared = self.service.prepare_run("canvas1", "comfy-node", "session1")
        changed = dict(prepared["snapshot"])
        changed["parameters"] = {"steps": 49}
        with self.assertRaises(ComfyUIError) as caught:
            self.service.submit_run(prepared["token"], changed, "session1")
        self.assertEqual(caught.exception.code, "confirmation_invalid")
        with self.assertRaises(ComfyUIError):
            self.service.submit_run(
                prepared["token"], prepared["snapshot"], "session1")

    def test_restart_with_prompt_id_resumes_without_duplicate_submission(self):
        self.service.register_workflow(self.workflow)
        prepared = self.service.prepare_run("canvas1", "comfy-node", "session1")
        self.service.submit_run(
            prepared["token"], prepared["snapshot"], "session1")
        self.service.submit_prompt("job1")
        self.assertEqual(len(self.fake.prompt_payloads), 1)

        restarted = ComfyUIService(
            self.canvas_root, self.store, self.assets,
            PersistentTaskStore(self.root / "tasks.json", clock=lambda: 1001),
            client_factory=lambda _url: self.fake,
            clock=lambda: 1001, poll_interval=0,
        )
        restarted.execute("job1")
        self.assertEqual(len(self.fake.prompt_payloads), 1)
        self.assertEqual(restarted.task_store.get("job1")["status"], "succeeded")

    def test_invalid_workflow_binding_and_missing_output_are_visible(self):
        invalid = dict(self.workflow)
        invalid["bindings"] = {
            "steps": {"node_id": "missing", "input": "steps", "type": "integer"},
        }
        with self.assertRaises(ComfyUIError) as caught:
            self.service.register_workflow(invalid)
        self.assertEqual(caught.exception.code, "invalid_workflow")

        self.service.register_workflow(self.workflow)
        self.fake.history = lambda _prompt_id: {"outputs": {}}
        prepared = self.service.prepare_run("canvas1", "comfy-node", "session1")
        self.service.submit_run(prepared["token"], prepared["snapshot"], "session1")
        completed = self.service.execute("job1")
        self.assertEqual(completed["status"], "failed")
        self.assertIn("没有可导入", completed["error"])

    def test_plain_comfy_api_prompt_import_infers_parameters_and_media(self):
        summary = self.service.import_prompt("plain", "原生导出", {
            "1": {"class_type": "LoadImage", "inputs": {"image": "source.png"}},
            "2": {"class_type": "KSampler", "inputs": {
                "steps": 25, "cfg": 7.5, "enabled": True,
                "positive": "cinematic", "latent": ["1", 0],
            }},
        })
        self.assertEqual(summary["asset_count"], 1)
        self.assertEqual(
            {item["name"]: item["type"] for item in summary["parameters"]},
            {"2_steps": "integer", "2_cfg": "number",
             "2_enabled": "boolean", "2_positive": "text"},
        )


if __name__ == "__main__":
    unittest.main()
