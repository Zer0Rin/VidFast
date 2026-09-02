#!/usr/bin/env python3
"""VidFast 画布原生 LLM 配置与运行闭环测试。"""

import base64
import json
import tempfile
import unittest
from pathlib import Path

from vidfast_canvas_assets import CanvasAssetStore
from vidfast_canvas_store import CanvasStore
from vidfast_native_llm import NativeLLMError, NativeLLMService


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4nGNgYAAAAAMA"
    "ASsJTYQAAAAASUVORK5CYII="
)


class NativeLLMServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.canvas_store = CanvasStore(self.root / "canvas")
        self.asset_store = CanvasAssetStore(
            self.root / "canvas", self.canvas_store,
            mime_probe=lambda _path: "image/png",
        )
        self.secret = {"value": ""}
        self.requests = []
        ids = iter(("run-one", "result-one", "run-two", "result-two"))

        def transport(url, headers, payload, timeout):
            self.requests.append({
                "url": url, "headers": dict(headers),
                "payload": json.loads(json.dumps(payload)), "timeout": timeout,
            })
            return {
                "choices": [{"message": {"content": f"回复 {len(self.requests)}"}}],
                "usage": {"total_tokens": 12},
            }

        self.service = NativeLLMService(
            self.root / "llm", self.canvas_store, self.asset_store,
            key_loader=lambda: self.secret["value"],
            key_saver=lambda value: self.secret.update(value=value),
            transport=transport,
            clock=lambda: 1234,
            id_factory=lambda: next(ids),
        )

    def configure(self):
        return self.service.configure({
            "name": "我的 LLM",
            "base_url": "https://llm.example/v1",
            "models": ["demo-chat", "demo-vision"],
            "default_model": "demo-chat",
            "api_key": "super-secret",
        })

    def test_configuration_persists_no_secret_and_public_state_is_masked(self):
        public = self.configure()

        self.assertEqual(public, {
            "name": "我的 LLM",
            "base_url": "https://llm.example/v1",
            "models": ["demo-chat", "demo-vision"],
            "default_model": "demo-chat",
            "configured": True,
        })
        self.assertEqual(self.secret["value"], "super-secret")
        persisted = (self.root / "llm" / "provider.json").read_text("utf-8")
        self.assertNotIn("super-secret", persisted)
        self.assertNotIn("api_key", persisted)
        self.assertNotIn("super-secret", json.dumps(self.service.public_config()))

    def test_classic_llm_run_freezes_upstream_text_and_appends_each_result(self):
        self.configure()
        canvas = self.canvas_store.create_canvas("default", "LLM", "classic")
        canvas = self.canvas_store.save_canvas(canvas["id"], 0, {
            "title": "LLM",
            "composer": None,
            "nodes": [
                {"id": "prompt-1", "type": "prompt", "position": {"x": 0, "y": 0},
                 "data": {"text": "上游提示"}},
                {"id": "llm-1", "type": "llm", "position": {"x": 240, "y": 0},
                 "data": {"prompt": "节点补充", "system_prompt": "只回答正文",
                          "model": "", "parameters": {"temperature": 0.3}}},
            ],
            "edges": [{"id": "edge-1", "source": "prompt-1", "target": "llm-1",
                       "sourceHandle": "output", "targetHandle": "prompt"}],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        })

        first = self.service.run(canvas["id"], node_id="llm-1")
        second = self.service.run(canvas["id"], node_id="llm-1")

        request = self.requests[0]
        self.assertEqual(request["url"], "https://llm.example/v1/chat/completions")
        self.assertEqual(request["headers"]["Authorization"], "Bearer super-secret")
        self.assertEqual(request["payload"], {
            "model": "demo-chat",
            "messages": [
                {"role": "system", "content": "只回答正文"},
                {"role": "user", "content": "上游提示\n\n节点补充"},
            ],
            "temperature": 0.3,
        })
        self.assertNotEqual(first["run_id"], second["run_id"])
        saved = self.canvas_store.get_canvas(canvas["id"])
        results = [node for node in saved["nodes"] if node["type"] == "result"]
        self.assertEqual([node["data"]["text"] for node in results], ["回复 1", "回复 2"])
        self.assertEqual({node["data"]["source"] for node in results}, {"native_llm"})
        llm = next(node for node in saved["nodes"] if node["id"] == "llm-1")
        self.assertEqual(llm["data"]["run_id"], second["run_id"])
        self.assertEqual(llm["data"]["status"], "succeeded")
        result_edges = [edge for edge in saved["edges"]
                        if edge["source"] == "llm-1"]
        self.assertEqual(len(result_edges), 2)
        self.assertEqual({edge.get("sourceHandle") for edge in result_edges},
                         {"text"})

    def test_smart_composer_sends_selected_image_and_appends_text_result(self):
        self.configure()
        asset = self.asset_store.import_bytes(
            "default", "reference.png", "image/png", PNG_BYTES)
        canvas = self.canvas_store.create_canvas("default", "智能", "smart")
        canvas = self.canvas_store.save_canvas(canvas["id"], 0, {
            "title": "智能",
            "composer": {
                "mode": "vidfast_llm",
                "prompt": "分析这张图",
                "parameters": {
                    "model": "demo-vision", "system_prompt": "简洁描述",
                    "temperature": 0.2,
                },
                "selected_asset_ids": [asset["id"]],
            },
            "nodes": [], "edges": [],
            "viewport": {"x": 10, "y": 20, "zoom": 1},
        })

        result = self.service.run(canvas["id"])

        self.assertEqual(result["text"], "回复 1")
        message = self.requests[0]["payload"]["messages"][-1]
        self.assertEqual(message["role"], "user")
        self.assertEqual(message["content"][0], {"type": "text", "text": "分析这张图"})
        image_url = message["content"][1]["image_url"]["url"]
        self.assertTrue(image_url.startswith("data:image/png;base64,"))
        saved = self.canvas_store.get_canvas(canvas["id"])
        self.assertEqual(saved["nodes"][-1]["data"]["run_id"], result["run_id"])
        self.assertEqual(saved["nodes"][-1]["data"]["source"], "native_llm")

    def test_run_requires_saved_key_and_nonempty_prompt(self):
        canvas = self.canvas_store.create_canvas("default", "智能", "smart")
        canvas = self.canvas_store.save_canvas(canvas["id"], 0, {
            "title": "智能",
            "composer": {
                "mode": "vidfast_llm", "prompt": "",
                "parameters": {}, "selected_asset_ids": [],
            },
            "nodes": [], "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1},
        })
        with self.assertRaises(NativeLLMError) as caught:
            self.service.run(canvas["id"])
        self.assertEqual(caught.exception.code, "llm_not_configured")


if __name__ == "__main__":
    unittest.main()
