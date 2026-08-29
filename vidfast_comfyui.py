#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Durable local ComfyUI workflow execution for VidFast canvases."""

import copy
import hashlib
import json
import mimetypes
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from vidfast_canvas_assets import CanvasAssetError
from vidfast_canvas_service import ConfirmationStore
from vidfast_canvas_store import CanvasStoreError, ID_RE
from vidfast_safety import sanitize_text


WORKFLOW_SCHEMA_VERSION = 1
RUN_SCHEMA_VERSION = 1
MEDIA_EXTENSIONS = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
    ".tif": "image/tiff", ".tiff": "image/tiff",
    ".mp4": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
    ".webm": "video/webm", ".avi": "video/x-msvideo",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
    ".aac": "audio/aac", ".flac": "audio/flac", ".ogg": "audio/ogg",
    ".opus": "audio/opus",
}
BINDING_TYPES = {"text", "integer", "number", "boolean", "asset"}


class ComfyUIError(ValueError):
    """Stable domain error for HTTP, MCP, tests and the task drawer."""

    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def _atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = Path(str(path) + ".tmp")
    descriptor = None
    try:
        descriptor = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = None
            json.dump(payload, handle, ensure_ascii=False, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _safe_base_url(value):
    try:
        parsed = urllib.parse.urlsplit(str(value).strip())
        port = parsed.port
    except (TypeError, ValueError) as error:
        raise ComfyUIError("invalid_comfyui_url", "ComfyUI 地址无效") from error
    if (parsed.scheme != "http" or parsed.username or parsed.password or
            parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or
            parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise ComfyUIError(
            "invalid_comfyui_url", "ComfyUI 只能使用本机 http 地址")
    if port is not None and not 1 <= port <= 65535:
        raise ComfyUIError("invalid_comfyui_url", "ComfyUI 端口无效")
    return urllib.parse.urlunsplit((
        "http", parsed.netloc, "", "", "")).rstrip("/")


class ComfyUIClient:
    """Small standard-library client for ComfyUI's stable HTTP endpoints."""

    def __init__(self, base_url, timeout=30):
        self.base_url = _safe_base_url(base_url)
        self.timeout = timeout

    def _json(self, path, payload=None):
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError,
                urllib.error.URLError) as error:
            raise ComfyUIError(
                "comfyui_unavailable", f"本地 ComfyUI 请求失败：{error}", 502
            ) from error

    def upload(self, filename, data, content_type):
        boundary = f"----VidFast{secrets.token_hex(12)}"
        safe_name = Path(str(filename)).name.replace('"', "")
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="image"; filename="{safe_name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8") + bytes(data) + f"\r\n--{boundary}--\r\n".encode("ascii")
        request = urllib.request.Request(
            f"{self.base_url}/upload/image", data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                value = json.loads(response.read().decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError,
                urllib.error.URLError) as error:
            raise ComfyUIError(
                "comfyui_upload_failed", f"素材上传到 ComfyUI 失败：{error}", 502
            ) from error
        if not isinstance(value, dict) or not isinstance(value.get("name"), str):
            raise ComfyUIError("comfyui_invalid_response", "ComfyUI 上传响应无效", 502)
        return value

    def submit(self, prompt, client_id):
        value = self._json("/prompt", {"prompt": prompt, "client_id": client_id})
        prompt_id = value.get("prompt_id") if isinstance(value, dict) else None
        if not isinstance(prompt_id, str) or not prompt_id:
            raise ComfyUIError("comfyui_invalid_response", "ComfyUI 未返回 prompt_id", 502)
        return prompt_id

    def history(self, prompt_id):
        value = self._json(f"/history/{urllib.parse.quote(prompt_id, safe='')}")
        if isinstance(value, dict) and prompt_id in value:
            value = value[prompt_id]
        return value if isinstance(value, dict) else {}

    def download(self, item):
        query = urllib.parse.urlencode({
            "filename": item.get("filename", ""),
            "subfolder": item.get("subfolder", ""),
            "type": item.get("type", "output"),
        })
        try:
            with urllib.request.urlopen(
                    f"{self.base_url}/view?{query}", timeout=self.timeout) as response:
                return response.read(), response.headers.get_content_type()
        except (OSError, urllib.error.URLError) as error:
            raise ComfyUIError(
                "comfyui_download_failed", f"下载 ComfyUI 输出失败：{error}", 502
            ) from error


class ComfyUIService:
    """Validate, submit, resume and import local ComfyUI canvas runs."""

    def __init__(self, root, canvas_store, asset_store, task_store,
                 client_factory=ComfyUIClient, confirmations=None,
                 clock=time.time, id_factory=lambda: secrets.token_urlsafe(12),
                 poll_interval=1, poll_limit=600):
        self.root = Path(root) / "comfyui"
        self.workflows_root = self.root / "workflows"
        self.runs_root = self.root / "runs"
        self.config_path = self.root / "config.json"
        self.canvas_store = canvas_store
        self.asset_store = asset_store
        self.task_store = task_store
        self.client_factory = client_factory
        self.clock = clock
        self.id_factory = id_factory
        self.poll_interval = poll_interval
        self.poll_limit = poll_limit
        self.confirmations = confirmations or ConfirmationStore(
            secrets.token_bytes(32), clock=clock)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.workflows_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.runs_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not self.config_path.exists():
            _atomic_json(self.config_path, {
                "schema_version": 1,
                "base_urls": ["http://127.0.0.1:8188"],
            })

    @staticmethod
    def _id(value, label):
        if not isinstance(value, str) or ID_RE.fullmatch(value) is None:
            raise ComfyUIError("invalid_id", f"{label}无效")
        return value

    def _base_urls(self):
        try:
            config = json.loads(self.config_path.read_text(encoding="utf-8"))
            values = config.get("base_urls")
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ComfyUIError("comfyui_config_invalid", "ComfyUI 配置损坏", 500) from error
        if (not isinstance(config, dict) or config.get("schema_version") != 1 or
                not isinstance(values, list) or not values):
            raise ComfyUIError("comfyui_config_invalid", "ComfyUI 配置无效", 500)
        return [_safe_base_url(value) for value in values]

    def configure(self, base_urls):
        if not isinstance(base_urls, list) or not 1 <= len(base_urls) <= 8:
            raise ComfyUIError("invalid_comfyui_url", "需要配置 1–8 个本机地址")
        normalized = list(dict.fromkeys(_safe_base_url(value) for value in base_urls))
        _atomic_json(self.config_path, {
            "schema_version": 1, "base_urls": normalized,
        })
        return {"base_urls": normalized}

    def get_config(self):
        return {"base_urls": self._base_urls()}

    @staticmethod
    def _workflow_id(value):
        if not isinstance(value, str) or ID_RE.fullmatch(value) is None:
            raise ComfyUIError(
                "invalid_workflow", "工作流 ID 只能包含字母、数字、下划线和连字符")
        return value

    @staticmethod
    def _binding(value, prompt):
        if not isinstance(value, dict) or set(value) - {
                "node_id", "input", "type", "kind", "min", "max"}:
            raise ComfyUIError("invalid_workflow", "工作流参数绑定字段无效")
        node_id = str(value.get("node_id") or "")
        input_name = value.get("input")
        binding_type = value.get("type")
        if (node_id not in prompt or not isinstance(input_name, str) or
                not input_name or binding_type not in BINDING_TYPES):
            raise ComfyUIError("invalid_workflow", "工作流参数绑定目标无效")
        node = prompt[node_id]
        if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
            raise ComfyUIError("invalid_workflow", "工作流节点 inputs 无效")
        if input_name not in node["inputs"]:
            raise ComfyUIError("invalid_workflow", "工作流参数绑定输入不存在")
        result = {"node_id": node_id, "input": input_name, "type": binding_type}
        if binding_type == "asset":
            if value.get("kind") not in {"image", "video", "audio"}:
                raise ComfyUIError("invalid_workflow", "素材绑定 kind 无效")
            result["kind"] = value["kind"]
        for key in ("min", "max"):
            if key in value:
                number = value[key]
                if isinstance(number, bool) or not isinstance(number, (int, float)):
                    raise ComfyUIError("invalid_workflow", "参数边界必须是数字")
                result[key] = number
        return result

    def _validate_workflow(self, document):
        if not isinstance(document, dict):
            raise ComfyUIError("invalid_workflow", "工作流必须是 JSON 对象")
        if set(document) - {"schema_version", "id", "name", "prompt", "bindings"}:
            raise ComfyUIError("invalid_workflow", "工作流包含未知字段")
        if document.get("schema_version") != WORKFLOW_SCHEMA_VERSION:
            raise ComfyUIError("invalid_workflow", "不支持的工作流版本")
        workflow_id = self._workflow_id(document.get("id"))
        name = document.get("name")
        prompt = document.get("prompt")
        bindings = document.get("bindings", {})
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
            raise ComfyUIError("invalid_workflow", "工作流名称长度必须为 1–80")
        if not isinstance(prompt, dict) or not prompt or len(prompt) > 2000:
            raise ComfyUIError("invalid_workflow", "ComfyUI prompt 图无效")
        clean_prompt = {}
        for raw_id, node in prompt.items():
            node_id = str(raw_id)
            if (not node_id or len(node_id) > 128 or not isinstance(node, dict) or
                    not isinstance(node.get("class_type"), str) or
                    not isinstance(node.get("inputs"), dict)):
                raise ComfyUIError("invalid_workflow", "ComfyUI prompt 节点无效")
            clean_prompt[node_id] = copy.deepcopy(node)
        if not isinstance(bindings, dict) or len(bindings) > 200:
            raise ComfyUIError("invalid_workflow", "工作流参数绑定无效")
        clean_bindings = {}
        for key, value in bindings.items():
            if not isinstance(key, str) or ID_RE.fullmatch(key) is None:
                raise ComfyUIError("invalid_workflow", "工作流参数名无效")
            clean_bindings[key] = self._binding(value, clean_prompt)
        return {
            "schema_version": WORKFLOW_SCHEMA_VERSION,
            "id": workflow_id,
            "name": name.strip(),
            "prompt": clean_prompt,
            "bindings": clean_bindings,
        }

    def register_workflow(self, document):
        workflow = self._validate_workflow(document)
        _atomic_json(self.workflows_root / f"{workflow['id']}.json", workflow)
        return self._workflow_summary(workflow)

    def import_prompt(self, workflow_id, name, prompt):
        """Import a normal ComfyUI API-format prompt and infer editable inputs."""
        if not isinstance(prompt, dict):
            raise ComfyUIError("invalid_workflow", "ComfyUI API 工作流必须是对象")
        bindings = {}
        for raw_node_id, node in prompt.items():
            node_id = str(raw_node_id)
            inputs = node.get("inputs") if isinstance(node, dict) else None
            if not isinstance(inputs, dict):
                continue
            for input_name, value in inputs.items():
                if isinstance(value, list) or isinstance(value, dict) or value is None:
                    continue
                key_base = re.sub(
                    r"[^A-Za-z0-9_-]+", "_", f"{node_id}_{input_name}").strip("_-")
                if not key_base:
                    continue
                key = key_base[:128]
                suffix = 2
                while key in bindings:
                    tail = f"_{suffix}"
                    key = key_base[:128 - len(tail)] + tail
                    suffix += 1
                lowered = str(input_name).lower()
                if isinstance(value, str) and any(
                        marker in lowered for marker in ("image", "mask")):
                    binding_type, kind = "asset", "image"
                elif isinstance(value, str) and "video" in lowered:
                    binding_type, kind = "asset", "video"
                elif isinstance(value, str) and any(
                        marker in lowered for marker in ("audio", "sound")):
                    binding_type, kind = "asset", "audio"
                elif type(value) is bool:
                    binding_type, kind = "boolean", None
                elif type(value) is int:
                    binding_type, kind = "integer", None
                elif isinstance(value, float):
                    binding_type, kind = "number", None
                elif isinstance(value, str):
                    binding_type, kind = "text", None
                else:
                    continue
                binding = {
                    "node_id": node_id, "input": str(input_name),
                    "type": binding_type,
                }
                if kind:
                    binding["kind"] = kind
                bindings[key] = binding
        return self.register_workflow({
            "schema_version": WORKFLOW_SCHEMA_VERSION,
            "id": workflow_id, "name": name, "prompt": prompt,
            "bindings": bindings,
        })

    @staticmethod
    def _workflow_summary(workflow):
        parameters = []
        for key, binding in workflow["bindings"].items():
            if binding["type"] == "asset":
                continue
            item = {
                "name": key, "type": binding["type"],
                "default": copy.deepcopy(
                    workflow["prompt"][binding["node_id"]]["inputs"][binding["input"]]),
            }
            for field in ("min", "max"):
                if field in binding:
                    item[field] = binding[field]
            parameters.append(item)
        return {
            "id": workflow["id"], "name": workflow["name"],
            "parameter_count": len(parameters),
            "asset_count": sum(
                1 for value in workflow["bindings"].values()
                if value["type"] == "asset"),
            "parameters": parameters,
        }

    def list_workflows(self):
        values = []
        for path in sorted(self.workflows_root.glob("*.json")):
            try:
                workflow = self._validate_workflow(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, UnicodeError, json.JSONDecodeError, ComfyUIError):
                continue
            values.append(self._workflow_summary(workflow))
        return values

    def _load_workflow(self, workflow_id):
        workflow_id = self._workflow_id(workflow_id)
        path = self.workflows_root / f"{workflow_id}.json"
        try:
            return self._validate_workflow(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError as error:
            raise ComfyUIError("workflow_not_found", "ComfyUI 工作流不存在", 404) from error
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ComfyUIError("invalid_workflow", "ComfyUI 工作流文件损坏", 500) from error

    @staticmethod
    def _parameter_value(name, binding, value):
        kind = binding["type"]
        valid = ((kind == "text" and isinstance(value, str)) or
                 (kind == "integer" and type(value) is int) or
                 (kind == "number" and not isinstance(value, bool) and
                  isinstance(value, (int, float))) or
                 (kind == "boolean" and type(value) is bool))
        if not valid:
            raise ComfyUIError("invalid_parameters", f"{name} 参数类型无效")
        if kind in {"integer", "number"}:
            if "min" in binding and value < binding["min"]:
                raise ComfyUIError("invalid_parameters", f"{name} 小于最小值")
            if "max" in binding and value > binding["max"]:
                raise ComfyUIError("invalid_parameters", f"{name} 超过最大值")
        return copy.deepcopy(value)

    @staticmethod
    def _asset_digest(path):
        digest = hashlib.sha256()
        with Path(path).open("rb") as handle:
            while True:
                block = handle.read(1024 * 1024)
                if not block:
                    break
                digest.update(block)
        return digest.hexdigest()

    def prepare_run(self, canvas_id, node_id, session_id):
        try:
            canvas = self.canvas_store.get_canvas(canvas_id)
        except CanvasStoreError as error:
            raise ComfyUIError(error.code, str(error), error.status) from error
        node = next((item for item in canvas["nodes"] if item["id"] == node_id), None)
        if node is None or node.get("type") != "comfyui":
            raise ComfyUIError("generation_node_not_found", "ComfyUI 节点不存在", 404)
        workflow = self._load_workflow(node.get("data", {}).get("workflow_id"))
        supplied = node.get("data", {}).get("parameters", {})
        if not isinstance(supplied, dict):
            raise ComfyUIError("invalid_parameters", "ComfyUI 参数必须是对象")
        parameter_bindings = {
            key: value for key, value in workflow["bindings"].items()
            if value["type"] != "asset"
        }
        if set(supplied) - set(parameter_bindings):
            unknown = sorted(set(supplied) - set(parameter_bindings))[0]
            raise ComfyUIError("invalid_parameters", f"工作流不支持参数 {unknown}")
        parameters = {}
        for name, binding in parameter_bindings.items():
            default = workflow["prompt"][binding["node_id"]]["inputs"][binding["input"]]
            parameters[name] = self._parameter_value(
                name, binding, supplied[name] if name in supplied else default)

        asset_bindings = sorted(
            ((key, value) for key, value in workflow["bindings"].items()
             if value["type"] == "asset"), key=lambda pair: pair[0])
        nodes = {item["id"]: item for item in canvas["nodes"]}
        incoming = sorted(
            (edge for edge in canvas["edges"] if edge.get("target") == node_id),
            key=lambda edge: edge["id"])
        incoming_assets = []
        for edge in incoming:
            source = nodes.get(edge.get("source"))
            if source and source.get("type") == "asset":
                incoming_assets.append(source)
        if len(incoming_assets) != len(asset_bindings):
            raise ComfyUIError(
                "invalid_graph", "连接的素材数量与工作流素材输入数量不一致")
        assets = []
        for (binding_name, binding), source in zip(asset_bindings, incoming_assets):
            asset_id = source.get("data", {}).get("asset_id")
            try:
                asset = self.asset_store.get(asset_id)
                path, _mime = self.asset_store.resolve_content(asset_id)
            except CanvasAssetError as error:
                raise ComfyUIError("asset_missing", "ComfyUI 输入素材不可用", 404) from error
            if asset["project_id"] != canvas["project_id"] or asset["kind"] != binding["kind"]:
                raise ComfyUIError("asset_mismatch", "ComfyUI 输入素材类型或项目不匹配", 409)
            if self._asset_digest(path) != asset["sha256"]:
                raise ComfyUIError("asset_changed", "ComfyUI 输入素材内容已改变", 409)
            assets.append({
                "binding": binding_name, "asset_id": asset["id"],
                "kind": asset["kind"], "sha256": asset["sha256"],
                "name": asset["display_name"], "mime_type": asset["mime_type"],
            })
        run_id = self._id(self.id_factory(), "运行 ID")
        prompt_text = json.dumps(workflow["prompt"], ensure_ascii=False,
                                 sort_keys=True, separators=(",", ":"))
        snapshot = {
            "schema_version": RUN_SCHEMA_VERSION,
            "kind": "comfyui",
            "canvas_id": canvas["id"], "project_id": canvas["project_id"],
            "node_id": node_id, "run_id": run_id,
            "canvas_revision": canvas["revision"],
            "workflow_id": workflow["id"], "workflow_name": workflow["name"],
            "workflow_sha256": hashlib.sha256(prompt_text.encode("utf-8")).hexdigest(),
            "workflow_prompt": copy.deepcopy(workflow["prompt"]),
            "bindings": copy.deepcopy(workflow["bindings"]),
            "parameters": parameters, "assets": assets,
        }
        token, expires_at = self.confirmations.issue(snapshot, session_id)
        return {
            "token": token, "expires_at": expires_at,
            "snapshot": copy.deepcopy(snapshot), "request": {},
            "asset_ids": {item["binding"]: item["asset_id"] for item in assets},
            "summary": {
                "model": f"ComfyUI · {workflow['name']}", "prompt": "本地工作流",
                "parameters": copy.deepcopy(parameters),
                "assets": [{
                    "label": item["binding"], "name": item["name"],
                    "role": item["kind"],
                } for item in assets],
                "media_reports": [{
                    "label": item["binding"], "name": item["name"],
                    "kind": item["kind"], "mime_type": item["mime_type"],
                    "size": self.asset_store.get(item["asset_id"])["size"],
                } for item in assets],
                "warnings": ["任务只发送到本机 ComfyUI。"],
                "estimated_extra_image_cost": 0,
            },
        }

    def _run_path(self, job_id):
        self._id(job_id, "任务 ID")
        return self.runs_root / f"{job_id}.json"

    def has_run(self, job_id):
        try:
            return self._run_path(job_id).is_file()
        except ComfyUIError:
            return False

    def _load_run(self, job_id):
        try:
            value = json.loads(self._run_path(job_id).read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise ComfyUIError("job_not_found", "ComfyUI 任务不存在", 404) from error
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ComfyUIError("job_corrupt", "ComfyUI 任务状态损坏", 500) from error
        if not isinstance(value, dict) or value.get("schema_version") != RUN_SCHEMA_VERSION:
            raise ComfyUIError("job_corrupt", "ComfyUI 任务状态无效", 500)
        return value

    def submit_run(self, token, snapshot, session_id):
        try:
            self.confirmations.consume(token, snapshot, session_id)
        except Exception as error:
            raise ComfyUIError(
                getattr(error, "code", "confirmation_invalid"), str(error),
                getattr(error, "status", 409)) from error
        if not isinstance(snapshot, dict) or snapshot.get("kind") != "comfyui":
            raise ComfyUIError("invalid_snapshot", "ComfyUI 运行快照无效")
        # Recheck every managed input after confirmation and before queueing.
        for item in snapshot.get("assets", []):
            try:
                path, _mime = self.asset_store.resolve_content(item["asset_id"])
            except (KeyError, CanvasAssetError) as error:
                raise ComfyUIError("asset_missing", "ComfyUI 输入素材不可用", 404) from error
            if self._asset_digest(path) != item.get("sha256"):
                raise ComfyUIError("asset_changed", "ComfyUI 输入素材内容已改变", 409)
        job_id = self._id(self.id_factory(), "任务 ID")
        run = {
            "schema_version": RUN_SCHEMA_VERSION, "job_id": job_id,
            "status": "queued", "prompt_id": None, "base_url": self._base_urls()[0],
            "snapshot": copy.deepcopy(snapshot), "created_at": int(self.clock()),
            "updated_at": int(self.clock()),
        }
        _atomic_json(self._run_path(job_id), run)
        self.task_store.put(job_id, {
            "status": "queued", "model": f"ComfyUI · {snapshot.get('workflow_name')}",
            "prompt": "本地工作流", "task_id": None,
            "provider": "comfyui", "workflow_id": snapshot.get("workflow_id"),
            "source": "canvas", "canvas_id": snapshot.get("canvas_id"),
            "node_id": snapshot.get("node_id"), "run_id": snapshot.get("run_id"),
        })
        return {"job_id": job_id, "run_id": snapshot["run_id"], "status": "queued"}

    def _save_run(self, run, **changes):
        run.update(copy.deepcopy(changes))
        run["updated_at"] = int(self.clock())
        _atomic_json(self._run_path(run["job_id"]), run)
        return run

    def _client(self, run):
        return self.client_factory(run["base_url"])

    def submit_prompt(self, job_id):
        run = self._load_run(job_id)
        if run.get("prompt_id"):
            return run["prompt_id"]
        snapshot = run["snapshot"]
        prompt = copy.deepcopy(snapshot["workflow_prompt"])
        client = self._client(run)
        for item in snapshot.get("assets", []):
            path, content_type = self.asset_store.resolve_content(item["asset_id"])
            uploaded = client.upload(item["name"], Path(path).read_bytes(), content_type)
            binding = snapshot["bindings"][item["binding"]]
            prompt[binding["node_id"]]["inputs"][binding["input"]] = uploaded["name"]
        for name, value in snapshot.get("parameters", {}).items():
            binding = snapshot["bindings"][name]
            prompt[binding["node_id"]]["inputs"][binding["input"]] = copy.deepcopy(value)
        prompt_id = client.submit(prompt, f"vidfast-{snapshot['run_id']}")
        self._save_run(run, status="running", prompt_id=prompt_id)
        self.task_store.update(job_id, status="running", task_id=prompt_id, error=None)
        return prompt_id

    @staticmethod
    def _output_items(history):
        result = []
        outputs = history.get("outputs") if isinstance(history, dict) else None
        if not isinstance(outputs, dict):
            return result
        for node_id, output in outputs.items():
            if not isinstance(output, dict):
                continue
            for output_key, values in output.items():
                values = values if isinstance(values, list) else [values]
                for item in values:
                    if isinstance(item, dict) and isinstance(item.get("filename"), str):
                        extension = Path(item["filename"]).suffix.lower()
                        if extension in MEDIA_EXTENSIONS:
                            result.append((str(node_id), str(output_key), dict(item)))
        return result

    def _append_results(self, snapshot, asset_ids):
        for _attempt in range(5):
            try:
                canvas = self.canvas_store.get_canvas(snapshot["canvas_id"])
            except CanvasStoreError:
                return False
            source = next((node for node in canvas["nodes"]
                           if node["id"] == snapshot["node_id"]), None)
            if source is None:
                return False
            existing = {node["id"] for node in canvas["nodes"]}
            nodes = list(canvas["nodes"])
            edges = list(canvas["edges"])
            for index, asset_id in enumerate(asset_ids, 1):
                result_id = f"result-{snapshot['run_id']}-{index}"
                if result_id in existing:
                    continue
                asset = self.asset_store.get(asset_id)
                nodes.append({
                    "id": result_id, "type": "result",
                    "position": {
                        "x": source["position"]["x"] + 320,
                        "y": source["position"]["y"] + (index - 1) * 180,
                    },
                    "data": {
                        "run_id": snapshot["run_id"], "source": "comfyui",
                        "output_kind": asset["kind"], "asset_ids": [asset_id],
                        "summary": f"{snapshot['workflow_name']} 输出 {index}",
                        "status": "completed", "completed_at": int(self.clock()),
                    },
                })
                edges.append({
                    "id": f"edge-{snapshot['run_id']}-{index}",
                    "source": source["id"], "target": result_id,
                })
            document = {
                "title": canvas["title"], "composer": canvas.get("composer"),
                "nodes": nodes, "edges": edges, "viewport": canvas["viewport"],
            }
            try:
                self.canvas_store.save_canvas(canvas["id"], canvas["revision"], document)
                return True
            except CanvasStoreError as error:
                if error.code != "canvas_conflict":
                    raise
        raise ComfyUIError("canvas_conflict", "ComfyUI 结果暂时无法挂接到画布", 409)

    def execute(self, job_id):
        try:
            prompt_id = self.submit_prompt(job_id)
            run = self._load_run(job_id)
            client = self._client(run)
            history = None
            for _attempt in range(self.poll_limit):
                candidate = client.history(prompt_id)
                if self._output_items(candidate):
                    history = candidate
                    break
                if candidate.get("status", {}).get("status_str") == "error":
                    raise ComfyUIError("comfyui_failed", "ComfyUI 工作流执行失败", 502)
                if self.poll_interval:
                    time.sleep(self.poll_interval)
            items = self._output_items(history or {})
            if not items:
                raise ComfyUIError("comfyui_no_output", "ComfyUI 没有可导入的媒体输出", 502)
            asset_ids = list(run.get("asset_ids") or [])
            for _node_id, _output_key, item in items[len(asset_ids):]:
                data, content_type = client.download(item)
                filename = Path(item["filename"]).name
                expected_type = MEDIA_EXTENSIONS[Path(filename).suffix.lower()]
                declared_type = content_type if str(content_type).split("/", 1)[0] == expected_type.split("/", 1)[0] else expected_type
                asset = self.asset_store.import_bytes(
                    run["snapshot"]["project_id"], filename, declared_type, data)
                asset_ids.append(asset["id"])
                self._save_run(run, status="importing", asset_ids=asset_ids)
            attached = self._append_results(run["snapshot"], asset_ids)
            self._save_run(run, status="succeeded", asset_ids=asset_ids, attached=attached)
            return self.task_store.update(
                job_id, status="succeeded", task_id=prompt_id, error=None,
                result_asset_ids=asset_ids, attached=attached)
        except Exception as error:
            message = str(error) or "ComfyUI 任务执行失败"
            try:
                run = self._load_run(job_id)
                self._save_run(run, status="failed", error=sanitize_text(message, 512))
            except ComfyUIError:
                pass
            return self.task_store.update(
                job_id, status="failed", error=sanitize_text(message, 512))

    def resumable_jobs(self):
        result = []
        for path in sorted(self.runs_root.glob("*.json")):
            try:
                run = self._load_run(path.stem)
            except ComfyUIError:
                continue
            if run.get("status") in {"queued", "running", "importing"}:
                result.append(run["job_id"])
        return result


__all__ = ["ComfyUIClient", "ComfyUIError", "ComfyUIService"]
