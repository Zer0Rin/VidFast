#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Protocol and real-store tests for the VidFast stdio MCP server."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vidfast_mcp_server import (
    SUPPORTED_PROTOCOL_VERSION,
    VidFastMCPServices,
    dispatch,
    serve_stdio,
)


class VidFastMCPServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "output"
        self.services = VidFastMCPServices(self.output)

    def rpc(self, method, params=None, request_id=1):
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        return dispatch(message, self.services)

    def call(self, name, arguments, request_id=2):
        return self.rpc("tools/call", {
            "name": name, "arguments": arguments,
        }, request_id=request_id)

    def structured(self, response):
        self.assertNotIn("error", response)
        self.assertFalse(response["result"].get("isError", False))
        return response["result"]["structuredContent"]

    def test_initialize_and_tools_list_are_valid_mcp_messages(self):
        response = self.rpc("initialize", {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        })
        self.assertEqual(
            response["result"]["protocolVersion"], SUPPORTED_PROTOCOL_VERSION)
        self.assertEqual(response["result"]["serverInfo"]["name"], "vidfast")
        self.assertIn("tools", response["result"]["capabilities"])

        listing = self.rpc("tools/list", {})
        names = {tool["name"] for tool in listing["result"]["tools"]}
        expected = {
            "list_projects", "get_project", "list_canvases", "open_canvas",
            "list_assets", "list_pending_requests", "get_request",
            "list_jobs", "get_job", "create_project", "create_canvas",
            "rename_canvas", "add_nodes", "update_nodes", "move_nodes",
            "connect_nodes", "delete_nodes", "create_codex_request",
            "claim_codex_request", "fail_codex_request", "publish_delivery",
            "cancel_codex_request", "prepare_video_run", "submit_video_run",
            "prepare_comfyui_run", "submit_comfyui_run", "refresh_job",
        }
        self.assertEqual(names, expected)
        self.assertTrue(all(tool["inputSchema"]["type"] == "object"
                            for tool in listing["result"]["tools"]))

    def test_tools_call_modifies_real_store_with_revision_and_idempotency(self):
        project = self.structured(self.call(
            "create_project", {"name": "MCP 项目"}))
        canvas = self.structured(self.call("create_canvas", {
            "project_id": project["id"], "title": "MCP 画布", "kind": "classic",
        }))
        node = {
            "id": "prompt-1", "type": "prompt",
            "position": {"x": 10, "y": 20},
            "data": {"text": "一艘纸船"},
        }
        first = self.structured(self.call("add_nodes", {
            "canvas_id": canvas["id"], "base_revision": 0,
            "idempotency_key": "mcp-add-1", "nodes": [node],
        }))
        replay = self.structured(self.call("add_nodes", {
            "canvas_id": canvas["id"], "base_revision": 0,
            "idempotency_key": "mcp-add-1", "nodes": [node],
        }))
        self.assertEqual((first["revision"], replay["revision"]), (1, 1))
        opened = self.structured(self.call(
            "open_canvas", {"canvas_id": canvas["id"]}))
        self.assertEqual(opened["nodes"][0]["data"]["text"], "一艘纸船")

        conflict = self.call("move_nodes", {
            "canvas_id": canvas["id"], "base_revision": 0,
            "idempotency_key": "stale-move", "positions": {
                "prompt-1": {"x": 30, "y": 40},
            },
        })
        self.assertTrue(conflict["result"]["isError"])
        error = json.loads(conflict["result"]["content"][0]["text"])
        self.assertEqual(error["code"], "canvas_conflict")

    def test_codex_request_response_tells_agent_where_to_deliver(self):
        canvas = self.structured(self.call("create_canvas", {
            "project_id": "default", "title": "交付", "kind": "smart",
        }))
        request = self.structured(self.call("create_codex_request", {
            "canvas_id": canvas["id"], "node_ids": [], "mode": "codex_llm",
            "base_revision": 0,
        }))
        self.assertEqual(request["status"], "waiting_codex")
        self.assertEqual(
            request["delivery_relative_path"],
            f"canvas/codex/{canvas['id']}/deliveries/{request['run_id']}")
        self.assertEqual(
            Path(request["delivery_directory"]),
            (self.output / request["delivery_relative_path"]).resolve())
        self.assertEqual(request["manifest_template"]["run_id"], request["run_id"])

        pending = self.structured(self.call("list_pending_requests", {}))
        self.assertEqual(
            pending["requests"][0]["delivery_directory"],
            request["delivery_directory"])

    def test_services_reload_projects_and_assets_written_by_web_process(self):
        # Simulate another long-lived process writing after MCP has started.
        other = VidFastMCPServices(self.output)
        created = other.canvas_store.create_project("网页新项目")

        projects = self.structured(self.call("list_projects", {}))["projects"]

        self.assertIn(created["id"], {item["id"] for item in projects})

    def test_actual_mcp_text_delivery_appears_on_smart_canvas(self):
        canvas = self.structured(self.call("create_canvas", {
            "project_id": "default", "title": "MCP 闭环", "kind": "smart",
        }))
        request = self.structured(self.call("create_codex_request", {
            "canvas_id": canvas["id"], "node_ids": [], "mode": "codex_llm",
            "base_revision": canvas["revision"],
        }))
        self.structured(self.call("claim_codex_request", {
            "canvas_id": canvas["id"], "run_id": request["run_id"],
        }))
        delivery = Path(request["delivery_directory"])
        delivery.mkdir(parents=True)
        (delivery / "result.md").write_text(
            "这是通过 MCP 写回的真实文本。", encoding="utf-8")
        manifest = dict(request["manifest_template"])
        manifest["summary"] = "MCP 文本完成"
        (delivery / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        (delivery / "READY").write_bytes(b"")

        published = self.structured(self.call("publish_delivery", {
            "canvas_id": canvas["id"], "run_id": request["run_id"],
        }))
        opened = self.structured(self.call(
            "open_canvas", {"canvas_id": canvas["id"]}))

        self.assertTrue(published["attached"])
        self.assertEqual(opened["nodes"][0]["data"]["text"],
                         "这是通过 MCP 写回的真实文本。")
        self.assertTrue((delivery.parent.parent / "processed" /
                         request["run_id"]).is_dir())

    def test_comfyui_tools_prepare_and_queue_a_real_local_job(self):
        self.services.comfyui.register_workflow({
            "schema_version": 1, "id": "mcp_flow", "name": "MCP Flow",
            "prompt": {
                "4": {"class_type": "KSampler", "inputs": {"steps": 20}},
                "9": {"class_type": "SaveImage", "inputs": {"images": ["4", 0]}},
            },
            "bindings": {
                "steps": {"node_id": "4", "input": "steps", "type": "integer"},
            },
        })
        canvas = self.structured(self.call("create_canvas", {
            "project_id": "default", "title": "MCP Comfy", "kind": "classic",
        }))
        canvas = self.structured(self.call("add_nodes", {
            "canvas_id": canvas["id"], "base_revision": 0,
            "idempotency_key": "add-comfy", "nodes": [{
                "id": "comfy1", "type": "comfyui", "position": {"x": 0, "y": 0},
                "data": {"workflow_id": "mcp_flow", "parameters": {"steps": 11}},
            }],
        }))
        prepared = self.structured(self.call("prepare_comfyui_run", {
            "canvas_id": canvas["id"], "node_id": "comfy1",
        }))
        with mock.patch.object(self.services, "_start_comfy_job", return_value=True):
            queued = self.structured(self.call("submit_comfyui_run", {
                "token": prepared["token"], "snapshot": prepared["snapshot"],
            }))
        self.assertEqual(queued["status"], "queued")
        refreshed = self.structured(self.call(
            "get_job", {"job_id": queued["job_id"]}))
        self.assertEqual(refreshed["provider"], "comfyui")

    def test_video_tools_prepare_and_queue_after_explicit_confirmation(self):
        canvas = self.structured(self.call("create_canvas", {
            "project_id": "default", "title": "MCP Video", "kind": "classic",
        }))
        canvas = self.structured(self.call("add_nodes", {
            "canvas_id": canvas["id"], "base_revision": 0,
            "idempotency_key": "add-video", "nodes": [
                {"id": "prompt1", "type": "prompt", "position": {"x": 0, "y": 0},
                 "data": {"text": "夜里的纸船"}},
                {"id": "video1", "type": "video_generation",
                 "position": {"x": 300, "y": 0}, "data": {
                     "model_id": "seedance-2.0", "parameters": {
                         "duration": 5, "resolution": "720p",
                         "aspect_ratio": "16:9", "generate_audio": False,
                         "watermark": False,
                     }}},
            ],
        }))
        canvas = self.structured(self.call("connect_nodes", {
            "canvas_id": canvas["id"], "base_revision": canvas["revision"],
            "idempotency_key": "connect-video", "edges": [{
                "id": "edge1", "source": "prompt1", "target": "video1",
                "sourceHandle": "output", "targetHandle": "prompt",
            }],
        }))
        prepared = self.structured(self.call("prepare_video_run", {
            "canvas_id": canvas["id"], "node_id": "video1",
        }))
        self.assertIn("billing_note", prepared["summary"])
        with mock.patch.object(self.services, "_start_video_job", return_value=True):
            queued = self.structured(self.call("submit_video_run", {
                "token": prepared["token"], "snapshot": prepared["snapshot"],
            }))
        self.assertEqual(queued["status"], "queued")
        job = self.structured(self.call("get_job", {"job_id": queued["job_id"]}))
        self.assertEqual(job["provider"], "video")

    def test_stdio_ignores_notifications_and_emits_one_line_per_response(self):
        source = io.StringIO("\n".join((
            json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25",
                           "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        )) + "\n")
        target = io.StringIO()

        serve_stdio(self.services, source, target)

        lines = target.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual([json.loads(line)["id"] for line in lines], [1, 2])

    def test_real_subprocess_smoke_has_protocol_only_on_stdout(self):
        command = [
            sys.executable, str(Path(__file__).with_name("vidfast_mcp_server.py")),
            "--output-dir", str(self.output),
        ]
        message = json.dumps({
            "jsonrpc": "2.0", "id": 7, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "smoke", "version": "1"}},
        }) + "\n"
        completed = subprocess.run(
            command, input=message, text=True, capture_output=True,
            check=False, timeout=10)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout.strip())
        self.assertEqual(payload["result"]["serverInfo"]["name"], "vidfast")


if __name__ == "__main__":
    unittest.main()
