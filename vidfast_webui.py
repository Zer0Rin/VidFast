#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VidFast 视频客户端的本地 WebUI 服务。"""

import argparse
import copy
import fcntl
import ipaddress
import inspect
import json
import math
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import webbrowser
from collections import OrderedDict
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from vidfast_registry import DEFAULT_REGISTRY, RegistryError
from vidfast_media import (
    MediaError,
    check_binary_media,
    cleanup_task_workspace,
    prepare_image,
    prepare_media_assets,
)
from vidfast_video import (
    API_KEY_ENV,
    DEFAULT_BASE_URL,
    VidFastAPIError,
    VidFastVideoClient,
    load_keychain_api_key,
    save_keychain_api_key,
)
from vidfast_settings import LocalSettingsStore, normalize_base_url
from vidfast_capabilities import CapabilityStore
from vidfast_probe import (
    ProbeCacheError,
    ProbeError,
    UploadCapabilityProbe,
)
from vidfast_task_store import PersistentTaskStore
from vidfast_safety import public_http_url
from vidfast_canvas_store import CanvasStore, CanvasStoreError
from vidfast_canvas_assets import (
    MAX_IMPORT_BYTES as MAX_CANVAS_ASSET_BYTES,
    CanvasAssetError,
    CanvasAssetStore,
)
from vidfast_canvas_service import CanvasRunService, CanvasServiceError
from vidfast_canvas_graph import CanvasGraphService
from vidfast_codex_mailbox import CodexMailbox, CodexMailboxError
from vidfast_comfyui import ComfyUIError, ComfyUIService
from vidfast_native_llm import NativeLLMError, NativeLLMService
from vidfast_workflow_package import (
    MAX_PACKAGE_BYTES,
    WorkflowPackageError,
    WorkflowPackageService,
)


KIND_NAMES = {"image": "图片", "video": "视频", "audio": "音频"}
ROLE_GROUPS = {
    ("image", "reference"): "reference_images",
    ("image", "first_frame"): "first_frame",
    ("image", "last_frame"): "last_frame",
    ("video", "reference"): "reference_videos",
    ("audio", "reference"): "reference_audios",
}
MENTION_RE = re.compile(r"@(图片|视频|音频)\s+(\d+)")
FIELD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
LABEL_RE = re.compile(r"^(图片|视频|音频) ([1-9]\d*)$")
MAX_REQUEST_BYTES = 512 * 1024 * 1024
MAX_CANVAS_UPLOAD_BYTES = MAX_CANVAS_ASSET_BYTES + 1024 * 1024


class WebUIError(Exception):
    """可安全返回给浏览器的 WebUI 错误。"""

    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = copy.deepcopy(details) if isinstance(details, dict) else {}


def _reject_json_constant(value):
    raise ValueError(f"invalid constant: {value}")


def _strict_json_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("JSON number must be finite")
    return number


def _strict_json_loads(value):
    """Decode JSON while rejecting constants and exponent overflow."""
    return json.loads(
        value, parse_constant=_reject_json_constant,
        parse_float=_strict_json_float)


def normalize_mentions(prompt, labels):
    """校验 @素材编号并移除仅用于界面提示的 @ 前缀。"""
    available = set(labels)
    missing = {
        f"{kind} {number}"
        for kind, number in MENTION_RE.findall(str(prompt))
        if f"{kind} {number}" not in available
    }
    if missing:
        raise WebUIError(
            "invalid_reference", f"不存在的素材引用: {', '.join(sorted(missing))}")
    return MENTION_RE.sub(
        lambda match: f"{match.group(1)} {match.group(2)}", str(prompt))


def sanitize_output_name(value):
    """把用户给出的名称限制为无路径、可读的 mp4 文件名。"""
    raw = Path(str(value or "").replace("\\", "/")).name
    stem = Path(raw).stem.strip()
    stem = re.sub(r"\s+", "_", stem)
    stem = re.sub(r"[^\w\-\u4e00-\u9fff]+", "", stem, flags=re.UNICODE)
    stem = stem.strip("._-") or "vidfast-video"
    return f"{stem[:100]}.mp4"


def _require(condition, code, message):
    if not condition:
        raise WebUIError(code, message)


def _parameter_map(model):
    return {item["name"]: item for item in model["parameters"]}


def _normalize_parameter(payload, definition):
    name = definition["name"]
    value = payload.get(name, definition.get("default"))
    if definition["type"] == "integer":
        _require(type(value) is int, "validation_error",
                 f"{definition['label']}必须是整数")
        _require(definition["min"] <= value <= definition["max"],
                 "validation_error",
                 f"{definition['label']}必须在 {definition['min']}–{definition['max']} 之间")
    elif definition["type"] == "select":
        _require(value in definition["options"], "validation_error",
                 f"{definition['label']}无效")
    elif definition["type"] == "boolean":
        _require(type(value) is bool, "validation_error",
                 f"{definition['label']}设置无效")
    elif definition["type"] in {"text", "textarea"}:
        _require(isinstance(value, str), "validation_error",
                 f"{definition['label']}必须是字符串")
    return value


def _mode_is_active(name, groups):
    if name == "frames":
        return bool(groups["first_frame"] or groups["last_frame"])
    if name == "reference":
        return bool(groups["reference_images"] or groups["reference_videos"] or
                    groups["reference_audios"])
    return bool(groups.get(name, ()))


def validate_job_request(payload, registry=DEFAULT_REGISTRY):
    """校验浏览器请求元数据并返回供上传层使用的规范结构。"""
    _require(isinstance(payload, dict), "validation_error", "request 必须是 JSON 对象")
    model_id = str(payload.get("model") or "").lower()
    try:
        model = registry.get(model_id)
    except RegistryError as exc:
        raise WebUIError("validation_error", str(exc)) from exc
    parameter_definitions = _parameter_map(model)
    request_fields = {
        "model", "prompt", "assets", "save_name",
        "confirm_extra_image_cost",
    }
    unsupported_parameters = sorted(
        set(payload) - request_fields - set(parameter_definitions))
    if unsupported_parameters:
        raise WebUIError("validation_error",
                         f"{unsupported_parameters[0]} 参数不支持")
    prompt = str(payload.get("prompt") or "").strip()
    _require(bool(prompt), "validation_error", "Prompt 不能为空")
    if model["adapter"] == "h3-v1":
        _require(len(prompt) <= 7000, "validation_error", "H3 Prompt 最多 7000 字符")

    assets = payload.get("assets") or []
    _require(isinstance(assets, list), "validation_error", "assets 必须是数组")
    groups = {name: [] for name in (
        "first_frame", "last_frame", "reference_images",
        "reference_videos", "reference_audios")}
    labels = set()
    field_ids = set()
    normalized_assets = []
    kind_counts = {"image": 0, "video": 0, "audio": 0}

    for item in assets:
        _require(isinstance(item, dict), "validation_error", "素材描述格式错误")
        field_id = str(item.get("field_id") or "")
        label = str(item.get("label") or "")
        kind = str(item.get("kind") or "")
        role = str(item.get("role") or "reference")
        name = Path(str(item.get("name") or "file")).name
        _require(bool(FIELD_ID_RE.fullmatch(field_id)), "validation_error", "素材字段 ID 无效")
        _require(field_id not in field_ids, "validation_error", "素材字段 ID 重复")
        match = LABEL_RE.fullmatch(label)
        _require(bool(match), "validation_error", "素材编号格式错误")
        _require(kind in KIND_NAMES, "validation_error", "素材类型无效")
        _require(match.group(1) == KIND_NAMES[kind], "validation_error", "素材编号与类型不匹配")
        _require(label not in labels, "validation_error", f"素材编号重复: {label}")
        group = ROLE_GROUPS.get((kind, role))
        _require(group is not None, "validation_error", f"{label} 的用途无效")
        field_ids.add(field_id)
        labels.add(label)
        kind_counts[kind] += 1
        groups[group].append(field_id)
        normalized_assets.append({
            "field_id": field_id, "label": label, "kind": kind,
            "role": role, "name": name,
        })

    for kind, label, unit in (("image", "参考图片", "张"),
                              ("video", "参考视频", "段"),
                              ("audio", "参考音频", "段")):
        maximum = model["assets"][kind]["max_count"]
        _require(kind_counts[kind] <= maximum, "validation_error",
                 f"{label}最多 {maximum} {unit}")
    modes = model["modes"]
    _require(len(groups["first_frame"]) <= modes.get("first_frame_max", 1),
             "validation_error", "首帧最多一张")
    _require(len(groups["last_frame"]) <= modes.get("last_frame_max", 1),
             "validation_error", "尾帧最多一张")

    reference_visuals = bool(groups["reference_images"] or groups["reference_videos"])
    for exclusive in modes.get("exclusive", []):
        active_count = sum(_mode_is_active(name, groups) for name in exclusive)
        if active_count > 1:
            if exclusive == ["frames", "reference_images", "reference_videos"]:
                message = "首尾帧、参考图片和参考视频三种模式互斥"
            else:
                message = f"{model['label']} 首尾帧模式与 Reference 模式互斥"
            raise WebUIError("validation_error", message)
    if modes.get("audio_requires_visual"):
        _require(not groups["reference_audios"] or reference_visuals,
                 "validation_error", f"{model['label']} 音频必须搭配参考图片或参考视频")
    if "mixed_reference_max" in modes:
        reference_total = sum(len(groups[name]) for name in (
            "reference_images", "reference_videos", "reference_audios"))
        _require(reference_total <= modes["mixed_reference_max"],
                 "validation_error",
                 f"{model['label']} 混合参考素材最多 {modes['mixed_reference_max']} 个")

    confirm_extra_image_cost = payload.get("confirm_extra_image_cost", False)
    _require(type(confirm_extra_image_cost) is bool, "validation_error",
             "额外图片费用确认必须是布尔值")
    image_cost_after = model.get("warnings", {}).get("image_cost_after")
    if (image_cost_after is not None and
            kind_counts["image"] > image_cost_after):
        _require(confirm_extra_image_cost, "validation_error",
                 f"第 {image_cost_after + 1} 张图片起会产生额外费用，请明确确认")

    parameter_payload = dict(payload)
    if parameter_payload.get("duration") is None:
        parameter_payload.pop("duration", None)
    if parameter_payload.get("resolution"):
        parameter_payload["resolution"] = (
            str(parameter_payload["resolution"]).upper()
            if model["adapter"] == "h3-v1" else
            str(parameter_payload["resolution"]).lower())
    parameter_values = {
        name: _normalize_parameter(parameter_payload, definition)
        for name, definition in parameter_definitions.items()
    }
    duration = parameter_values["duration"]
    resolution = parameter_values["resolution"]
    aspect_ratio = parameter_values["aspect_ratio"]
    generate_audio = parameter_values.get("generate_audio")
    watermark = parameter_values.get("watermark", False)
    enhance_prompt = parameter_values.get("enhance_prompt", False)

    return {
        "model": model_id,
        "prompt": normalize_mentions(prompt, labels),
        **parameter_values,
        "duration": duration,
        "resolution": resolution,
        "aspect_ratio": aspect_ratio,
        "generate_audio": generate_audio,
        "watermark": watermark,
        "enhance_prompt": enhance_prompt,
        "save_name": sanitize_output_name(payload.get("save_name")),
        "confirm_extra_image_cost": confirm_extra_image_cost,
        "assets": normalized_assets,
        "groups": groups,
    }


