#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VidFast local MCP server over newline-delimited JSON-RPC stdio."""

import argparse
import copy
import json
import sys
import threading
from pathlib import Path

from vidfast_canvas_assets import CanvasAssetError, CanvasAssetStore
from vidfast_canvas_graph import CanvasGraphService
from vidfast_canvas_service import CanvasRunService
from vidfast_canvas_store import CanvasStore, CanvasStoreError, ID_RE
from vidfast_codex_mailbox import CodexMailbox, CodexMailboxError
from vidfast_task_store import PersistentTaskStore
from vidfast_comfyui import ComfyUIError, ComfyUIService
from vidfast_canvas_video import CanvasVideoError, CanvasVideoExecutor


SUPPORTED_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = {
    SUPPORTED_PROTOCOL_VERSION, "2025-06-18", "2025-03-26",
}
SERVER_INFO = {"name": "vidfast", "version": "0.2.0"}


class MCPToolError(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def _object_schema(properties=None, required=()):
    return {
        "type": "object",
        "properties": properties or {},
        "required": list(required),
        "additionalProperties": False,
    }


ID = {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,128}$"}
REVISION = {"type": "integer", "minimum": 0}
STRING = {"type": "string"}
NODE_ARRAY = {"type": "array", "items": {"type": "object"}, "maxItems": 500}


def _tool(name, description, properties=None, required=()):
    return {
        "name": name,
        "description": description,
        "inputSchema": _object_schema(properties, required),
    }


TOOL_SCHEMAS = [
    _tool("list_projects", "列出 VidFast 项目。", {
        "deleted": {"type": "boolean"}}),
    _tool("get_project", "读取一个 VidFast 项目。", {
        "project_id": ID}, ("project_id",)),
    _tool("list_canvases", "列出画布，可按项目和回收站状态筛选。", {
        "project_id": ID, "deleted": {"type": "boolean"}}),
    _tool("open_canvas", "读取画布的当前修订、节点、连线与智能面板。", {
        "canvas_id": ID}, ("canvas_id",)),
    _tool("list_assets", "列出 VidFast 受管素材元数据，不返回原始路径。", {
        "project_id": ID, "deleted": {"type": "boolean"}}),
    _tool("list_pending_requests", "列出尚待处理的 Codex 画布待办。", {
        "canvas_id": ID}),
    _tool("get_request", "读取一个 Codex 画布待办及冻结快照。", {
        "canvas_id": ID, "run_id": ID}, ("canvas_id", "run_id")),
    _tool("list_jobs", "列出 VidFast 持久化生成任务。"),
    _tool("get_job", "读取一个 VidFast 生成任务。", {
        "job_id": STRING}, ("job_id",)),
    _tool("create_project", "创建项目。", {
        "name": STRING}, ("name",)),
    _tool("create_canvas", "在项目中创建普通或智能画布。", {
        "project_id": ID, "title": STRING,
        "kind": {"type": "string", "enum": ["classic", "smart"]},
    }, ("project_id", "title", "kind")),
    _tool("rename_canvas", "按修订号重命名画布。", {
        "canvas_id": ID, "base_revision": REVISION, "title": STRING,
    }, ("canvas_id", "base_revision", "title")),
    _tool("add_nodes", "用结构化补丁追加节点。", {
        "canvas_id": ID, "base_revision": REVISION,
        "idempotency_key": ID, "nodes": NODE_ARRAY,
    }, ("canvas_id", "base_revision", "idempotency_key", "nodes")),
    _tool("update_nodes", "用结构化补丁更新节点数据。", {
        "canvas_id": ID, "base_revision": REVISION,
        "idempotency_key": ID,
        "updates": {"type": "array", "items": {"type": "object"}},
    }, ("canvas_id", "base_revision", "idempotency_key", "updates")),
    _tool("move_nodes", "用结构化补丁移动节点。", {
        "canvas_id": ID, "base_revision": REVISION,
        "idempotency_key": ID,
        "positions": {"type": "object"},
    }, ("canvas_id", "base_revision", "idempotency_key", "positions")),
    _tool("connect_nodes", "用结构化补丁连接节点。", {
        "canvas_id": ID, "base_revision": REVISION,
        "idempotency_key": ID,
        "edges": {"type": "array", "items": {"type": "object"}},
    }, ("canvas_id", "base_revision", "idempotency_key", "edges")),
    _tool("delete_nodes", "按 ID 删除节点及关联连线。", {
        "canvas_id": ID, "base_revision": REVISION,
        "idempotency_key": ID,
        "ids": {"type": "array", "items": ID},
    }, ("canvas_id", "base_revision", "idempotency_key", "ids")),
    _tool("create_codex_request", "冻结当前画布选择并创建本地 Codex 待办。", {
        "canvas_id": ID, "node_ids": {"type": "array", "items": ID},
        "mode": {"type": "string", "enum": [
            "codex_llm", "codex_image", "workflow"]},
        "base_revision": REVISION,
    }, ("canvas_id", "node_ids", "mode", "base_revision")),
    _tool("claim_codex_request", "领取一个本地 Codex 待办。", {
        "canvas_id": ID, "run_id": ID}, ("canvas_id", "run_id")),
    _tool("fail_codex_request", "记录 Codex 待办失败及可见原因。", {
        "canvas_id": ID, "run_id": ID, "error": STRING,
    }, ("canvas_id", "run_id", "error")),
    _tool("publish_delivery", "验收 READY 交付、导入素材并向画布追加结果。", {
        "canvas_id": ID, "run_id": ID}, ("canvas_id", "run_id")),
    _tool("cancel_codex_request", "取消尚未导入的 Codex 待办。", {
        "canvas_id": ID, "run_id": ID}, ("canvas_id", "run_id")),
    _tool("prepare_video_run", "预检视频运行并返回费用确认摘要。", {
        "canvas_id": ID, "node_id": ID}, ("canvas_id", "node_id")),
    _tool("submit_video_run", "用已确认的快照提交视频运行。", {
        "token": STRING, "snapshot": {"type": "object"}},
        ("token", "snapshot")),
    _tool("prepare_comfyui_run", "预检本地 ComfyUI 工作流。", {
        "canvas_id": ID, "node_id": ID}, ("canvas_id", "node_id")),
    _tool("submit_comfyui_run", "提交已确认的本地 ComfyUI 工作流。", {
        "token": STRING, "snapshot": {"type": "object"}},
        ("token", "snapshot")),
    _tool("refresh_job", "刷新一个生成任务状态。", {
        "job_id": STRING}, ("job_id",)),
]
TOOL_BY_NAME = {tool["name"]: tool for tool in TOOL_SCHEMAS}


class VidFastMCPServices:
    """Direct local services; never loop back through HTTP or invoke Codex."""

    def __init__(self, output_dir):
        self.output_dir = Path(output_dir).expanduser().resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.canvas_root = self.output_dir / "canvas"
        self.canvas_store = CanvasStore(self.canvas_root)
        self.asset_store = CanvasAssetStore(
            self.canvas_root, self.canvas_store)
        self.graph = CanvasGraphService(self.canvas_store, self.asset_store)
        self.mailbox = CodexMailbox(
            self.canvas_root, self.canvas_store, self.asset_store)
        self.task_store = PersistentTaskStore(
            self.output_dir / "tasks.json", limit=100)
        self.comfyui = ComfyUIService(
            self.canvas_root, self.canvas_store, self.asset_store,
            self.task_store)
        self._active_comfy_jobs = set()
        self.video_runs = CanvasRunService(
            self.canvas_store, self.asset_store)
        self.video = CanvasVideoExecutor(
            self.output_dir, self.video_runs, self.canvas_store,
            self.asset_store, self.task_store)
        self._active_video_jobs = set()
        self._worker_lock = threading.Lock()
        self.mailbox.recover_ready_deliveries()

    def _reload_local_stores(self):
        """Reload other-process writes while retaining in-process replays."""
        replays = self.graph._replays
        self.canvas_store = CanvasStore(self.canvas_root)
        self.asset_store = CanvasAssetStore(
            self.canvas_root, self.canvas_store)
        self.graph = CanvasGraphService(self.canvas_store, self.asset_store)
        self.graph._replays = replays
        self.mailbox = CodexMailbox(
            self.canvas_root, self.canvas_store, self.asset_store)
        self.task_store = PersistentTaskStore(
            self.output_dir / "tasks.json", limit=100)
        self.comfyui.canvas_store = self.canvas_store
        self.comfyui.asset_store = self.asset_store
        self.comfyui.task_store = self.task_store
        self.video_runs.canvas_store = self.canvas_store
        self.video_runs.asset_store = self.asset_store
        self.video.canvas_store = self.canvas_store
        self.video.asset_store = self.asset_store
        self.video.task_store = self.task_store

    @staticmethod
    def _closed_arguments(name, arguments):
        if not isinstance(arguments, dict):
            raise MCPToolError("invalid_arguments", "工具参数必须是对象")
        schema = TOOL_BY_NAME[name]["inputSchema"]
        allowed = set(schema["properties"])
        required = set(schema.get("required", []))
        if set(arguments) - allowed or not required.issubset(arguments):
            raise MCPToolError("invalid_arguments", f"{name} 工具参数字段无效")
        return arguments

    def _project(self, project_id):
        for project in (self.canvas_store.list_projects() +
                        self.canvas_store.list_projects(deleted=True)):
            if project["id"] == project_id:
                return project
        raise MCPToolError("project_not_found", "项目不存在", 404)

    def _job_store(self):
        return self.task_store

    def _start_comfy_job(self, job_id):
        with self._worker_lock:
            if job_id in self._active_comfy_jobs:
                return False
            self._active_comfy_jobs.add(job_id)

        def execute():
            try:
                self.comfyui.execute(job_id)
            finally:
                with self._worker_lock:
                    self._active_comfy_jobs.discard(job_id)

        threading.Thread(target=execute, daemon=True).start()
        return True

    def _start_video_job(self, job_id):
        with self._worker_lock:
            if job_id in self._active_video_jobs:
                return False
            self._active_video_jobs.add(job_id)

        def execute():
            try:
                self.video.execute(job_id)
            finally:
                with self._worker_lock:
                    self._active_video_jobs.discard(job_id)

        threading.Thread(target=execute, daemon=True).start()
        return True

    def _request_with_delivery(self, request):
        value = copy.deepcopy(request)
        value["delivery_relative_path"] = (
            f"canvas/codex/{request['canvas_id']}/deliveries/{request['run_id']}")
        value["delivery_directory"] = str(
            self.output_dir / value["delivery_relative_path"])
        value["manifest_template"] = {
            "schema_version": 1,
            "canvas_id": request["canvas_id"],
            "node_id": request.get("node_id"),
            "run_id": request["run_id"],
            "output_kind": "text",
            "text_file": "result.md",
            "files": [],
            "summary": "",
            "created_at": int(request["created_at"]),
        }
        return value

    def call(self, name, arguments):
        if name not in TOOL_BY_NAME:
            raise KeyError(name)
        self._reload_local_stores()
        arguments = self._closed_arguments(name, arguments)
        if name == "list_projects":
            return {"projects": self.canvas_store.list_projects(
                deleted=arguments.get("deleted", False))}
        if name == "get_project":
            return self._project(arguments["project_id"])
        if name == "list_canvases":
            return {"canvases": self.canvas_store.list_canvases(
                project_id=arguments.get("project_id"),
                deleted=arguments.get("deleted", False))}
        if name == "open_canvas":
            return self.canvas_store.get_canvas(arguments["canvas_id"])
        if name == "list_assets":
            return {"assets": self.asset_store.list(
                project_id=arguments.get("project_id"),
                deleted=arguments.get("deleted", False))}
        if name == "list_pending_requests":
            requests = self.mailbox.list_requests(
                canvas_id=arguments.get("canvas_id"))
            return {"requests": [
                self._request_with_delivery(item) for item in requests
                if item["status"] in {"waiting_codex", "claimed", "failed"}
            ]}
        if name == "get_request":
            return self._request_with_delivery(self.mailbox.get_request(
                arguments["canvas_id"], arguments["run_id"]))
        if name == "list_jobs":
            return {"jobs": self._job_store().list()}
        if name == "get_job":
            job = self._job_store().get(arguments["job_id"])
            if job is None:
                raise MCPToolError("job_not_found", "任务不存在", 404)
            return job
        if name == "create_project":
            return self.canvas_store.create_project(arguments["name"])
        if name == "create_canvas":
            return self.canvas_store.create_canvas(
                arguments["project_id"], arguments["title"], arguments["kind"])
        if name == "rename_canvas":
            return self.canvas_store.rename_canvas(
                arguments["canvas_id"], arguments["base_revision"],
                arguments["title"])
        operation_names = {
            "add_nodes": "nodes", "update_nodes": "updates",
            "move_nodes": "positions", "connect_nodes": "edges",
            "delete_nodes": "ids",
        }
        if name in operation_names:
            value_key = operation_names[name]
            return self.graph.apply(
                arguments["canvas_id"], arguments["base_revision"],
                [{"op": name, value_key: arguments[value_key]}],
                arguments["idempotency_key"])
        if name == "create_codex_request":
            return self._request_with_delivery(self.mailbox.create_request(
                arguments["canvas_id"], arguments["node_ids"],
                arguments["mode"], arguments["base_revision"]))
        request_methods = {
            "claim_codex_request": self.mailbox.claim_request,
            "publish_delivery": self.mailbox.publish_delivery,
            "cancel_codex_request": self.mailbox.cancel_request,
        }
        if name in request_methods:
            return request_methods[name](
                arguments["canvas_id"], arguments["run_id"])
        if name == "fail_codex_request":
            return self.mailbox.fail_request(
                arguments["canvas_id"], arguments["run_id"], arguments["error"])
        if name == "prepare_video_run":
            return self.video.prepare_run(
                arguments["canvas_id"], arguments["node_id"], "mcp-stdio")
        if name == "submit_video_run":
            result = self.video.submit_run(
                arguments["token"], arguments["snapshot"], "mcp-stdio")
            self._start_video_job(result["job_id"])
            return result
        if name == "prepare_comfyui_run":
            return self.comfyui.prepare_run(
                arguments["canvas_id"], arguments["node_id"], "mcp-stdio")
        if name == "submit_comfyui_run":
            result = self.comfyui.submit_run(
                arguments["token"], arguments["snapshot"], "mcp-stdio")
            self._start_comfy_job(result["job_id"])
            return result
        if name == "refresh_job":
            job_id = arguments["job_id"]
            job = self.task_store.get(job_id)
            if job is None:
                raise MCPToolError("job_not_found", "任务不存在", 404)
            if self.comfyui.has_run(job_id) and job.get("status") != "succeeded":
                self._start_comfy_job(job_id)
            elif (self.video.has_run(job_id) and job.get("task_id") and
                  job.get("status") != "succeeded"):
                self._start_video_job(job_id)
            return self.task_store.get(job_id)
        raise KeyError(name)


def _rpc_result(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _rpc_error(request_id, code, message, data=None):
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _tool_result(value, is_error=False):
    text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    result = {"content": [{"type": "text", "text": text}]}
    if is_error:
        result["isError"] = True
    else:
        result["structuredContent"] = value
    return result


def dispatch(message, services):
    """Dispatch one decoded JSON-RPC message; notifications return None."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _rpc_error(
            message.get("id") if isinstance(message, dict) else None,
            -32600, "Invalid Request")
    request_id = message.get("id")
    method = message.get("method")
    if not isinstance(method, str):
        return _rpc_error(request_id, -32600, "Invalid Request")
    if request_id is None:
        return None
    if method == "initialize":
        params = message.get("params")
        if not isinstance(params, dict):
            return _rpc_error(request_id, -32602, "Invalid params")
        requested = params.get("protocolVersion")
        version = (requested if requested in SUPPORTED_PROTOCOL_VERSIONS
                   else SUPPORTED_PROTOCOL_VERSION)
        return _rpc_result(request_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": (
                "Operate VidFast local canvases and mailbox only. "
                "Write media to the returned delivery directory, create READY last, "
                "then call publish_delivery. This server never invokes Codex."),
        })
    if method == "ping":
        return _rpc_result(request_id, {})
    if method == "tools/list":
        params = message.get("params", {})
        if not isinstance(params, dict) or set(params) - {"cursor"}:
            return _rpc_error(request_id, -32602, "Invalid params")
        return _rpc_result(request_id, {"tools": copy.deepcopy(TOOL_SCHEMAS)})
    if method == "tools/call":
        params = message.get("params")
        if (not isinstance(params, dict) or set(params) - {"name", "arguments"} or
                not isinstance(params.get("name"), str)):
            return _rpc_error(request_id, -32602, "Invalid params")
        name = params["name"]
        if name not in TOOL_BY_NAME:
            return _rpc_error(request_id, -32602, "Unknown tool", {"name": name})
        try:
            value = services.call(name, params.get("arguments", {}))
            return _rpc_result(request_id, _tool_result(value))
        except (MCPToolError, CanvasStoreError, CanvasAssetError,
                CodexMailboxError, ComfyUIError, CanvasVideoError) as error:
            payload = {
                "code": getattr(error, "code", "tool_error"),
                "message": str(error),
                "status": getattr(error, "status", 400),
            }
            latest = getattr(error, "latest", None)
            if latest is not None:
                payload["latest"] = latest
            return _rpc_result(request_id, _tool_result(payload, is_error=True))
        except Exception as error:
            payload = {"code": "internal_error", "message": str(error), "status": 500}
            return _rpc_result(request_id, _tool_result(payload, is_error=True))
    return _rpc_error(request_id, -32601, "Method not found")


def serve_stdio(services, source=None, target=None):
    source = source or sys.stdin
    target = target or sys.stdout
    for raw in source:
        if not raw.strip():
            continue
        try:
            message = json.loads(raw)
            response = dispatch(message, services)
        except json.JSONDecodeError:
            response = _rpc_error(None, -32700, "Parse error")
        if response is None:
            continue
        target.write(json.dumps(
            response, ensure_ascii=False, allow_nan=False,
            separators=(",", ":")) + "\n")
        target.flush()


def _build_parser():
    parser = argparse.ArgumentParser(description="VidFast local stdio MCP server")
    parser.add_argument(
        "--output-dir",
        default=str(Path(__file__).resolve().parent / "output" / "vidfast_webui"),
        help="VidFast WebUI output directory (contains canvas/ and tasks.json)",
    )
    return parser


def main(argv=None):
    arguments = _build_parser().parse_args(argv)
    services = VidFastMCPServices(arguments.output_dir)
    serve_stdio(services)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "SUPPORTED_PROTOCOL_VERSION", "TOOL_SCHEMAS", "VidFastMCPServices",
    "dispatch", "serve_stdio", "main",
]