class JobStore:
    """有界、线程安全的进程内任务状态表。"""

    def __init__(self, limit=100):
        self.limit = int(limit)
        self._items = OrderedDict()
        self._lock = threading.Lock()

    def put(self, job_id, value):
        with self._lock:
            self._items[job_id] = dict(value)
            self._items.move_to_end(job_id)
            while len(self._items) > self.limit:
                self._items.popitem(last=False)
            return dict(self._items[job_id])

    def get(self, job_id):
        with self._lock:
            value = self._items.get(job_id)
            return dict(value) if value is not None else None

    def update(self, job_id, **changes):
        with self._lock:
            if job_id not in self._items:
                return None
            self._items[job_id].update(changes)
            return dict(self._items[job_id])

    def remove(self, job_id):
        with self._lock:
            return self._items.pop(job_id, None) is not None


class WebUIApp:
    """本地 HTTP 层共享状态及可注入依赖。"""

    def __init__(self, web_root=None, output_root=None, key_loader=None,
                 key_saver=None, client_factory=None, thread_factory=None,
                 base_url=None, settings_store=None, registry=DEFAULT_REGISTRY,
                 capability_store=None, probe_factory=None,
                 canvas_store=None, canvas_asset_store=None,
                 canvas_service=None, canvas_graph_service=None,
                 codex_mailbox=None, comfyui_service=None):
        root = Path(__file__).resolve().parent
        self.web_root = Path(web_root or root / "webui").resolve()
        self.output_root = Path(output_root or root / "output" / "vidfast_webui").resolve()
        self.key_loader = key_loader or load_keychain_api_key
        self.key_saver = key_saver or save_keychain_api_key
        self.client_factory = client_factory or VidFastVideoClient
        self.thread_factory = thread_factory or threading.Thread
        self.registry = registry
        self.capabilities = capability_store or CapabilityStore(
            self.output_root / "capabilities.json")
        self.capability_store = self.capabilities
        self.probe_factory = probe_factory or UploadCapabilityProbe
        self.session_token = secrets.token_urlsafe(32)
        self.jobs = JobStore(limit=100)
        startup_url = (base_url or os.environ.get("VIDFAST_BASE_URL")
                       or DEFAULT_BASE_URL)
        self.settings = settings_store or LocalSettingsStore(
            self.output_root / "settings.json", startup_url)
        if base_url or os.environ.get("VIDFAST_BASE_URL"):
            self._base_url = normalize_base_url(startup_url)
        else:
            self._base_url = self.settings.get_base_url()
        self._instance_lock_fd = None
        self.acquire_instance_lock()
        try:
            self.history = PersistentTaskStore(
                self.output_root / "tasks.json", limit=100)
            self.history.mark_interrupted()
            canvas_root = self.output_root / "canvas"
            self.canvas_store = canvas_store or CanvasStore(canvas_root)
            self.canvas_asset_store = (
                canvas_asset_store or CanvasAssetStore(
                    canvas_root, self.canvas_store))
            self.canvas_service = canvas_service or CanvasRunService(
                self.canvas_store, self.canvas_asset_store,
                registry=self.registry)
            self.canvas_graph_service = (
                canvas_graph_service or CanvasGraphService(
                    self.canvas_store, self.canvas_asset_store))
            self.codex_mailbox = codex_mailbox or CodexMailbox(
                canvas_root, self.canvas_store, self.canvas_asset_store)
            self.codex_mailbox.recover_ready_deliveries()
            self.comfyui_service = comfyui_service or ComfyUIService(
                canvas_root, self.canvas_store, self.canvas_asset_store,
                self.history)
            self.native_llm_service = NativeLLMService(
                canvas_root / "llm", self.canvas_store,
                self.canvas_asset_store)
            self.workflow_packages = WorkflowPackageService(
                self.canvas_store, self.canvas_asset_store)
        except Exception:
            self.release_instance_lock()
            raise
        for record in reversed(self.history.list()):
            self.jobs.put(record["id"], record)
        self.history_warning = self.history.load_warning or self.settings.load_warning
        self._worker_lock = threading.Lock()
        self._active_workers = set()
        self._probe_lock = threading.RLock()
        self._probe_cancel_event = threading.Event()
        self._probe_state = {
            "probe_id": None,
            "status": "idle",
            "model": None,
            "base_url": None,
            "stage": None,
            "attempts": 0,
            "observed_bytes": None,
            "safe_bytes": None,
            "cleanup_warning": None,
            "error_code": None,
            "error": None,
        }
        self.allowed_hosts = {"127.0.0.1", "localhost", "::1"}
        self._configured = False

    @staticmethod
    def _canvas_error(error):
        if isinstance(error, CanvasStoreError):
            details = ({"latest": error.latest}
                       if error.latest is not None else None)
            return WebUIError(error.code, str(error), error.status, details)
        if isinstance(error, (CanvasAssetError, CanvasServiceError,
                              CodexMailboxError, ComfyUIError,
                              NativeLLMError, WorkflowPackageError)):
            details = None
            latest = getattr(error, "latest", None)
            if latest is not None:
                details = {"latest": latest}
            return WebUIError(error.code, str(error), error.status, details)
        return error

    def canvas_call(self, function, *args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (CanvasStoreError, CanvasAssetError, CanvasServiceError,
                CodexMailboxError, ComfyUIError,
                NativeLLMError, WorkflowPackageError) as error:
            raise self._canvas_error(error) from error

    def canvas_bootstrap(self, include_private=False):
        result = {
            "session_token": self.session_token,
            "configured": self.key_is_configured(),
            "base_url": self.current_base_url(),
            "models": self.registry.public_models(),
        }
        if include_private:
            result.update({
                "projects": self.canvas_call(self.canvas_store.list_projects),
                "canvases": self.canvas_call(self.canvas_store.list_canvases),
                "assets": self.canvas_call(self.canvas_asset_store.list),
                "codex_requests": self.canvas_call(
                    self.codex_mailbox.list_requests),
                "codex_unattached": self.canvas_call(
                    self.codex_mailbox.list_unattached),
                "jobs": self.list_jobs(),
                "comfyui_workflows": self.canvas_call(
                    self.comfyui_service.list_workflows),
                "comfyui_config": self.canvas_call(
                    self.comfyui_service.get_config),
                "llm_provider": self.canvas_call(
                    self.native_llm_service.public_config),
                "warning": self.history_warning,
            })
        return result

    @staticmethod
    def parse_canvas_asset_upload(content_type, body):
        if not str(content_type).lower().startswith("multipart/form-data"):
            raise WebUIError(
                "validation_error", "Content-Type 必须是 multipart/form-data")
        envelope = (
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode(
                "utf-8") + body)
        message = BytesParser(policy=policy.default).parsebytes(envelope)
        if not message.is_multipart():
            raise WebUIError("validation_error", "multipart 请求格式错误")
        project_id = None
        uploaded = None
        for part in message.iter_parts():
            if part.get_content_disposition() != "form-data":
                continue
            field = part.get_param("name", header="content-disposition")
            data = part.get_payload(decode=True) or b""
            filename = part.get_filename()
            if field == "project_id" and filename is None:
                if project_id is not None:
                    raise WebUIError("validation_error", "project_id 字段重复")
                try:
                    project_id = data.decode("utf-8").strip()
                except UnicodeDecodeError as error:
                    raise WebUIError(
                        "validation_error", "project_id 编码无效") from error
            elif field == "file" and filename:
                if uploaded is not None:
                    raise WebUIError("validation_error", "file 字段重复")
                uploaded = {
                    "filename": filename,
                    "content_type": part.get_content_type(),
                    "data": data,
                }
            else:
                raise WebUIError("validation_error", "素材上传字段不受支持")
        if not project_id or uploaded is None:
            raise WebUIError(
                "validation_error", "素材上传需要 project_id 和 file")
        return project_id, uploaded

    def prepare_canvas_run(self, canvas_id, node_id, session_id):
        canvas = self.canvas_call(self.canvas_store.get_canvas, canvas_id)
        node = next((item for item in canvas["nodes"]
                     if item["id"] == node_id), None)
        if node is not None and node.get("type") == "comfyui":
            return self.canvas_call(
                self.comfyui_service.prepare_run,
                canvas_id, node_id, session_id)
        return self.canvas_call(
            self.canvas_service.prepare_run, canvas_id, node_id, session_id)

    def submit_canvas_run(self, token, snapshot, session_id):
        if isinstance(snapshot, dict) and snapshot.get("kind") == "comfyui":
            result = self.canvas_call(
                self.comfyui_service.submit_run,
                token, snapshot, session_id)
            record = self.history.get(result["job_id"])
            if record:
                self.jobs.put(result["job_id"], record)
            self._start_worker(
                result["job_id"],
                lambda: self.comfyui_service.execute(result["job_id"]))
            return result
        consumed = self.canvas_call(
            self.canvas_service.consume_run, token, snapshot, session_id)
        asset_paths = {}
        for field_id, asset_id in consumed["asset_ids"].items():
            path, _mime = self.canvas_call(
                self.canvas_asset_store.resolve_content, asset_id)
            asset_paths[field_id] = path
        job_id = self.start_canvas_job(
            consumed["request"], asset_paths, consumed["provenance"])
        return {
            "job_id": job_id,
            "run_id": consumed["provenance"]["run_id"],
            "status": "queued",
        }

    def _put_job(self, job_id, record):
        runtime = self.jobs.put(job_id, record)
        try:
            self.history.put(job_id, record)
        except (OSError, TypeError, ValueError):
            self.history_warning = (
                "任务历史暂时无法写入；当前任务仍会继续运行，请勿关闭本地服务")
        return runtime

    def _update_job(self, job_id, **changes):
        runtime = self.jobs.update(job_id, **changes)
        if runtime is None:
            persisted = self.history.get(job_id)
            if persisted is None:
                return None
            self.jobs.put(job_id, persisted)
            runtime = self.jobs.update(job_id, **changes)
        try:
            persisted = self.history.update(job_id, **changes)
            if persisted is None:
                self.history.put(job_id, runtime)
        except (OSError, TypeError, ValueError):
            self.history_warning = (
                "任务历史暂时无法写入；当前任务仍会继续运行，请勿关闭本地服务")
        return runtime

    def acquire_instance_lock(self):
        if self._instance_lock_fd is not None:
            return
        self.output_root.mkdir(parents=True, exist_ok=True)
        lock_path = self.output_root / ".webui.lock"
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            os.chmod(lock_path, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            raise WebUIError(
                "already_running", "该输出目录的视频工作台已经在运行", 409)
        except Exception:
            os.close(descriptor)
            raise
        self._instance_lock_fd = descriptor

    def release_instance_lock(self):
        descriptor = self._instance_lock_fd
        if descriptor is None:
            return
        self._instance_lock_fd = None
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

    def key_is_configured(self):
        if self._configured or os.environ.get(API_KEY_ENV):
            return True
        return bool(self.key_loader())

    def current_base_url(self):
        return self._base_url

    def save_config(self, base_url, api_key=None):
        try:
            normalized = normalize_base_url(base_url)
        except ValueError as exc:
            raise WebUIError("validation_error", str(exc)) from exc
        key = str(api_key or "").strip()
        if not key and not self.key_is_configured():
            raise WebUIError(
                "validation_error", "首次配置时 API Key 不能为空")
        if key:
            self.key_saver(key)
            self._configured = True
        self._base_url = self.settings.set_base_url(normalized)
        return {"configured": self.key_is_configured(),
                "base_url": self._base_url}

    def _new_client(self, base_url):
        """构造绑定到任务地址的客户端，并兼容旧的无参测试工厂。"""
        try:
            signature = inspect.signature(self.client_factory)
            accepts_kwargs = any(
                item.kind == inspect.Parameter.VAR_KEYWORD
                for item in signature.parameters.values())
            accepts_url = ("base_url" in signature.parameters or
                           accepts_kwargs)
            accepts_registry = ("registry" in signature.parameters or
                                accepts_kwargs)
        except (TypeError, ValueError):
            accepts_url = True
            accepts_registry = True
        kwargs = {}
        if accepts_url:
            kwargs["base_url"] = base_url
        if accepts_registry:
            kwargs["registry"] = self.registry
        if kwargs:
            return self.client_factory(**kwargs)
        return self.client_factory()

    def bootstrap(self):
        return {
            "configured": self.key_is_configured(),
            "base_url": self.current_base_url(),
            "session_token": self.session_token,
            "models": self.registry.public_models(),
            "image_capabilities": self._public_image_capabilities(),
        }

    def _public_image_capabilities(self):
        """Expose only safe image-limit facts for the normalized active URL."""
        base_url = self.current_base_url()
        result = {}
        for model_id in self.registry.supported_ids:
            rule = self.registry.file_rule(
                model_id, "image", "multipart").get("transport", {})
            registry_default = {
                key: rule[key] for key in ("hard_bytes", "safe_bytes")
                if type(rule.get(key)) is int and rule[key] > 0
            }
            registry_default["source"] = str(
                rule.get("source") or "registry")
            record = self.capabilities.get(
                base_url, model_id, "multipart", "image")
            last_valid = None
            if record:
                last_valid = {
                    "observed_bytes": record["observed_bytes"],
                    "safe_bytes": record["safe_bytes"],
                    "checked_at": record["checked_at"],
                    "source": record["source"],
                }
            result[model_id] = {
                "registry_default": registry_default,
                "last_valid": last_valid,
            }
        return result

    def probe_state(self):
        with self._probe_lock:
            return dict(self._probe_state)

    @staticmethod
    def _probe_is_active(state):
        return state.get("status") in {"starting", "running", "cancelling"}

    def _update_probe_progress(self, probe_id, stage, data):
        safe_stage = (stage if stage in {
            "group_created", "uploading", "measured"
        } else "running")
        source = data if isinstance(data, dict) else {}
        changes = {"stage": safe_stage}
        for key in ("attempt", "attempts", "requested_bytes",
                    "observed_bytes", "safe_bytes"):
            value = source.get(key)
            if type(value) is int and value >= 0:
                changes[key] = value
        if "attempt" in changes:
            changes["attempts"] = changes.pop("attempt")
        with self._probe_lock:
            if self._probe_state.get("probe_id") != probe_id:
                return
            if self._probe_state.get("status") != "cancelling":
                changes["status"] = "running"
            self._probe_state.update(changes)

    def _finish_probe(self, probe_id, status, **changes):
        with self._probe_lock:
            if self._probe_state.get("probe_id") != probe_id:
                return
            self._probe_state.update({
                "status": status,
                "stage": "complete",
                **changes,
            })

    def _run_probe(self, probe_id, probe, cancel_event,
                   base_url, model, transport, kind):
        try:
            result = probe.run(
                cancel_event,
                lambda stage, data: self._update_probe_progress(
                    probe_id, stage, data))
        except ProbeError as exc:
            self._finish_probe(
                probe_id,
                "cancelled" if exc.code == "cancelled" else "failed",
                error=exc.default_message, error_code=exc.code,
                cleanup_warning=exc.cleanup_warning)
        except Exception:
            self._finish_probe(
                probe_id, "failed", error="上传能力检测失败",
                error_code="probe_failed", cleanup_warning=None)
        else:
            # Linearization point: cancellation and successful persistence
            # both own this lock, so neither can observe a half-committed state.
            with self._probe_lock:
                if self._probe_state.get("probe_id") != probe_id:
                    return
                if (cancel_event.is_set() or
                        self._probe_state.get("status") == "cancelling"):
                    self._probe_state.update({
                        "status": "cancelled",
                        "stage": "complete",
                        "error": "用户已取消检测",
                        "error_code": "cancelled",
                        "cleanup_warning": result.cleanup_warning,
                    })
                    return
                try:
                    self.capabilities.put(
                        base_url, model, transport, kind,
                        result.observed_bytes, result.safe_bytes)
                except Exception:
                    error = ProbeCacheError().with_cleanup_warning(
                        result.cleanup_warning)
                    self._probe_state.update({
                        "status": "failed",
                        "stage": "complete",
                        "error": str(error),
                        "error_code": error.code,
                        "cleanup_warning": error.cleanup_warning,
                    })
                    return
                self._probe_state.update({
                    "status": "succeeded",
                    "stage": "complete",
                    "attempts": result.attempts,
                    "observed_bytes": result.observed_bytes,
                    "safe_bytes": result.safe_bytes,
                    "cleanup_warning": result.cleanup_warning,
                    "error_code": None,
                    "error": None,
                })

    def start_probe(self, payload):
        if not isinstance(payload, dict) or set(payload) != {"model"}:
            raise WebUIError(
                "validation_error", "检测请求只允许 model 字段")
        model_id = payload.get("model")
        if not isinstance(model_id, str):
            raise WebUIError("validation_error", "model 必须是字符串")
        try:
            model = self.registry.get(model_id)
        except RegistryError as exc:
            raise WebUIError("validation_error", str(exc)) from exc
        configuration = model.get("probe") or {}
        if not configuration.get("supported"):
            raise WebUIError(
                "probe_unsupported",
                f"{model['label']} 不支持安全上传检测，不会创建视频任务")
        transport = configuration.get("transport")
        kind = configuration.get("kind")
        if transport != "multipart" or kind != "image":
            raise WebUIError(
                "probe_unsupported", "该模型没有安全的图片上传检测协议")

        with self._probe_lock:
            if self._probe_is_active(self._probe_state):
                raise WebUIError(
                    "probe_running", "已有上传能力检测正在运行", 409)
            base_url = self.current_base_url()
            try:
                client = self._new_client(base_url)
                adapter = client._adapter(model_id)
                if not getattr(adapter, "supports_probe", False):
                    raise ValueError("协议适配器不支持上传能力检测")
                image_rule = model["assets"]["image"]
                probe = self.probe_factory(
                    adapter, self.output_root / "probe",
                    max_bytes=configuration["max_bytes"],
                    precision_bytes=configuration["precision_bytes"],
                    safe_ratio=configuration["safe_ratio"],
                    min_edge=image_rule["min_edge"],
                    max_edge=image_rule["max_edge"])
            except (VidFastAPIError, ValueError) as exc:
                raise WebUIError("probe_unavailable", str(exc)) from exc
            except Exception as exc:
                raise WebUIError(
                    "probe_unavailable", "无法启动上传能力检测") from exc

            probe_id = secrets.token_urlsafe(12)
            cancel_event = threading.Event()
            self._probe_cancel_event = cancel_event
            self._probe_state = {
                "probe_id": probe_id,
                "status": "running",
                "model": model_id,
                "base_url": base_url,
                "stage": "starting",
                "attempts": 0,
                "observed_bytes": None,
                "safe_bytes": None,
                "cleanup_warning": None,
                "error_code": None,
                "error": None,
            }
            worker = self.thread_factory(
                target=lambda: self._run_probe(
                    probe_id, probe, cancel_event, base_url,
                    model_id, transport, kind),
                daemon=True)
            try:
                worker.start()
            except Exception as exc:
                self._probe_state.update({
                    "status": "failed",
                    "stage": "complete",
                    "error": "无法启动上传能力检测",
                    "error_code": "probe_unavailable",
                    "cleanup_warning": None,
                })
                raise WebUIError(
                    "probe_unavailable", "无法启动上传能力检测", 500) from exc
            return dict(self._probe_state)

    def cancel_probe(self):
        with self._probe_lock:
            if self._probe_is_active(self._probe_state):
                self._probe_cancel_event.set()
                self._probe_state.update({
                    "status": "cancelling",
                    "stage": "cancelling",
                })
            return dict(self._probe_state)

    def clear_capability(self, model_id):
        if not isinstance(model_id, str):
            raise WebUIError("validation_error", "缺少 model 参数")
        try:
            self.registry.get(model_id)
        except RegistryError as exc:
            raise WebUIError("validation_error", str(exc)) from exc
        base_url = self.current_base_url()
        cleared = self.capabilities.clear(
            base_url, model_id, "multipart", "image")
        return {
            "cleared": cleared,
            "model": model_id,
            "base_url": base_url,
        }

    def save_key(self, value):
        key = str(value or "").strip()
        if not key:
            raise WebUIError("validation_error", "API Key 不能为空")
        self.key_saver(key)
        self._configured = True

    @staticmethod
    def _parse_multipart(content_type, body):
        if not str(content_type).lower().startswith("multipart/form-data"):
            raise WebUIError("validation_error", "Content-Type 必须是 multipart/form-data")
        envelope = (
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
            + body)
        message = BytesParser(policy=policy.default).parsebytes(envelope)
        if not message.is_multipart():
            raise WebUIError("validation_error", "multipart 请求格式错误")
        request_payload = None
        files = {}
        for part in message.iter_parts():
            if part.get_content_disposition() != "form-data":
                continue
            field_id = part.get_param("name", header="content-disposition")
            data = part.get_payload(decode=True) or b""
            filename = part.get_filename()
            if field_id == "request" and filename is None:
                if request_payload is not None:
                    raise WebUIError("validation_error", "request 字段重复")
                try:
                    request_payload = _strict_json_loads(data.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    raise WebUIError("invalid_json", "request JSON 格式错误")
                continue
            if not field_id or not filename:
                raise WebUIError("validation_error", "文件分片缺少字段名或文件名")
            if field_id in files:
                raise WebUIError("validation_error", f"文件字段重复: {field_id}")
            files[field_id] = {
                "filename": Path(filename).name,
                "content_type": part.get_content_type(),
                "data": data,
            }
        if request_payload is None:
            raise WebUIError("validation_error", "缺少 request 字段")
        return request_payload, files

    def _file_rule(self, model, kind):
        return self.registry.file_rule(model, kind, "multipart")

    def effective_file_rule(self, model, kind, transport="multipart", base_url=None):
        """Return a registry rule overlaid by an exact manual-probe result."""
        rule = self.registry.file_rule(model, kind, transport)
        record = self.capabilities.get(
            base_url or self.current_base_url(), model, transport, kind)
        if record:
            rule["transport"]["hard_bytes"] = record["observed_bytes"]
            rule["transport"]["safe_bytes"] = record["safe_bytes"]
            rule["transport"]["auto_optimize_bytes"] = record["safe_bytes"]
            rule["transport"]["auto_optimize_inclusive"] = True
            rule["transport"]["source"] = "manual_probe"
            rule["transport"]["checked_at"] = record["checked_at"]
        return rule

    def _file_limit(self, model, kind):
        """Compatibility helper retained for callers and older tests."""
        return self._file_rule(model, kind)["transport"].get("hard_bytes")

    @staticmethod
    def _public_media_report(label, report):
        """Return only browser-safe media metadata, never filesystem paths."""
        source = report if isinstance(report, dict) else {}
        result = {
            "label": str(label),
            "changed": bool(source.get("changed", False)),
        }
        for stage in ("before", "after"):
            value = source.get(stage)
            if not isinstance(value, dict):
                continue
            result[stage] = {
                key: value.get(key)
                for key in ("format", "bytes", "width", "height", "has_alpha")
                if key in value
            }
        quality = source.get("quality")
        result["quality"] = quality if type(quality) is int else None
        result["notices"] = []
        notices = source.get("notices")
        if isinstance(notices, list):
            for notice in notices:
                if not isinstance(notice, dict):
                    continue
                result["notices"].append({
                    key: str(notice.get(key) or "")
                    for key in ("level", "code", "message")
                })
        return result

    @staticmethod
    def _cleanup_upload_dir(upload_dir):
        return cleanup_task_workspace(upload_dir, remover=shutil.rmtree)

    @staticmethod
    def _raise_with_cleanup_warning(exc, cleanup_warning):
        if not cleanup_warning:
            raise exc
        if isinstance(exc, WebUIError):
            raise WebUIError(
                exc.code, f"{exc}；{cleanup_warning}", exc.status) from exc
        raise WebUIError(
            "local_cleanup_failed",
            f"操作未完成；{cleanup_warning}", 500) from exc

    def _prepare_uploaded_media(self, normalized, files, upload_dir,
                                task_base_url):
        expected = {asset["field_id"] for asset in normalized["assets"]}
        received = set(files)
        unknown = sorted(received - expected)
        missing = sorted(expected - received)
        if unknown:
            raise WebUIError(
                "validation_error", f"未知文件字段: {', '.join(unknown)}")
        if missing:
            raise WebUIError(
                "validation_error",
                f"素材与文件不匹配，缺少: {', '.join(missing)}")

        assets_by_id = {
            item["field_id"]: item for item in normalized["assets"]}
        source_paths = {}
        for field_id, uploaded in files.items():
            asset = assets_by_id[field_id]
            extension = Path(asset["name"]).suffix.lower()
            rule = self._file_rule(normalized["model"], asset["kind"])
            if extension not in rule["extensions"]:
                raise WebUIError(
                    "validation_error",
                    f"{asset['label']} 的文件扩展名不受支持")
            uploaded_extension = Path(uploaded["filename"]).suffix.lower()
            if uploaded_extension != extension:
                raise WebUIError(
                    "validation_error",
                    f"{asset['label']} 的上传文件名与素材描述不一致")
            destination = Path(upload_dir) / (
                f"upload-{secrets.token_hex(12)}{extension}")
            descriptor = os.open(
                destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(uploaded["data"])
                output.flush()
                os.fsync(output.fileno())
            source_paths[field_id] = destination

        return self._prepare_media_paths(
            normalized, source_paths, upload_dir, task_base_url)

    def _prepare_media_paths(self, normalized, source_paths, upload_dir,
                             task_base_url):
        expected = {asset["field_id"] for asset in normalized["assets"]}
        received = set(source_paths) if isinstance(source_paths, dict) else set()
        unknown = sorted(received - expected)
        missing = sorted(expected - received)
        if unknown:
            raise WebUIError(
                "validation_error", f"未知素材路径字段: {', '.join(unknown)}")
        if missing:
            raise WebUIError(
                "validation_error",
                f"素材与路径不匹配，缺少: {', '.join(missing)}")

        upload_dir = Path(upload_dir)
        descriptors = []
        for asset in normalized["assets"]:
            field_id = asset["field_id"]
            extension = Path(asset["name"]).suffix.lower()
            rule = self._file_rule(normalized["model"], asset["kind"])
            if extension not in rule["extensions"]:
                raise WebUIError(
                    "validation_error",
                    f"{asset['label']} 的文件扩展名不受支持")
            source = Path(source_paths[field_id])
            if source.is_symlink() or not source.is_file():
                raise WebUIError(
                    "media_invalid", f"{asset['label']} 的受管素材不存在")
            if source.suffix.lower() != extension:
                raise WebUIError(
                    "validation_error",
                    f"{asset['label']} 的受管文件扩展名不一致")
            destination = upload_dir / (
                f"source-{secrets.token_hex(12)}{extension}")
            try:
                descriptor = os.open(
                    destination,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600,
                )
                with source.open("rb") as input_file, os.fdopen(
                        descriptor, "wb") as output_file:
                    shutil.copyfileobj(input_file, output_file)
                    output_file.flush()
                    os.fsync(output_file.fileno())
                os.chmod(destination, 0o600)
            except OSError as exc:
                try:
                    destination.unlink()
                except OSError:
                    pass
                raise WebUIError(
                    "media_invalid", f"无法复制{asset['label']}") from exc
            descriptors.append({
                "key": field_id,
                "kind": asset["kind"],
                "label": asset["label"],
                "path": str(destination),
            })

        def rule_resolver(kind):
            if kind == "image":
                return self.effective_file_rule(
                    normalized["model"], kind, base_url=task_base_url)
            return self._file_rule(normalized["model"], kind)

        try:
            prepared_paths, reports = prepare_media_assets(
                descriptors, rule_resolver, upload_dir,
                normalized["resolution"], normalized["aspect_ratio"],
                image_preparer=prepare_image,
                binary_checker=check_binary_media)
        except MediaError as exc:
            raise WebUIError("media_invalid", str(exc)) from exc
        public_reports = [
            self._public_media_report(report.get("label"), report)
            for report in reports
        ]
        return prepared_paths, public_reports

    def _normalize_canvas_request(self, request_data):
        if not isinstance(request_data, dict):
            raise WebUIError("validation_error", "画布生成请求必须是对象")
        model_id = request_data.get("model")
        try:
            model = self.registry.get(model_id)
        except RegistryError as exc:
            raise WebUIError("validation_error", str(exc)) from exc
        parameter_names = {
            definition["name"] for definition in model["parameters"]}
        tolerated_normalized = {
            "groups", "duration", "resolution", "aspect_ratio",
            "generate_audio", "watermark", "enhance_prompt",
        }
        allowed = {
            "model", "prompt", "assets", "save_name",
            "confirm_extra_image_cost",
        } | parameter_names | tolerated_normalized
        unknown = sorted(set(request_data) - allowed)
        if unknown:
            raise WebUIError(
                "validation_error", f"{unknown[0]} 参数不支持")
        payload = {
            "model": model_id,
            "prompt": request_data.get("prompt"),
            "assets": copy.deepcopy(request_data.get("assets")),
            "save_name": request_data.get("save_name"),
            # A canvas request reaches this method only after the server-side
            # single-use paid confirmation has been consumed.
            "confirm_extra_image_cost": True,
        }
        for name in parameter_names:
            if name in request_data:
                payload[name] = copy.deepcopy(request_data[name])
        return validate_job_request(payload, registry=self.registry)

    def start_canvas_job(self, request_data, asset_paths, provenance):
        normalized = self._normalize_canvas_request(request_data)
        task_base_url = self.current_base_url()
        upload_dir = Path(tempfile.mkdtemp(prefix="vidfast-canvas-job-"))
        try:
            prepared, reports = self._prepare_media_paths(
                normalized, asset_paths, upload_dir, task_base_url)
            return self.start_job(
                normalized, prepared, upload_dir,
                media_reports=reports, base_url=task_base_url,
                provenance=provenance)
        except Exception as exc:
            warning = self._cleanup_upload_dir(upload_dir)
            self._raise_with_cleanup_warning(exc, warning)

    def preflight_job(self, content_type, body):
        """Run media checks without creating a client or a generation task."""
        payload, files = self._parse_multipart(content_type, body)
        normalized = validate_job_request(payload, registry=self.registry)
        task_base_url = self.current_base_url()
        upload_dir = Path(tempfile.mkdtemp(prefix="vidfast-preflight-"))
        try:
            _paths, reports = self._prepare_uploaded_media(
                normalized, files, upload_dir, task_base_url)
        except Exception as exc:
            warning = self._cleanup_upload_dir(upload_dir)
            self._raise_with_cleanup_warning(exc, warning)
        warning = self._cleanup_upload_dir(upload_dir)
        result = {"media_reports": reports}
        if warning:
            result["cleanup_warning"] = warning
        return result

    def create_job(self, content_type, body):
        payload, files = self._parse_multipart(content_type, body)
        normalized = validate_job_request(payload, registry=self.registry)
        task_base_url = self.current_base_url()
        upload_dir = Path(tempfile.mkdtemp(prefix="vidfast-webui-"))
        try:
            prepared_paths, media_reports = self._prepare_uploaded_media(
                normalized, files, upload_dir, task_base_url)
            return self.start_job(
                normalized, prepared_paths, upload_dir,
                media_reports=media_reports, base_url=task_base_url)
        except Exception as exc:
            warning = self._cleanup_upload_dir(upload_dir)
            self._raise_with_cleanup_warning(exc, warning)

    def start_job(self, request_data, file_paths, upload_dir,
                  media_reports=None, base_url=None, provenance=None):
        job_id = secrets.token_urlsafe(12)
        safe_provenance = {"source": "quick"}
        if provenance is not None:
            public = PersistentTaskStore.public_record(job_id, provenance)
            safe_provenance = {
                key: public.get(key)
                for key in ("source", "canvas_id", "node_id", "run_id")
            }
            if (safe_provenance["source"] != "canvas" or
                    any(not safe_provenance[key]
                        for key in ("canvas_id", "node_id", "run_id"))):
                raise WebUIError(
                    "validation_error", "画布任务来源信息无效")
        record = {
            "status": "queued", "model": request_data["model"],
            "task_id": None, "provider_status": None, "error": None,
            "usage": None, "saved_path": None, "media_url": None,
            "source_url": None,
            "cleanup_warning": None,
            "created_at": int(time.time()),
            "prompt": request_data["prompt"],
            "duration": request_data["duration"],
            "resolution": request_data["resolution"],
            "aspect_ratio": request_data["aspect_ratio"],
            "generate_audio": request_data["generate_audio"],
            "enhance_prompt": request_data["enhance_prompt"],
            "watermark": request_data["watermark"],
            "base_url": base_url or self.current_base_url(),
            "save_name": request_data["save_name"],
            "assets": request_data["assets"],
            "media_reports": list(media_reports or []),
            "_request": request_data, "_file_paths": dict(file_paths),
            "_upload_dir": str(upload_dir),
            **safe_provenance,
        }
        self._put_job(job_id, record)
        self._start_worker(
            job_id, lambda: self.run_job(job_id, upload_dir=upload_dir))
        return job_id

    def _start_worker(self, job_id, target):
        with self._worker_lock:
            if job_id in self._active_workers:
                return False
            self._active_workers.add(job_id)

        def run_once():
            try:
                target()
            finally:
                with self._worker_lock:
                    self._active_workers.discard(job_id)

        worker = self.thread_factory(target=run_once, daemon=True)
        try:
            worker.start()
        except Exception:
            with self._worker_lock:
                self._active_workers.discard(job_id)
            raise
        return True

    def _paths_for_group(self, record, group_name):
        request_data = record["_request"]
        file_paths = record["_file_paths"]
        return [file_paths[field_id] for field_id in request_data["groups"][group_name]]

    def run_job(self, job_id, upload_dir=None):
        cleanup_dir = str(upload_dir) if upload_dir is not None else None
        record = self.jobs.get(job_id)
        if record is None:
            if cleanup_dir:
                warning = self._cleanup_upload_dir(cleanup_dir)
                if warning:
                    self.history_warning = warning
            return
        cleanup_dir = cleanup_dir or record.get("_upload_dir")
        self._update_job(job_id, status="submitting")
        request_data = record["_request"]
        try:
            client = self._new_client(record["base_url"])
            first_frames = self._paths_for_group(record, "first_frame")
            last_frames = self._paths_for_group(record, "last_frame")
            model_definition = self.registry.get(request_data["model"])
            parameter_values = {
                definition["name"]: request_data[definition["name"]]
                for definition in model_definition["parameters"]
            }
            result = client.generate(
                model=request_data["model"], prompt=request_data["prompt"],
                first_frame=first_frames[0] if first_frames else None,
                last_frame=last_frames[0] if last_frames else None,
                reference_images=self._paths_for_group(record, "reference_images"),
                reference_videos=self._paths_for_group(record, "reference_videos"),
                reference_audios=self._paths_for_group(record, "reference_audios"),
                duration=request_data["duration"], resolution=request_data["resolution"],
                aspect_ratio=request_data["aspect_ratio"],
                generate_audio=request_data["generate_audio"],
                watermark=request_data["watermark"],
                enhance_prompt=request_data["enhance_prompt"],
                parameters=parameter_values,
                on_task=lambda task_id: self._update_job(
                    job_id, status="running", task_id=task_id),
                on_status=lambda status: self._update_job(
                    job_id, provider_status=status),
            )
            self._finish_result(job_id, result, client)
        except (VidFastAPIError, WebUIError, ValueError, FileNotFoundError) as exc:
            self._update_job(job_id, status="failed", error=str(exc))
        except Exception:
            self._update_job(job_id, status="failed", error="任务执行失败")
        finally:
            if cleanup_dir:
                warning = self._cleanup_upload_dir(cleanup_dir)
                if warning:
                    if self._update_job(
                            job_id, cleanup_warning=warning) is None:
                        self.history_warning = warning

    def _finish_result(self, job_id, result, client):
        if result.get("success") is not True or not result.get("video_url"):
            self._update_job(
                job_id, status="failed", task_id=result.get("task_id"),
                provider_status=result.get("status"),
                error=result.get("error") or "任务未返回成功结果",
                usage=result.get("usage"))
            return

        source_url = result["video_url"]
        public_source_url = public_http_url(source_url)
        self._update_job(
            job_id, status="downloading", task_id=result.get("task_id"),
            provider_status=result.get("status"), usage=result.get("usage"),
            source_url=source_url, error=None)
        record = self.jobs.get(job_id) or self.history.get(job_id) or {}
        save_name = sanitize_output_name(record.get("save_name"))
        self.output_root.mkdir(parents=True, exist_ok=True)
        filename = (
            f"{time.strftime('%Y%m%d-%H%M%S')}-{job_id}-{save_name}")
        try:
            saved_path = client.download_video(
                source_url, str(self.output_root / filename))
        except (VidFastAPIError, WebUIError, ValueError,
                FileNotFoundError, OSError) as exc:
            self._update_job(
                job_id, status="download_failed",
                source_url=public_source_url,
                error=f"视频已生成，但本地下载失败: {exc}")
            return
        except Exception:
            self._update_job(
                job_id, status="download_failed",
                source_url=public_source_url,
                error="视频已生成，但本地下载失败")
            return
        self._update_job(
            job_id, status="succeeded", error=None, saved_path=saved_path,
            source_url=public_source_url, media_url=f"/media/{job_id}")

    def _start_recovery(self, job_id):
        return self._start_worker(job_id, lambda: self._recover_job(job_id))

    def _recover_job(self, job_id):
        try:
            record = self.history.get(job_id)
            if not record:
                return
            client = self._new_client(
                record.get("base_url") or self.current_base_url())
            if record.get("source_url") and not record.get("task_id"):
                self._finish_result(job_id, {
                    "success": True, "model": record.get("model"),
                    "task_id": None, "status": record.get("provider_status"),
                    "video_url": record["source_url"],
                    "usage": record.get("usage"), "error": None,
                }, client)
                return
            if not record.get("task_id"):
                return
            while True:
                query = client.query_task(record["model"], record["task_id"])
                if client._is_terminal(record["model"], query):
                    result = client._finalize(
                        record["model"], record["task_id"], query)
                    self._finish_result(job_id, result, client)
                    return
                self._update_job(
                    job_id, status="running",
                    provider_status=client._status_of(record["model"], query))
                time.sleep(5)
        except (VidFastAPIError, WebUIError, ValueError, OSError) as exc:
            self._update_job(
                job_id, status="poll_error",
                error=f"恢复查询暂时失败: {exc}")
        except Exception:
            self._update_job(
                job_id, status="poll_error", error="恢复查询暂时失败")

    def resume_jobs(self):
        started = []
        for job_id in self.comfyui_service.resumable_jobs():
            if self._start_worker(
                    job_id, lambda job_id=job_id:
                    self.comfyui_service.execute(job_id)):
                started.append(job_id)
        for record in self.history.list():
            if self.comfyui_service.has_run(record["id"]):
                continue
            if (record.get("status") in ("running", "downloading")
                    and (record.get("task_id") or record.get("source_url"))):
                if self._start_recovery(record["id"]):
                    started.append(record["id"])
        return started

    def list_jobs(self):
        records = self.history.list()
        for record in records:
            if not record.get("base_url"):
                record["base_url"] = self.current_base_url()
                record["base_url_legacy"] = True
        return records

    def remove_job(self, job_id):
        removed = self.history.remove(job_id)
        if removed:
            self.jobs.remove(job_id)
        return removed

    def refresh_job(self, job_id):
        record = self.history.get(job_id)
        if record is None:
            raise WebUIError("not_found", "任务不存在", 404)
        if self.comfyui_service.has_run(job_id):
            self.history.update(job_id, status="running", error=None)
            self._start_worker(
                job_id, lambda: self.comfyui_service.execute(job_id))
            return self.public_job(job_id)
        if not (record.get("task_id") or record.get("source_url")):
            raise WebUIError("not_recoverable", "任务没有可恢复的平台任务 ID 或视频地址")
        self._update_job(job_id, status="running", error=None)
        self._start_recovery(job_id)
        return self.public_job(job_id)

    def public_job(self, job_id):
        record = self.history.get(job_id) or self.jobs.get(job_id)
        if record is None:
            raise WebUIError("not_found", "任务不存在", 404)
        public = self.history.public_record(job_id, record)
        if not public.get("base_url"):
            public["base_url"] = self.current_base_url()
            public["base_url_legacy"] = True
        return public


class _LocalHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_close(self):
        try:
            super().server_close()
        finally:
            application = getattr(self, "application", None)
            release = getattr(application, "release_instance_lock", None)
            if callable(release):
                release()


def _handler_for(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "VidFastWebUI/1.0"
        static_routes = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/style.css": ("style.css", "text/css; charset=utf-8"),
            "/app.js": ("app.js", "text/javascript; charset=utf-8"),
        }

        def log_message(self, _format, *_args):
            return

        def _host_allowed(self):
            raw = self.headers.get("Host", "")
            try:
                hostname = urlsplit(f"//{raw}").hostname
            except ValueError:
                hostname = None
            return hostname in app.allowed_hosts

        def _security_headers(self, canvas_style=False):
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            style_source = (
                "style-src 'self' 'unsafe-inline'" if canvas_style
                else "style-src 'self'")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' blob:; media-src 'self' blob:; "
                f"{style_source}; script-src 'self'; connect-src 'self'; "
                "frame-ancestors 'none'")

        def _send_bytes(self, status, body, content_type,
                        canvas_style=False, extra_headers=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            self._security_headers(canvas_style=canvas_style)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status, payload):
            body = json.dumps(
                payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self._send_bytes(status, body, "application/json; charset=utf-8")

        def _send_error(self, error):
            if not isinstance(error, WebUIError):
                error = WebUIError("server_error", "本地服务发生错误", 500)
            payload = {"code": error.code, "message": str(error)}
            payload.update(error.details)
            self._send_json(error.status, {"error": payload})

        def _send_file(self, path, content_type, cache_control=None):
            size = path.stat().st_size
            start, end = 0, max(size - 1, 0)
            response_status = 200
            range_header = self.headers.get("Range")
            if range_header:
                if "," in range_header:
                    raise WebUIError("invalid_range", "只支持单个字节范围", 416)
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
                if (not match or (not match.group(1) and not match.group(2))
                        or size == 0):
                    raise WebUIError("invalid_range", "Range 请求无效", 416)
                if match.group(1):
                    start = int(match.group(1))
                    end = int(match.group(2)) if match.group(2) else size - 1
                else:
                    suffix = int(match.group(2))
                    if suffix <= 0:
                        raise WebUIError("invalid_range", "Range 请求无效", 416)
                    start = max(size - suffix, 0)
                    end = size - 1
                if start < 0 or end < start or start >= size or end >= size:
                    raise WebUIError("invalid_range", "Range 超出文件范围", 416)
                response_status = 206

            length = 0 if size == 0 else end - start + 1
            self.send_response(response_status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if cache_control:
                self.send_header("Cache-Control", cache_control)
            if response_status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self._security_headers()
            self.end_headers()
            with path.open("rb") as source:
                source.seek(start)
                remaining = length
                while remaining:
                    chunk = source.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def _send_media(self, job_id):
            record = app.jobs.get(job_id)
            if not record or record.get("status") != "succeeded":
                raise WebUIError("not_found", "视频尚不可播放", 404)
            raw_path = record.get("saved_path")
            if not raw_path:
                raise WebUIError("not_found", "视频文件不存在", 404)
            path = Path(raw_path).resolve()
            output_root = app.output_root.resolve()
            try:
                path.relative_to(output_root)
            except ValueError:
                raise WebUIError("forbidden_media", "视频路径不受信任", 403)
            if not path.is_file():
                raise WebUIError("not_found", "视频文件不存在", 404)

            self._send_file(path, "video/mp4")

        def _send_canvas_asset(self, asset_id):
            path, mime_type = app.canvas_call(
                app.canvas_asset_store.resolve_content, asset_id)
            self._send_file(
                path, mime_type, cache_control="private, max-age=60")

        def _send_canvas_static(self, path):
            canvas_root = (app.web_root / "canvas").resolve()
            relative = "index.html" if path in {"/canvas", "/canvas/"} else (
                path[len("/canvas/"):])
            if not relative or "\\" in relative:
                raise WebUIError("not_found", "静态资源不存在", 404)
            candidate = (canvas_root / relative).resolve()
            try:
                candidate.relative_to(canvas_root)
            except ValueError as error:
                raise WebUIError(
                    "not_found", "静态资源不存在", 404) from error
            if not candidate.is_file():
                raise WebUIError("not_found", "静态资源不存在", 404)
            content_types = {
                ".html": "text/html; charset=utf-8",
                ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".svg": "image/svg+xml",
                ".png": "image/png",
                ".woff2": "font/woff2",
                ".map": "application/json; charset=utf-8",
            }
            content_type = content_types.get(candidate.suffix.lower())
            if content_type is None:
                raise WebUIError("not_found", "静态资源不存在", 404)
            self._send_bytes(
                200, candidate.read_bytes(), content_type, canvas_style=True)

        def _require_host(self):
            if not self._host_allowed():
                raise WebUIError("invalid_host", "请求 Host 不受信任", 403)

        def _require_session(self):
            value = self.headers.get("X-VidFast-Session", "")
            if not value or not secrets.compare_digest(value, app.session_token):
                raise WebUIError("invalid_session", "会话令牌无效", 403)

        def _read_json(self, maximum=64 * 1024):
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                raise WebUIError("length_required", "缺少 Content-Length", 411)
            try:
                length = int(raw_length)
            except ValueError:
                raise WebUIError("validation_error", "Content-Length 无效")
            if length < 0 or length > maximum:
                raise WebUIError("request_too_large", "请求体过大", 413)
            try:
                return _strict_json_loads(
                    self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                raise WebUIError("invalid_json", "JSON 请求格式错误")

        def _read_body(self, maximum=MAX_REQUEST_BYTES):
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                raise WebUIError("length_required", "缺少 Content-Length", 411)
            try:
                length = int(raw_length)
            except ValueError:
                raise WebUIError("validation_error", "Content-Length 无效")
            if length < 0 or length > maximum:
                raise WebUIError("request_too_large", "上传请求超过 512 MB", 413)
            return self.rfile.read(length)

        def _json_object(self, maximum=64 * 1024):
            payload = self._read_json(maximum=maximum)
            if not isinstance(payload, dict):
                raise WebUIError("validation_error", "请求必须是 JSON 对象")
            return payload

        def _handle_canvas_get(self, path, parsed):
            if path == "/api/canvas/bootstrap":
                supplied = self.headers.get("X-VidFast-Session", "")
                if supplied:
                    self._require_session()
                self._send_json(
                    200, app.canvas_bootstrap(include_private=bool(supplied)))
                return True
            match = re.fullmatch(
                r"/api/canvas/assets/([^/]+)/content", path)
            if match:
                self._send_canvas_asset(match.group(1))
                return True
            if not path.startswith("/api/canvas/"):
                return False
            self._require_session()
            parameters = parse_qs(parsed.query, keep_blank_values=True)
            if path == "/api/canvas/projects":
                if set(parameters) - {"deleted"}:
                    raise WebUIError("validation_error", "项目列表查询参数无效")
                deleted = parameters.get("deleted", ["false"])
                if len(deleted) != 1:
                    raise WebUIError("validation_error", "项目列表查询参数重复")
                self._send_json(200, {
                    "projects": app.canvas_call(
                        app.canvas_store.list_projects,
                        deleted[0].lower() in {"1", "true"})})
                return True
            if path == "/api/canvas/canvases":
                unexpected = set(parameters) - {"project_id", "deleted"}
                if unexpected:
                    raise WebUIError("validation_error", "画布列表查询参数无效")
                project_id = parameters.get("project_id", [None])
                deleted = parameters.get("deleted", ["false"])
                if len(project_id) != 1 or len(deleted) != 1:
                    raise WebUIError("validation_error", "画布列表查询参数重复")
                self._send_json(200, {"canvases": app.canvas_call(
                    app.canvas_store.list_canvases,
                    project_id[0] or None,
                    deleted[0].lower() in {"1", "true"})})
                return True
            if path == "/api/canvas/assets":
                unexpected = set(parameters) - {"project_id", "deleted"}
                if unexpected:
                    raise WebUIError("validation_error", "素材列表查询参数无效")
                project_id = parameters.get("project_id", [None])
                deleted = parameters.get("deleted", ["false"])
                if len(project_id) != 1 or len(deleted) != 1:
                    raise WebUIError("validation_error", "素材列表查询参数重复")
                self._send_json(200, {"assets": app.canvas_call(
                    app.canvas_asset_store.list,
                    project_id[0] or None,
                    deleted[0].lower() in {"1", "true"})})
                return True
            if path == "/api/canvas/codex/requests":
                unexpected = set(parameters) - {"canvas_id", "status"}
                if unexpected:
                    raise WebUIError("validation_error", "Codex 待办查询参数无效")
                canvas_id = parameters.get("canvas_id", [None])
                status = parameters.get("status", [None])
                if len(canvas_id) != 1 or len(status) != 1:
                    raise WebUIError("validation_error", "Codex 待办查询参数重复")
                self._send_json(200, {"requests": app.canvas_call(
                    app.codex_mailbox.list_requests,
                    canvas_id[0] or None, status[0] or None)})
                return True
            if path == "/api/canvas/codex/unattached":
                if set(parameters) - {"canvas_id"}:
                    raise WebUIError("validation_error", "未挂接结果查询参数无效")
                canvas_id = parameters.get("canvas_id", [None])
                if len(canvas_id) != 1:
                    raise WebUIError("validation_error", "未挂接结果查询参数重复")
                self._send_json(200, {"results": app.canvas_call(
                    app.codex_mailbox.list_unattached, canvas_id[0] or None)})
                return True
            if path == "/api/canvas/comfyui/workflows":
                if parameters:
                    raise WebUIError("validation_error", "工作流列表不接受查询参数")
                self._send_json(200, {"workflows": app.canvas_call(
                    app.comfyui_service.list_workflows)})
                return True
            if path == "/api/canvas/comfyui/config":
                if parameters:
                    raise WebUIError("validation_error", "ComfyUI 配置不接受查询参数")
                self._send_json(200, app.canvas_call(
                    app.comfyui_service.get_config))
                return True
            match = re.fullmatch(
                r"/api/canvas/codex/requests/([^/]+)/([^/]+)", path)
            if match:
                self._send_json(200, app.canvas_call(
                    app.codex_mailbox.get_request,
                    match.group(1), match.group(2)))
                return True
            match = re.fullmatch(
                r"/api/canvas/canvases/([^/]+)/pending-results", path)
            if match:
                self._send_json(200, {"results": app.canvas_call(
                    app.canvas_service.pending_results,
                    match.group(1), app.list_jobs())})
                return True
            match = re.fullmatch(r"/api/canvas/canvases/([^/]+)", path)
            if match:
                self._send_json(200, app.canvas_call(
                    app.canvas_store.get_canvas, match.group(1)))
                return True
            return False

        def _handle_canvas_post(self, path):
            if not path.startswith("/api/canvas/"):
                return False
            if path == "/api/canvas/projects":
                payload = self._json_object()
                self._send_json(201, app.canvas_call(
                    app.canvas_store.create_project, payload.get("name")))
                return True
            if path == "/api/canvas/canvases":
                payload = self._json_object()
                unexpected = set(payload) - {"project_id", "title", "kind"}
                if unexpected or not {"project_id", "title"}.issubset(payload):
                    raise WebUIError(
                        "validation_error", "创建画布请求字段无效")
                self._send_json(201, app.canvas_call(
                    app.canvas_store.create_canvas,
                    payload["project_id"], payload["title"],
                    payload.get("kind", "classic")))
                return True
            if path == "/api/canvas/assets":
                body = self._read_body(maximum=MAX_CANVAS_UPLOAD_BYTES)
                project_id, uploaded = app.parse_canvas_asset_upload(
                    self.headers.get("Content-Type", ""), body)
                item = app.canvas_call(
                    app.canvas_asset_store.import_bytes,
                    project_id, uploaded["filename"],
                    uploaded["content_type"], uploaded["data"])
                self._send_json(201, item)
                return True
            if path == "/api/canvas/codex/requests":
                payload = self._json_object(maximum=4 * 1024 * 1024)
                if set(payload) - {
                        "canvas_id", "node_ids", "mode", "base_revision",
                        "composer"} or not {
                        "canvas_id", "node_ids", "mode", "base_revision"
                        }.issubset(payload):
                    raise WebUIError("validation_error", "创建 Codex 待办字段无效")
                self._send_json(201, app.canvas_call(
                    app.codex_mailbox.create_request,
                    payload["canvas_id"], payload["node_ids"], payload["mode"],
                    payload["base_revision"], payload.get("composer")))
                return True
            if path == "/api/canvas/comfyui/workflows":
                payload = self._json_object(maximum=4 * 1024 * 1024)
                if payload.get("schema_version") == 1:
                    result = app.canvas_call(
                        app.comfyui_service.register_workflow, payload)
                elif set(payload) == {"id", "name", "prompt"}:
                    result = app.canvas_call(
                        app.comfyui_service.import_prompt,
                        payload["id"], payload["name"], payload["prompt"])
                else:
                    raise WebUIError(
                        "validation_error", "工作流导入请求字段无效")
                self._send_json(201, result)
                return True
            if path == "/api/canvas/workflows/export":
                payload = self._json_object(maximum=4 * 1024 * 1024)
                if set(payload) != {"project_id", "workflow"}:
                    raise WebUIError("validation_error", "工作流导出字段无效")
                archive = app.canvas_call(
                    app.workflow_packages.export_zip,
                    payload["project_id"], payload["workflow"])
                self._send_bytes(
                    200, archive, "application/zip",
                    extra_headers={
                        "Content-Disposition": 'attachment; filename="workflow.vidfast.zip"',
                    })
                return True
            if path == "/api/canvas/workflows/import":
                body = self._read_body(maximum=MAX_PACKAGE_BYTES + 1024 * 1024)
                project_id, uploaded = app.parse_canvas_asset_upload(
                    self.headers.get("Content-Type", ""), body)
                workflow = app.canvas_call(
                    app.workflow_packages.import_zip,
                    project_id, uploaded["data"])
                self._send_json(201, workflow)
                return True
            match = re.fullmatch(
                r"/api/canvas/codex/requests/([^/]+)/([^/]+)/(claim|cancel|fail|publish)",
                path)
            if match:
                canvas_id, run_id, action = match.groups()
                if action == "fail":
                    payload = self._json_object()
                    if set(payload) != {"error"}:
                        raise WebUIError("validation_error", "失败待办字段无效")
                    result = app.canvas_call(
                        app.codex_mailbox.fail_request,
                        canvas_id, run_id, payload["error"])
                else:
                    payload = self._json_object()
                    if payload:
                        raise WebUIError("validation_error", "待办操作不接受字段")
                    method = {
                        "claim": app.codex_mailbox.claim_request,
                        "cancel": app.codex_mailbox.cancel_request,
                        "publish": app.codex_mailbox.publish_delivery,
                    }[action]
                    result = app.canvas_call(method, canvas_id, run_id)
                self._send_json(200, result)
                return True
            if path == "/api/canvas/runs/prepare":
                payload = self._json_object()
                if set(payload) != {"canvas_id", "node_id"}:
                    raise WebUIError(
                        "validation_error", "预检请求字段无效")
                self._send_json(200, app.canvas_call(
                    app.prepare_canvas_run,
                    payload["canvas_id"], payload["node_id"],
                    app.session_token))
                return True
            if path == "/api/canvas/runs/submit":
                payload = self._json_object(maximum=256 * 1024)
                if set(payload) != {"token", "snapshot"}:
                    raise WebUIError(
                        "validation_error", "提交请求字段无效")
                self._send_json(202, app.submit_canvas_run(
                    payload["token"], payload["snapshot"],
                    app.session_token))
                return True
            if path == "/api/canvas/llm/run":
                payload = self._json_object(maximum=128 * 1024)
                if set(payload) - {"canvas_id", "node_id"} or "canvas_id" not in payload:
                    raise WebUIError("validation_error", "原生 LLM 运行字段无效")
                self._send_json(200, app.canvas_call(
                    app.native_llm_service.run,
                    payload["canvas_id"], payload.get("node_id")))
                return True
            match = re.fullmatch(
                r"/api/canvas/projects/([^/]+)/(trash|restore)", path)
            if match:
                if (match.group(2) == "trash" and
                        app.canvas_call(
                            app.canvas_asset_store.list, match.group(1), False)):
                    raise WebUIError(
                        "project_not_empty",
                        "项目仍包含活动素材，不能移入回收站", 409)
                method = (app.canvas_store.trash_project
                          if match.group(2) == "trash"
                          else app.canvas_store.restore_project)
                self._send_json(200, app.canvas_call(method, match.group(1)))
                return True
            match = re.fullmatch(
                r"/api/canvas/canvases/([^/]+)/(trash|restore)", path)
            if match:
                method = (app.canvas_store.trash_canvas
                          if match.group(2) == "trash"
                          else app.canvas_store.restore_canvas)
                self._send_json(200, app.canvas_call(method, match.group(1)))
                return True
            match = re.fullmatch(
                r"/api/canvas/canvases/([^/]+)/duplicate", path)
            if match:
                payload = self._json_object()
                unexpected = set(payload) - {"title"}
                if unexpected:
                    raise WebUIError("validation_error", "复制请求字段无效")
                self._send_json(201, app.canvas_call(
                    app.canvas_store.duplicate_canvas,
                    match.group(1), payload.get("title")))
                return True
            match = re.fullmatch(
                r"/api/canvas/canvases/([^/]+)/(rename|move)", path)
            if match:
                payload = self._json_object()
                if match.group(2) == "rename":
                    if set(payload) != {"base_revision", "title"}:
                        raise WebUIError(
                            "validation_error", "重命名画布请求字段无效")
                    method = app.canvas_store.rename_canvas
                    arguments = (
                        match.group(1), payload["base_revision"], payload["title"])
                else:
                    if set(payload) != {"base_revision", "project_id"}:
                        raise WebUIError(
                            "validation_error", "移动画布请求字段无效")
                    method = app.canvas_store.move_canvas
                    arguments = (
                        match.group(1), payload["base_revision"],
                        payload["project_id"])
                self._send_json(200, app.canvas_call(method, *arguments))
                return True
            match = re.fullmatch(
                r"/api/canvas/canvases/([^/]+)/patch", path)
            if match:
                payload = self._json_object(maximum=4 * 1024 * 1024)
                if set(payload) != {
                        "base_revision", "operations", "idempotency_key"}:
                    raise WebUIError(
                        "validation_error", "画布补丁请求字段无效")
                self._send_json(200, app.canvas_call(
                    app.canvas_graph_service.apply,
                    match.group(1), payload["base_revision"],
                    payload["operations"], payload["idempotency_key"]))
                return True
            match = re.fullmatch(
                r"/api/canvas/assets/([^/]+)/(trash|restore)", path)
            if match:
                method = (app.canvas_asset_store.trash
                          if match.group(2) == "trash"
                          else app.canvas_asset_store.restore)
                self._send_json(200, app.canvas_call(method, match.group(1)))
                return True
            match = re.fullmatch(
                r"/api/canvas/assets/([^/]+)/(rename|move)", path)
            if match:
                payload = self._json_object()
                field = "display_name" if match.group(2) == "rename" else "project_id"
                if set(payload) != {field}:
                    raise WebUIError(
                        "validation_error", "素材更新请求字段无效")
                method = (app.canvas_asset_store.rename
                          if match.group(2) == "rename"
                          else app.canvas_asset_store.move)
                self._send_json(200, app.canvas_call(
                    method, match.group(1), payload[field]))
                return True
            match = re.fullmatch(
                r"/api/canvas/canvases/([^/]+)/results", path)
            if match:
                payload = self._json_object()
                unexpected = set(payload) - {
                    "base_revision", "run_id", "position"}
                if unexpected or not {"base_revision", "run_id"}.issubset(payload):
                    raise WebUIError("validation_error", "结果补建请求字段无效")
                self._send_json(200, app.canvas_call(
                    app.canvas_service.mark_result_added,
                    match.group(1), payload["base_revision"],
                    payload["run_id"], app.list_jobs(),
                    payload.get("position")))
                return True
            return False

        def _handle_canvas_put(self, path):
            if not path.startswith("/api/canvas/"):
                return False
            if path == "/api/canvas/comfyui/config":
                payload = self._json_object()
                if set(payload) != {"base_urls"}:
                    raise WebUIError("validation_error", "ComfyUI 配置字段无效")
                self._send_json(200, app.canvas_call(
                    app.comfyui_service.configure, payload["base_urls"]))
                return True
            if path == "/api/canvas/llm/config":
                payload = self._json_object(maximum=128 * 1024)
                self._send_json(200, app.canvas_call(
                    app.native_llm_service.configure, payload))
                return True
            match = re.fullmatch(r"/api/canvas/projects/([^/]+)", path)
            if match:
                payload = self._json_object()
                if set(payload) != {"name"}:
                    raise WebUIError("validation_error", "项目更新字段无效")
                self._send_json(200, app.canvas_call(
                    app.canvas_store.rename_project,
                    match.group(1), payload["name"]))
                return True
            match = re.fullmatch(r"/api/canvas/canvases/([^/]+)", path)
            if match:
                payload = self._json_object(maximum=4 * 1024 * 1024)
                if set(payload) != {"base_revision", "document"}:
                    raise WebUIError("validation_error", "画布保存字段无效")
                self._send_json(200, app.canvas_call(
                    app.canvas_store.save_canvas,
                    match.group(1), payload["base_revision"],
                    payload["document"]))
                return True
            return False

        def _handle_canvas_delete(self, path):
            if not path.startswith("/api/canvas/"):
                return False
            project_match = re.fullmatch(
                r"/api/canvas/projects/([^/]+)", path)
            if project_match and (
                    app.canvas_call(
                        app.canvas_asset_store.list,
                        project_match.group(1), False) or
                    app.canvas_call(
                        app.canvas_asset_store.list,
                        project_match.group(1), True)):
                raise WebUIError(
                    "project_not_empty",
                    "项目仍包含素材，不能永久删除", 409)
            routes = (
                (r"/api/canvas/projects/([^/]+)",
                 app.canvas_store.purge_project),
                (r"/api/canvas/canvases/([^/]+)",
                 app.canvas_store.purge_canvas),
                (r"/api/canvas/assets/([^/]+)",
                 app.canvas_asset_store.purge),
            )
            for pattern, method in routes:
                match = re.fullmatch(pattern, path)
                if match:
                    app.canvas_call(method, match.group(1))
                    self._send_bytes(
                        204, b"", "application/json; charset=utf-8")
                    return True
            return False

        def do_GET(self):
            try:
                self._require_host()
                parsed = urlsplit(self.path)
                path = parsed.path
                if self._handle_canvas_get(path, parsed):
                    return
                if path == "/canvas" or path.startswith("/canvas/"):
                    self._send_canvas_static(path)
                    return
                if path == "/api/probe":
                    self._require_session()
                    self._send_json(200, app.probe_state())
                    return
                if path == "/api/bootstrap":
                    self._send_json(200, app.bootstrap())
                    return
                if path == "/api/jobs":
                    self._send_json(200, {
                        "jobs": app.list_jobs(),
                        "warning": app.history_warning,
                    })
                    return
                if path.startswith("/api/jobs/"):
                    job_id = path[len("/api/jobs/"):]
                    if not job_id or "/" in job_id:
                        raise WebUIError("not_found", "任务不存在", 404)
                    self._send_json(200, app.public_job(job_id))
                    return
                if path.startswith("/media/"):
                    job_id = path[len("/media/"):]
                    if not job_id or "/" in job_id:
                        raise WebUIError("not_found", "视频不存在", 404)
                    self._send_media(job_id)
                    return
                if path == "/favicon.ico":
                    self._send_bytes(204, b"", "image/x-icon")
                    return
                route = self.static_routes.get(path)
                if route:
                    filename, content_type = route
                    file_path = app.web_root / filename
                    if not file_path.is_file():
                        raise WebUIError("not_found", "静态资源不存在", 404)
                    self._send_bytes(200, file_path.read_bytes(), content_type)
                    return
                raise WebUIError("not_found", "页面不存在", 404)
            except Exception as exc:
                self._send_error(exc)

        def do_POST(self):
            try:
                self._require_host()
                self._require_session()
                path = urlsplit(self.path).path
                if self._handle_canvas_post(path):
                    return
                if path == "/api/config":
                    payload = self._read_json()
                    if not isinstance(payload, dict):
                        raise WebUIError("validation_error", "配置必须是 JSON 对象")
                    result = app.save_config(
                        payload.get("base_url"), payload.get("api_key"))
                    self._send_json(200, result)
                    return
                if path == "/api/key":
                    payload = self._read_json()
                    app.save_key(payload.get("api_key") if isinstance(payload, dict) else None)
                    self._send_json(200, {"configured": True})
                    return
                if path == "/api/probe":
                    payload = self._read_json()
                    self._send_json(202, app.start_probe(payload))
                    return
                if path == "/api/preflight":
                    body = self._read_body()
                    self._send_json(
                        200,
                        app.preflight_job(
                            self.headers.get("Content-Type", ""), body))
                    return
                if path == "/api/jobs":
                    body = self._read_body()
                    job_id = app.create_job(self.headers.get("Content-Type", ""), body)
                    self._send_json(202, {"job_id": job_id, "status": "queued"})
                    return
                match = re.fullmatch(r"/api/jobs/([^/]+)/refresh", path)
                if match:
                    result = app.refresh_job(match.group(1))
                    result["job_id"] = match.group(1)
                    self._send_json(202, result)
                    return
                raise WebUIError("not_found", "接口不存在", 404)
            except Exception as exc:
                self._send_error(exc)

        def do_PUT(self):
            try:
                self._require_host()
                self._require_session()
                path = urlsplit(self.path).path
                if self._handle_canvas_put(path):
                    return
                raise WebUIError("not_found", "接口不存在", 404)
            except Exception as exc:
                self._send_error(exc)

        def do_DELETE(self):
            try:
                self._require_host()
                self._require_session()
                parsed = urlsplit(self.path)
                path = parsed.path
                if self._handle_canvas_delete(path):
                    return
                if path == "/api/probe":
                    self._send_json(200, app.cancel_probe())
                    return
                if path == "/api/capabilities":
                    parameters = parse_qs(parsed.query, keep_blank_values=True)
                    models = parameters.get("model")
                    if set(parameters) != {"model"} or not models or len(models) != 1:
                        raise WebUIError(
                            "validation_error", "能力缓存请求必须包含一个 model 参数")
                    self._send_json(200, app.clear_capability(models[0]))
                    return
                match = re.fullmatch(r"/api/jobs/([^/]+)", path)
                if not match:
                    raise WebUIError("not_found", "接口不存在", 404)
                if not app.remove_job(match.group(1)):
                    raise WebUIError("not_found", "任务不存在", 404)
                self._send_bytes(204, b"", "application/json; charset=utf-8")
            except Exception as exc:
                self._send_error(exc)

    return Handler


def create_server(host, port, app=None):
    """创建但不启动 WebUI HTTP 服务器。"""
    host = _validate_bind_host(host)
    application = app or WebUIApp()
    application.allowed_hosts.add(str(host).lower())
    acquire = getattr(application, "acquire_instance_lock", None)
    if callable(acquire):
        acquire()
    try:
        server = _LocalHTTPServer((host, int(port)), _handler_for(application))
    except Exception:
        release = getattr(application, "release_instance_lock", None)
        if callable(release):
            release()
        raise
    server.application = application
    return server


def _build_parser():
    parser = argparse.ArgumentParser(
        description="启动视频生成本地 WebUI（默认仅本机可访问）")
    parser.add_argument(
        "--host", default="127.0.0.1",
        help="监听地址，默认 127.0.0.1")
    parser.add_argument(
        "--port", type=int, default=8765,
        help="监听端口，默认 8765；0 表示自动选择空闲端口")
    parser.add_argument(
        "--no-browser", action="store_true",
        help="启动后不自动打开浏览器")
    parser.add_argument(
        "--base-url", default=None,
        help="API Base URL；默认读取环境变量、本机设置或内置地址")
    return parser


def _validate_bind_host(host):
    """WebUI 只允许绑定本机回环地址。"""
    value = str(host or "").strip()
    if not value:
        raise WebUIError("invalid_bind", "监听地址不能为空")
    is_loopback = value.lower() == "localhost"
    try:
        is_loopback = is_loopback or ipaddress.ip_address(value).is_loopback
    except ValueError:
        pass
    if not is_loopback:
        raise WebUIError(
            "remote_bind_denied",
            "WebUI 仅允许本机回环地址（127.0.0.1、localhost 或 ::1）")
    return value


def _server_url(server, requested_host):
    """根据实际绑定端口构造浏览器可打开的 URL。"""
    port = int(server.server_address[1])
    host = str(requested_host)
    if host == "0.0.0.0":
        host = "127.0.0.1"
    elif host in ("::", "0:0:0:0:0:0:0:0"):
        host = "::1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}/"


def run_server(args, server_factory=create_server,
               browser_open=webbrowser.open, printer=print,
               app_factory=WebUIApp):
    """启动服务器，便于命令行入口和离线测试复用。"""
    host = _validate_bind_host(args.host)
    if not 0 <= int(args.port) <= 65535:
        raise WebUIError("invalid_port", "端口必须在 0–65535 之间")
    try:
        factory_signature = inspect.signature(server_factory)
        accepts_app = (len(factory_signature.parameters) >= 3 or any(
            item.kind == inspect.Parameter.VAR_POSITIONAL
            for item in factory_signature.parameters.values()))
    except (TypeError, ValueError):
        accepts_app = True
    if accepts_app:
        application = app_factory(base_url=args.base_url)
        server = server_factory(host, int(args.port), application)
    else:
        server = server_factory(host, int(args.port))
    application = getattr(server, "application", None)
    if application is not None:
        application.resume_jobs()
    url = _server_url(server, host)
    printer(f"视频工作台已启动：{url}\n按 Ctrl+C 停止。")
    if not args.no_browser:
        browser_open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        printer("\n本地 WebUI 已停止。")
    finally:
        server.server_close()
    return 0


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return run_server(args)
    except WebUIError as exc:
        parser.error(str(exc))
    except OSError as exc:
        parser.error(f"无法启动本地服务: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
