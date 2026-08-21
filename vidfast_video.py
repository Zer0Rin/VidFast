#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VidFast Seedance 2.0 / MiniMax H3 视频生成客户端。

纯 Python 标准库实现，无需 ComfyUI。首次运行 ``configure`` 保存 API Key，
之后无参数运行进入交互向导；完整命令和 Python API 参见同目录 README.md。
"""

import argparse
import getpass
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from vidfast_adapters import AdapterError, H3Adapter, build_adapter
from vidfast_media import cleanup_task_workspace, prepare_media_assets
from vidfast_registry import DEFAULT_REGISTRY
from vidfast_safety import validated_http_url

__all__ = [
    "VidFastVideoClient", "VidFastAPIError", "generate_video",
    "load_keychain_api_key", "save_keychain_api_key", "download_video_url",
]

DEFAULT_BASE_URL = "https://cephalon.cloud/user-center/v1/model/video"
API_KEY_ENV = "VIDFAST_API_KEY"
KEYCHAIN_SERVICE = "vidfast-video-client"

SEEDANCE_MODEL = "seedance-2.0"
H3_MODEL = "minimax-h3"
SUPPORTED_MODELS = DEFAULT_REGISTRY.supported_ids


def _model_parameter(model_id, name):
    return next(parameter for parameter in DEFAULT_REGISTRY.get(model_id)["parameters"]
                if parameter["name"] == name)


def _asset_extensions(kind, registry=DEFAULT_REGISTRY):
    extensions = set()
    for model_id in registry.supported_ids:
        extensions.update(registry.get(model_id)["assets"][kind]["extensions"])
    return extensions


def _compat_file_limits(model_id):
    return {
        kind.title(): DEFAULT_REGISTRY.file_rule(model_id, kind)["transport"].get("hard_bytes")
        for kind in ("image", "video", "audio")
    }


IMAGE_EXTS = _asset_extensions("image")
AUDIO_EXTS = _asset_extensions("audio")
VIDEO_EXTS = _asset_extensions("video")

SEEDANCE_RESOLUTIONS = tuple(_model_parameter(SEEDANCE_MODEL, "resolution")["options"])
SEEDANCE_RATIOS = tuple(_model_parameter(SEEDANCE_MODEL, "aspect_ratio")["options"])
H3_RESOLUTIONS = tuple(_model_parameter(H3_MODEL, "resolution")["options"])
H3_RATIOS = tuple(_model_parameter(H3_MODEL, "aspect_ratio")["options"])

MAX_REFERENCE_IMAGES = max(
    DEFAULT_REGISTRY.get(model_id)["assets"]["image"]["max_count"]
    for model_id in SUPPORTED_MODELS)
MAX_REFERENCE_VIDEOS = max(
    DEFAULT_REGISTRY.get(model_id)["assets"]["video"]["max_count"]
    for model_id in SUPPORTED_MODELS)
MAX_REFERENCE_AUDIOS = max(
    DEFAULT_REGISTRY.get(model_id)["assets"]["audio"]["max_count"]
    for model_id in SUPPORTED_MODELS)
H3_MAX_REFERENCE_INPUTS = DEFAULT_REGISTRY.get(H3_MODEL)["modes"]["mixed_reference_max"]
MIB = 1024 * 1024
H3_FILE_LIMITS = _compat_file_limits(H3_MODEL)
SEEDANCE_FILE_LIMITS = _compat_file_limits(SEEDANCE_MODEL)

_AUTHORIZATION_CREDENTIAL_RE = re.compile(r"""
    (?P<prefix>
        (?<![\w-])
        (?P<key_quote>["']?) authorization (?P=key_quote)
        \s* [:=] \s*
    )
    (?P<value_quote>["']?)
    (?P<scheme>bearer\s+)
    (?P<token_quote>["']?)
    (?P<secret>[^\s"'`,;}\]]+)
    (?P=token_quote)
    (?P=value_quote)
""", re.IGNORECASE | re.VERBOSE)

_API_CREDENTIAL_RE = re.compile(r"""
    (?P<prefix>
        (?<![\w-])
        (?P<key_quote>["']?) (?:api[_-]?key|key) (?P=key_quote)
        \s* [:=] \s*
    )
    (?P<value_quote>["']?)
    (?P<secret>[^\s"'`,;}\]]+)
    (?P=value_quote)
""", re.IGNORECASE | re.VERBOSE)


def _redact_authorization(match):
    value_quote = match.group("value_quote")
    token_quote = match.group("token_quote")
    return (match.group("prefix") + value_quote + match.group("scheme") +
            token_quote + "[已隐藏]" + token_quote + value_quote)


def _redact_api_credential(match):
    value_quote = match.group("value_quote")
    return match.group("prefix") + value_quote + "[已隐藏]" + value_quote


class VidFastAPIError(Exception):
    """VidFast API 调用错误。"""

    def __init__(self, message, *, http_status=None, provider_code=None,
                 provider_message=None, field_location=()):
        super().__init__(message)
        self.http_status = http_status
        self.provider_code = provider_code
        self.provider_message = provider_message
        self.field_location = tuple(field_location or ())
        # Read-only compatibility aliases for callers that use shorter names.
        self.status = http_status
        self.code = provider_code
        self.message = provider_message


def load_keychain_api_key():
    """从当前 macOS 用户钥匙串读取 API Key；不可用或未配置时返回 None。"""
    if sys.platform != "darwin":
        return None
    command = [
        "security", "find-generic-password", "-w",
        "-a", getpass.getuser(), "-s", KEYCHAIN_SERVICE,
    ]
    try:
        completed = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, check=False)
    except (FileNotFoundError, OSError):
        return None
    if completed.returncode != 0:
        return None
    value = completed.stdout.strip()
    return value or None


def save_keychain_api_key(api_key):
    """把 API Key 保存到当前 macOS 用户钥匙串。"""
    value = str(api_key).strip()
    if not value:
        raise ValueError("API Key 不能为空")
    if sys.platform != "darwin":
        raise VidFastAPIError("钥匙串配置仅支持 macOS，请改用 VIDFAST_API_KEY")
    command = [
        "security", "add-generic-password", "-U",
        "-a", getpass.getuser(), "-s", KEYCHAIN_SERVICE, "-w", value,
    ]
    try:
        completed = subprocess.run(
            command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=False)
    except (FileNotFoundError, OSError) as exc:
        raise VidFastAPIError("无法调用 macOS 钥匙串工具") from exc
    if completed.returncode != 0:
        raise VidFastAPIError("API Key 保存到 macOS 钥匙串失败")


# --------------------------------------------------------------------------- #
# 通用小工具
# --------------------------------------------------------------------------- #

def _is_url(s):
    return validated_http_url(s) is not None


def _validate_choice(value, choices, name):
    if value not in choices:
        raise ValueError(f"{name} 不支持 {value!r}，可选: {', '.join(choices)}")


def _validate_count(values, maximum, label):
    if len(values) > maximum:
        raise ValueError(f"{label}最多 {maximum} 个，当前 {len(values)} 个")


def _infer_asset_type(path_or_url, registry=DEFAULT_REGISTRY):
    """根据文件名/URL 后缀推断素材类型（Image / Audio / Video）。"""
    ext = Path(path_or_url.split("?", 1)[0]).suffix.lower()
    if ext in _asset_extensions("image", registry):
        return "Image"
    if ext in _asset_extensions("audio", registry):
        return "Audio"
    if ext in _asset_extensions("video", registry):
        return "Video"
    raise ValueError(f"无法识别素材类型（不支持的后缀 {ext!r}）: {path_or_url}")


def _file_part(path):
    """把本地文件读成 multipart 文件分片: (filename, bytes, content_type)。"""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"本地素材不存在: {p}")
    ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    safe_name = p.name.replace("\r", "_").replace("\n", "_").replace('"', "_")
    return (safe_name, p.read_bytes(), ctype)


def _validate_local_file(path_or_url, expected_type, max_bytes=None,
                         allowed_extensions=None, registry=DEFAULT_REGISTRY):
    """在联网前校验本地素材的存在性、类型和模型文件大小上限。"""
    if _is_url(path_or_url):
        return
    p = Path(path_or_url)
    if not p.is_file():
        raise FileNotFoundError(f"本地素材不存在: {p}")
    extension = p.suffix.lower()
    if allowed_extensions is not None and extension not in allowed_extensions:
        raise ValueError(
            f"素材扩展名不受当前模型支持：{p}（{extension or '无扩展名'}）")
    actual_type = _infer_asset_type(str(p), registry)
    if actual_type != expected_type:
        raise ValueError(
            f"素材类型不匹配：{p} 是 {actual_type}，此处需要 {expected_type}")
    if max_bytes is not None and p.stat().st_size > max_bytes:
        raise ValueError(
            f"素材文件过大：{p}（上限 {max_bytes // MIB} MB）")


def _build_multipart(parts):
    """构造 multipart/form-data 请求体。

    parts 中每个元素为:
      ("字段名", "字符串值", "Content-Type")             -> 带类型的文本分片
      ("字段名", "字符串值")                            -> 纯文本分片
      ("字段名", ("文件名", bytes, "Content-Type"))      -> 文件分片
    返回 (body_bytes, content_type_header)。
    """
    boundary = "----VidFastFormBoundary" + uuid.uuid4().hex
    chunks = []
    for part in parts:
        name = part[0]
        payload = part[1]
        if isinstance(payload, tuple):
            filename, data, ctype = payload
            chunks.append(
                (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                 f'filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n').encode("utf-8"))
            chunks.append(data)
            chunks.append(b"\r\n")
        elif len(part) >= 3 and isinstance(payload, str):
            value, ctype = payload, part[2]
            chunks.append(
                (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n'
                 f"Content-Type: {ctype}\r\n\r\n").encode("utf-8"))
            chunks.append(value.encode("utf-8"))
            chunks.append(b"\r\n")
        else:
            chunks.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
            chunks.append(str(payload).encode("utf-8"))
            chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


# --------------------------------------------------------------------------- #
# 客户端
# --------------------------------------------------------------------------- #

class VidFastVideoClient:
    """VidFast 视频生成客户端。

    :param api_key: VidFast API Key；缺省时依次读取环境变量和 macOS 钥匙串
    :param base_url: 服务地址，一般不需要改
    """

    def __init__(self, api_key=None, base_url=None, registry=DEFAULT_REGISTRY,
                 media_work_root=None, media_batch_preparer=None):
        self.api_key = api_key or os.environ.get(API_KEY_ENV)
        if not self.api_key:
            self.api_key = load_keychain_api_key()
        if not self.api_key:
            raise VidFastAPIError(
                "缺少 API Key：请先运行 python3 vidfast_video.py configure，"
                f"或设置环境变量 {API_KEY_ENV}")
        self.base_url = (base_url or os.environ.get("VIDFAST_BASE_URL")
                         or DEFAULT_BASE_URL).rstrip("/")
        self.registry = registry
        self.media_work_root = (Path(media_work_root)
                                if media_work_root is not None else None)
        self.media_batch_preparer = (
            media_batch_preparer or prepare_media_assets)
        self._adapters = {}
        self._asset_group_ids = {}   # model -> 素材组 id（懒创建并缓存）

    # ------------------------- 底层 HTTP ------------------------- #

    @classmethod
    def _error_value(cls, value, depth=0):
        """把常见错误结构压缩成有限、可展示的消息。"""
        if depth > 3:
            return ""
        if isinstance(value, str):
            text = value.strip()
            text = re.sub(
                r"(https?://[^\s?]+)\?[^\s;]+", r"\1?[已隐藏]", text)
            text = _AUTHORIZATION_CREDENTIAL_RE.sub(
                _redact_authorization, text)
            text = _API_CREDENTIAL_RE.sub(_redact_api_credential, text)
            return text
        if isinstance(value, list):
            parts = [cls._error_value(item, depth + 1) for item in value[:5]]
            return "; ".join(part for part in parts if part)
        if isinstance(value, dict):
            location = value.get("loc")
            message = (value.get("message") or value.get("Message") or
                       value.get("msg") or value.get("detail"))
            rendered = cls._error_value(message, depth + 1)
            if isinstance(location, list) and rendered:
                return f"{'.'.join(str(item) for item in location)}: {rendered}"
            if rendered:
                return rendered
            for key in ("error", "Error", "errors"):
                rendered = cls._error_value(value.get(key), depth + 1)
                if rendered:
                    return rendered
        return ""

    @classmethod
    def _extract_error(cls, data):
        """从响应 JSON 中尽力提取错误信息。"""
        if isinstance(data, dict):
            resp = data.get("Response")
            if isinstance(resp, dict):
                err = resp.get("Error")
                if isinstance(err, dict):
                    raw_code = err.get("Code") or ""
                    raw_message = err.get("Message") or ""
                    code = cls._error_value(str(raw_code))
                    msg = cls._error_value(str(raw_message))
                    return f"{code} {msg}".strip()
            for key in ("message", "msg", "error_message", "ErrorMessage",
                        "error", "detail", "errors"):
                v = data.get(key)
                rendered = cls._error_value(v)
                if rendered:
                    return rendered
        return ""

    @classmethod
    def _provider_error_details(cls, data):
        """Return sanitized structured error metadata without the raw body."""
        if not isinstance(data, dict):
            return {
                "provider_code": None,
                "provider_message": None,
                "field_location": (),
            }

        candidates = []
        response = data.get("Response")
        if isinstance(response, dict) and isinstance(response.get("Error"), dict):
            candidates.append(response["Error"])
        for key in ("error", "Error"):
            if isinstance(data.get(key), dict):
                candidates.append(data[key])
        for key in ("detail", "errors"):
            value = data.get(key)
            if isinstance(value, list):
                candidates.extend(item for item in value if isinstance(item, dict))
            elif isinstance(value, dict):
                candidates.append(value)
        candidates.append(data)

        for candidate in candidates:
            raw_code = (candidate.get("code") or candidate.get("Code") or
                        candidate.get("type") or candidate.get("Type"))
            raw_message = (candidate.get("message") or candidate.get("Message") or
                           candidate.get("msg") or candidate.get("detail"))
            raw_location = (candidate.get("loc") or candidate.get("location") or
                            candidate.get("field") or candidate.get("Field"))
            if isinstance(raw_code, (str, int, float)) and type(raw_code) is not bool:
                code = cls._error_value(str(raw_code))[:200]
            else:
                code = None
            message = (cls._error_value(raw_message)[:1000]
                       if raw_message is not None else None)
            if isinstance(raw_location, (list, tuple)):
                location = tuple(
                    cls._error_value(str(item))[:100]
                    for item in raw_location
                    if isinstance(item, (str, int)) and type(item) is not bool)
            elif isinstance(raw_location, str):
                location = tuple(
                    part for part in raw_location.replace("[", ".").replace(
                        "]", "").split(".") if part)
            else:
                location = ()
            if code or message or location:
                return {
                    "provider_code": code or None,
                    "provider_message": message or None,
                    "field_location": location,
                }
        return {
            "provider_code": None,
            "provider_message": None,
            "field_location": (),
        }

    def _check_response(self, status, raw):
        """HTTP 4xx/5xx 时抛错；HTTP 2xx 原样返回 JSON（业务失败由调用方处理）。"""
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = None
        if status >= 400:
            msg = self._extract_error(data) if isinstance(data, dict) else ""
            details = self._provider_error_details(data)
            raise VidFastAPIError(
                f"HTTP {status}: {msg}".rstrip(" :") or f"HTTP {status}",
                http_status=status,
                provider_code=details["provider_code"],
                provider_message=details["provider_message"] or msg or None,
                field_location=details["field_location"])
        if data is None:
            raise VidFastAPIError(f"响应不是 JSON（HTTP {status}）")
        return data

    def _request(self, method, path, model, *, body=None, extra_headers=None,
                 timeout=120, retries=0):
        url = self.base_url + path
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Model-Name": model,
            "User-Agent": "vidfast-video-client",
        }
        if extra_headers:
            headers.update(extra_headers)
        if body is not None and "Content-Type" not in headers:
            headers["Content-Type"] = "application/json"

        last_err = None
        for attempt in range(retries + 1):
            try:
                req = urllib.request.Request(url, data=body, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status, raw = resp.status, resp.read()
                return self._check_response(status, raw)
            except urllib.error.HTTPError as e:
                # 4xx/5xx：直接转成 API 错误，不重试
                return self._check_response(e.code, e.read())
            except (urllib.error.URLError, OSError) as e:
                last_err = e
                if attempt < retries:
                    time.sleep(2 * (attempt + 1))
        raise VidFastAPIError(f"网络请求失败: {last_err}")

    def _post_json(self, path, model, body, timeout=120):
        return self._request("POST", path, model,
                             body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                             timeout=timeout)

    def _post_multipart(self, path, model, parts, timeout=600):
        data, ctype = _build_multipart(parts)
        return self._request("POST", path, model, body=data,
                             extra_headers={"Content-Type": ctype}, timeout=timeout)

    def _get(self, path, model, retries=0):
        return self._request("GET", path, model, retries=retries)

    def file_part(self, path):
        """Expose the existing multipart file representation to adapters."""
        return _file_part(path)

    def _adapter(self, model_id):
        if model_id not in self._adapters:
            model = self.registry.get(model_id)
            self._adapters[model_id] = build_adapter(
                model["adapter"], self, model)
        return self._adapters[model_id]

    # --------------------- seedance-2.0 素材上传 --------------------- #

    def _ensure_asset_group(self, model):
        try:
            return self._adapter(model).ensure_asset_group()
        except AdapterError as exc:
            raise VidFastAPIError(str(exc)) from exc

    def _upload_asset(self, model, path_or_url, asset_type):
        """把本地文件或公网 URL 上传为素材，返回 asset://asset-xxx 地址。"""
        try:
            return self._adapter(model).upload_asset(path_or_url, asset_type)
        except AdapterError as exc:
            raise VidFastAPIError(str(exc)) from exc

    # --------------------------- 创建任务 --------------------------- #

    def _seedance_create_task(self, prompt, first_frame, last_frame,
                              reference_images, reference_videos,
                              reference_audios, resolution, ratio, duration,
                              generate_audio, watermark, callback_url,
                              model_id=SEEDANCE_MODEL, parameters=None):
        try:
            return self._adapter(model_id).create_task(
                prompt=prompt, first_frame=first_frame, last_frame=last_frame,
                reference_images=reference_images,
                reference_videos=reference_videos,
                reference_audios=reference_audios, resolution=resolution,
                ratio=ratio, duration=duration, generate_audio=generate_audio,
                watermark=watermark, callback_url=callback_url,
                model_id=model_id, parameters=dict(parameters or {}))
        except AdapterError as exc:
            raise VidFastAPIError(str(exc)) from exc

    def _h3_create_task(self, prompt, first_frame, last_frame, reference_images,
                        reference_videos, reference_audios, enhance_prompt,
                        duration, resolution, aspect_ratio, audio_generation,
                        storage_mode, media_name, callback_url,
                        model_id=H3_MODEL, parameters=None):
        try:
            return self._adapter(model_id).create_task(
                prompt=prompt, first_frame=first_frame, last_frame=last_frame,
                reference_images=reference_images,
                reference_videos=reference_videos,
                reference_audios=reference_audios,
                enhance_prompt=enhance_prompt, duration=duration,
                resolution=resolution, aspect_ratio=aspect_ratio,
                audio_generation=audio_generation, storage_mode=storage_mode,
                media_name=media_name, callback_url=callback_url,
                model_id=model_id, parameters=dict(parameters or {}))
        except AdapterError as exc:
            raise VidFastAPIError(str(exc)) from exc

    # --------------------------- 查询 / 结果 --------------------------- #

    def query_task(self, model, task_id):
        """查询任务状态，返回原始响应 JSON。"""
        return self._adapter(model).query_task(task_id)

    @staticmethod
    def _h3_task(query_json):
        return H3Adapter.task_from(query_json)

    @staticmethod
    def _h3_video_url(task):
        """兼容VidFast H3 真实响应中的 MediaUrl / FileUrl 字段。"""
        return H3Adapter.video_url(task)

    def _status_of(self, model, query_json):
        return self._adapter(model).status_of(query_json)

    def _is_terminal(self, model, query_json):
        return self._adapter(model).is_terminal(query_json)

    def _finalize(self, model, task_id, query_json):
        """把查询结果规范成统一结构。"""
        return self._adapter(model).finalize(task_id, query_json)

    @staticmethod
    def _normalize_registered_parameters(model_definition, supplied):
        if supplied is None:
            supplied = {}
        if not isinstance(supplied, dict):
            raise ValueError("parameters 必须是对象")
        definitions = {
            item["name"]: item for item in model_definition["parameters"]}
        unknown = sorted(set(supplied) - set(definitions))
        if unknown:
            raise ValueError(f"不支持的模型参数: {unknown[0]}")
        values = {}
        for name, definition in definitions.items():
            value = supplied.get(name, definition.get("default"))
            parameter_type = definition["type"]
            if parameter_type == "integer":
                if type(value) is not int:
                    raise ValueError(f"{name} 必须是整数")
                if not definition["min"] <= value <= definition["max"]:
                    raise ValueError(
                        f"{name} 必须在 {definition['min']}-{definition['max']} 之间")
            elif parameter_type == "select":
                if value not in definition["options"]:
                    raise ValueError(f"{name} 不支持 {value!r}")
            elif parameter_type == "boolean":
                if type(value) is not bool:
                    raise ValueError(f"{name} 必须是布尔值")
            elif parameter_type in {"text", "textarea"}:
                if not isinstance(value, str):
                    raise ValueError(f"{name} 必须是字符串")
            values[name] = value
        return values

    def _prepare_registered_media(self, model_id, groups, resolution,
                                  aspect_ratio):
        descriptors = []
        for group_name, values in groups.items():
            kind = ({
                "first_frame": "image",
                "last_frame": "image",
                "reference_images": "image",
                "reference_videos": "video",
                "reference_audios": "audio",
            })[group_name]
            for index, value in enumerate(values):
                descriptors.append({
                    "key": f"{group_name}:{index}",
                    "kind": kind,
                    "label": f"{group_name} {index + 1}",
                    "path": value,
                })
        if not any(not _is_url(item["path"]) for item in descriptors):
            return groups, [], None
        if self.media_work_root is not None:
            self.media_work_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        workspace = Path(tempfile.mkdtemp(
            prefix="vidfast-video-",
            dir=(str(self.media_work_root)
                 if self.media_work_root is not None else None)))
        try:
            prepared, reports = self.media_batch_preparer(
                descriptors,
                lambda kind: self.registry.file_rule(
                    model_id, kind, "multipart"),
                workspace,
                resolution,
                output_aspect_ratio=aspect_ratio)
        except Exception as exc:
            warning = cleanup_task_workspace(workspace)
            if warning:
                raise VidFastAPIError(
                    f"媒体预检未完成；{warning}") from exc
            raise
        result = {}
        for group_name, values in groups.items():
            result[group_name] = [
                prepared[f"{group_name}:{index}"]
                for index in range(len(values))
            ]
        return result, reports, workspace

    # --------------------------- 主入口 --------------------------- #

    def generate(self, model, prompt, *, first_frame=None, last_frame=None,
                 reference_images=None, reference_videos=None,
                 reference_audios=None, duration=None, resolution=None,
                 aspect_ratio=None, generate_audio=None, watermark=None,
                 enhance_prompt=None, storage_mode=None, media_name=None,
                 callback_url=None, wait=True, timeout=1200, poll_interval=5,
                 on_status=None, on_task=None, parameters=None):
        """创建（并等待）一个视频生成任务。

        :param model: seedance-2.0 或 minimax-h3
        :param prompt: 文字提示词（必填）
        :param first_frame: 首帧图片（本地路径或公网 URL）
        :param last_frame: 尾帧图片（本地路径或公网 URL）
        :param reference_images: 参考图列表（本地路径或公网 URL）
        :param reference_videos: 参考视频列表（本地路径或公网 URL）
        :param reference_audios: 参考音频列表
        :param duration: 时长 4-15 秒
        :param resolution: seedance: 480p/720p/1080p/4k（默认 720p）；
                           h3: 768P/2K（默认 768P）
        :param aspect_ratio: seedance: 16:9/9:16/1:1/4:3/3:4/21:9/adaptive（默认 adaptive）；
                             h3: 21:9/16:9/4:3/1:1/3:4/9:16
        :param generate_audio: 是否生成音频（True/False/None=交给平台默认）
        :param watermark: （仅 seedance）是否加水印
        :param enhance_prompt: （仅 h3）提示词增强
        :param storage_mode: （仅 h3）Permanent/Temporary，默认 Permanent
        :param media_name: （仅 h3）媒资名称
        :param callback_url: 任务终态回调地址
        :param wait: True 则轮询到终态；False 只提交任务
        :param timeout: 等待超时秒数
        :param poll_interval: 轮询间隔秒数
        :param on_status: 回调函数，每轮询一次收到当前状态字符串
        :param on_task: 平台任务创建后立即收到 task_id，早于第一次查询
        :return: 统一结果 dict，含 success / task_id / status / video_url / usage / error
        """
        model = model.lower()
        if model not in self.registry.supported_ids:
            raise ValueError(
                f"不支持的模型: {model!r}，可选 {self.registry.supported_ids}")
        model_definition = self.registry.get(model)
        parameter_definitions = {
            item["name"]: item for item in model_definition["parameters"]}
        asset_rules = {
            kind: self.registry.file_rule(model, kind)
            for kind in ("image", "video", "audio")}
        modes = model_definition["modes"]
        if not prompt or not str(prompt).strip():
            raise ValueError("prompt 不能为空")

        first_frame = _as_list(first_frame)
        last_frame = _as_list(last_frame)
        reference_images = _as_list(reference_images)
        reference_videos = _as_list(reference_videos)
        reference_audios = _as_list(reference_audios)
        _validate_count(first_frame, modes.get("first_frame_max", 1), "首帧")
        _validate_count(last_frame, modes.get("last_frame_max", 1), "尾帧")
        _validate_count(reference_images, asset_rules["image"]["max_count"], "参考图片")
        _validate_count(reference_videos, asset_rules["video"]["max_count"], "参考视频")
        _validate_count(reference_audios, asset_rules["audio"]["max_count"], "参考音频")
        if timeout <= 0:
            raise ValueError("timeout 必须大于 0")
        if poll_interval <= 0:
            raise ValueError("poll_interval 必须大于 0")
        supplied_parameters = dict(parameters or {})
        explicit_parameters = {
            "duration": duration,
            "resolution": resolution,
            "aspect_ratio": aspect_ratio,
            "generate_audio": generate_audio,
            "watermark": watermark,
            "enhance_prompt": enhance_prompt,
        }
        protocol = model_definition["adapter"]
        for name, value in explicit_parameters.items():
            if value is not None and name in parameter_definitions:
                if name == "resolution" and isinstance(value, str):
                    value = (value.upper() if protocol == "h3-v1"
                             else value.lower())
                supplied_parameters[name] = value
        explicitly_supplied = set(supplied_parameters)
        parameter_values = self._normalize_registered_parameters(
            model_definition, supplied_parameters)
        if protocol == "h3-v1":
            adapter_parameters = dict(parameter_values)
        else:
            adapter_parameters = {
                name: parameter_values[name] for name in explicitly_supplied}
        duration = (parameter_values.get("duration")
                    if "duration" in explicitly_supplied else duration)
        generate_audio = (parameter_values.get("generate_audio")
                          if "generate_audio" in explicitly_supplied
                          else generate_audio)
        watermark = (parameter_values.get("watermark")
                     if "watermark" in explicitly_supplied else watermark)
        enhance_prompt = (parameter_values.get("enhance_prompt")
                          if "enhance_prompt" in explicitly_supplied
                          else enhance_prompt)

        if protocol == "seedance-v1":
            visual_modes = sum((bool(first_frame or last_frame),
                                bool(reference_images), bool(reference_videos)))
            if (["frames", "reference_images", "reference_videos"]
                    in modes.get("exclusive", []) and visual_modes > 1):
                raise ValueError(
                    f"{model} 首尾帧、参考图、参考视频三种模式互斥，不可混用")
            for value in first_frame + last_frame + reference_images:
                _validate_local_file(value, "Image", None,
                                     asset_rules["image"]["extensions"],
                                     self.registry)
            for value in reference_videos:
                _validate_local_file(value, "Video",
                                     asset_rules["video"]["transport"].get("hard_bytes"),
                                     asset_rules["video"]["extensions"],
                                     self.registry)
            for value in reference_audios:
                _validate_local_file(value, "Audio",
                                     asset_rules["audio"]["transport"].get("hard_bytes"),
                                     asset_rules["audio"]["extensions"],
                                     self.registry)
            resolution = str(parameter_values["resolution"]).lower()
            ratio = parameter_values["aspect_ratio"]
            _validate_choice(resolution, parameter_definitions["resolution"]["options"], "resolution")
            _validate_choice(ratio, parameter_definitions["aspect_ratio"]["options"], "ratio")
            aspect_ratio = ratio
        elif protocol == "h3-v1":
            if len(str(prompt)) > 7000:
                raise ValueError(f"{model} prompt 不能超过 7000 个字符")
            reference_inputs = reference_images + reference_videos + reference_audios
            if (["frames", "reference"] in modes.get("exclusive", []) and
                    (first_frame or last_frame) and reference_inputs):
                raise ValueError(
                    f"{model} 首尾帧模式与 Reference 模式互斥，不可混用")
            if (modes.get("audio_requires_visual") and reference_audios and
                    not (reference_images or reference_videos)):
                raise ValueError(
                    f"{model} 不能只传音频，必须搭配图片或视频")
            reference_maximum = modes.get("mixed_reference_max")
            if reference_maximum is not None and len(reference_inputs) > reference_maximum:
                raise ValueError(
                    f"{model} 混合参考素材最多 {reference_maximum} 个")
            for value in first_frame + last_frame + reference_images:
                _validate_local_file(value, "Image", None,
                                     asset_rules["image"]["extensions"],
                                     self.registry)
            for value in reference_videos:
                _validate_local_file(value, "Video",
                                     asset_rules["video"]["transport"].get("hard_bytes"),
                                     asset_rules["video"]["extensions"],
                                     self.registry)
            for value in reference_audios:
                _validate_local_file(value, "Audio",
                                     asset_rules["audio"]["transport"].get("hard_bytes"),
                                     asset_rules["audio"]["extensions"],
                                     self.registry)
            resolution = str(parameter_values["resolution"]).upper()
            _validate_choice(resolution, parameter_definitions["resolution"]["options"], "resolution")
            aspect_ratio = parameter_values.get("aspect_ratio")
            if aspect_ratio:
                _validate_choice(
                    aspect_ratio, parameter_definitions["aspect_ratio"]["options"],
                    "aspect_ratio")
            storage_mode = storage_mode or "Permanent"
            _validate_choice(storage_mode, ("Permanent", "Temporary"), "storage_mode")
        else:
            raise ValueError(f"不支持的协议适配器: {protocol}")

        groups = {
            "first_frame": first_frame,
            "last_frame": last_frame,
            "reference_images": reference_images,
            "reference_videos": reference_videos,
            "reference_audios": reference_audios,
        }
        prepared_groups, media_reports, workspace = (
            self._prepare_registered_media(
                model, groups, resolution, aspect_ratio))
        cleanup_warning = None
        try:
            if protocol == "seedance-v1":
                task_id = self._seedance_create_task(
                    prompt, prepared_groups["first_frame"],
                    prepared_groups["last_frame"],
                    prepared_groups["reference_images"],
                    prepared_groups["reference_videos"],
                    prepared_groups["reference_audios"],
                    resolution, aspect_ratio, duration, generate_audio,
                    watermark, callback_url, model_id=model,
                    parameters=adapter_parameters)
            else:
                task_id = self._h3_create_task(
                    prompt, prepared_groups["first_frame"],
                    prepared_groups["last_frame"],
                    prepared_groups["reference_images"],
                    prepared_groups["reference_videos"],
                    prepared_groups["reference_audios"], enhance_prompt,
                    duration, resolution, aspect_ratio, generate_audio,
                    storage_mode, media_name, callback_url, model_id=model,
                    parameters=adapter_parameters)
            if on_task:
                on_task(task_id)
        except Exception as exc:
            cleanup_warning = cleanup_task_workspace(workspace)
            if cleanup_warning:
                if isinstance(exc, VidFastAPIError):
                    raise VidFastAPIError(
                        f"{exc}；{cleanup_warning}",
                        http_status=exc.http_status,
                        provider_code=exc.provider_code,
                        provider_message=exc.provider_message,
                        field_location=exc.field_location) from exc
                raise VidFastAPIError(
                    f"任务提交未完成；{cleanup_warning}") from exc
            raise
        else:
            cleanup_warning = cleanup_task_workspace(workspace)

        if not wait:
            return {"success": None, "model": model, "task_id": task_id,
                    "status": "submitted", "video_url": None, "usage": None,
                    "error": None, "raw": None,
                    "media_reports": media_reports,
                    "cleanup_warning": cleanup_warning}

        deadline = time.time() + timeout
        while True:
            q = self.query_task(model, task_id)
            if self._is_terminal(model, q):
                result = self._finalize(model, task_id, q)
                result["media_reports"] = media_reports
                result["cleanup_warning"] = cleanup_warning
                return result
            if time.time() > deadline:
                return {"success": False, "model": model, "task_id": task_id,
                        "status": "timeout", "video_url": None, "usage": None,
                        "error": f"等待超时（>{timeout}s），任务仍在进行中", "raw": None,
                        "media_reports": media_reports,
                        "cleanup_warning": cleanup_warning}
            if on_status:
                on_status(self._status_of(model, q))
            time.sleep(poll_interval)

    # --------------------------- 下载 --------------------------- #

    def download_video(self, video_url, save_path, chunk_size=1 << 20):
        """下载视频到本地。save_path 可以是文件路径或目录。"""
        return download_video_url(video_url, save_path, chunk_size=chunk_size)


def _as_list(x):
    if x is None:
        return []
    if isinstance(x, str):
        return [x]
    return list(x)


def download_video_url(video_url, save_path, chunk_size=1 << 20):
    """无需 API Key 下载视频，先写 .part，成功后再原子替换最终文件。"""
    if not _is_url(video_url):
        raise ValueError("video_url 必须是 http:// 或 https:// 地址")
    if chunk_size <= 0:
        raise ValueError("chunk_size 必须大于 0")

    final_path = Path(save_path)
    part_path = None
    try:
        if final_path.suffix == "" or final_path.is_dir():
            final_path.mkdir(parents=True, exist_ok=True)
            final_path = final_path / f"video_{int(time.time())}.mp4"
        else:
            final_path.parent.mkdir(parents=True, exist_ok=True)
        part_path = Path(str(final_path) + ".part")
        request = urllib.request.Request(
            video_url, headers={"User-Agent": "vidfast-video-client"})
        response = urllib.request.urlopen(request, timeout=120)
        with response, open(part_path, "wb") as output:
            while True:
                chunk = response.read(chunk_size)
                if not chunk:
                    break
                output.write(chunk)
        os.replace(part_path, final_path)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
        if part_path is not None:
            try:
                part_path.unlink()
            except FileNotFoundError:
                pass
        if isinstance(exc, urllib.error.HTTPError):
            message = f"下载失败: HTTP {exc.code}"
        else:
            message = f"下载失败: {exc}"
        raise VidFastAPIError(message) from exc
    return str(final_path)


def generate_video(prompt, model=SEEDANCE_MODEL, api_key=None, **kwargs):
    """便捷函数：一行调用视频生成并等待结果。"""
    return VidFastVideoClient(api_key=api_key).generate(model=model, prompt=prompt, **kwargs)


def _is_yes(value):
    return str(value).strip().lower() in ("y", "yes", "是", "确认")


def _ask_optional_bool(input_fn, prompt):
    value = input_fn(prompt).strip()
    if not value:
        return None
    return _is_yes(value)


def _collect_paths(input_fn, label, maximum):
    values = []
    while len(values) < maximum:
        value = input_fn(
            f"{label} {len(values) + 1}/{maximum}（留空结束）: ").strip()
        if not value:
            break
        values.append(value)
    return values


def _print_generation_summary(*, model, prompt, reference_images,
                              reference_videos, reference_audios, duration,
                              resolution, aspect_ratio, generate_audio,
                              save_path, output):
    print("\n即将提交的视频任务：", file=output)
    print(f"  模型：{model}", file=output)
    print(f"  Prompt：{prompt}", file=output)
    print(
        f"  参考素材：图片 {len(reference_images)} / 视频 {len(reference_videos)} / "
        f"音频 {len(reference_audios)}", file=output)
    print(f"  输出：{duration or '平台默认'} 秒，{resolution or '平台默认'}，"
          f"{aspect_ratio or '平台默认'}", file=output)
    if generate_audio is not None:
        print(f"  生成音频：{'是' if generate_audio else '否'}", file=output)
    print(f"  下载：{save_path or '不自动下载'}", file=output)
    if model == H3_MODEL:
        seconds = duration or 5
        rate = 0.80 if str(resolution).upper() == "2K" else 0.50
        print(f"  H3 输出费用估算：¥{seconds * rate:.2f}", file=output)
        if reference_videos:
            print("  注意：参考视频输入时长会另行计费。", file=output)
        print("  最终费用以 API 返回用量为准。", file=output)
    else:
        print("  Seedance 按平台返回的 token 用量结算。", file=output)


def _confirm_paid_request(input_fn=None):
    if input_fn is None:
        input_fn = input
    return _is_yes(input_fn("确认提交并可能产生费用？[y/N]: "))


def run_wizard(client=None, input_fn=None, output=None):
    """运行交互式视频生成向导；确认前不会创建客户端或提交任务。"""
    if input_fn is None:
        input_fn = input
    if output is None:
        output = sys.stdout

    print("VidFast视频生成向导", file=output)
    model_choice = input_fn("模型 [1=Seedance 2.0, 2=MiniMax H3，默认 1]: ").strip()
    model = H3_MODEL if model_choice == "2" else SEEDANCE_MODEL
    prompt = input_fn("Prompt: ").strip()
    if not prompt:
        raise ValueError("prompt 不能为空")

    first_frame = None
    last_frame = None
    reference_images = []
    reference_videos = []
    reference_audios = []

    if model == H3_MODEL:
        mode = input_fn("输入模式 [0=纯文本, 1=首/尾帧, 2=多模态参考]: ").strip() or "0"
        if mode == "1":
            first_frame = input_fn("首帧图片（可留空）: ").strip() or None
            last_frame = input_fn("尾帧图片（可留空）: ").strip() or None
        elif mode == "2":
            reference_images = _collect_paths(input_fn, "参考图片", MAX_REFERENCE_IMAGES)
            reference_videos = _collect_paths(input_fn, "参考视频", MAX_REFERENCE_VIDEOS)
            reference_audios = _collect_paths(input_fn, "参考音频", MAX_REFERENCE_AUDIOS)
        elif mode != "0":
            raise ValueError("无效的输入模式")
    else:
        mode = input_fn(
            "输入模式 [0=纯文本, 1=首/尾帧, 2=参考图片, 3=参考视频]: ").strip() or "0"
        if mode == "1":
            first_frame = input_fn("首帧图片（可留空）: ").strip() or None
            last_frame = input_fn("尾帧图片（可留空）: ").strip() or None
        elif mode == "2":
            reference_images = _collect_paths(input_fn, "参考图片", MAX_REFERENCE_IMAGES)
        elif mode == "3":
            reference_videos = _collect_paths(input_fn, "参考视频", MAX_REFERENCE_VIDEOS)
        elif mode != "0":
            raise ValueError("无效的输入模式")
        reference_audios = _collect_paths(input_fn, "参考音频", MAX_REFERENCE_AUDIOS)

    duration_text = input_fn("时长秒数 [5]: ").strip()
    duration = int(duration_text or "5")
    default_resolution = "768P" if model == H3_MODEL else "720p"
    resolution = input_fn(f"分辨率 [{default_resolution}]: ").strip() or default_resolution
    default_ratio = "16:9" if model == H3_MODEL else "adaptive"
    aspect_ratio = input_fn(f"画幅 [{default_ratio}]: ").strip() or default_ratio
    generate_audio = _ask_optional_bool(
        input_fn, "生成音频？[y/n，留空使用平台默认]: ")
    enhance_prompt = None
    if model == H3_MODEL:
        enhance_prompt = bool(_ask_optional_bool(input_fn, "增强 Prompt？[y/N]: "))
    save_path = input_fn("下载保存路径（留空仅返回 URL）: ").strip() or None

    _print_generation_summary(
        model=model, prompt=prompt, reference_images=reference_images,
        reference_videos=reference_videos, reference_audios=reference_audios,
        duration=duration, resolution=resolution, aspect_ratio=aspect_ratio,
        generate_audio=generate_audio, save_path=save_path, output=output)
    if not _confirm_paid_request(input_fn):
        print("已取消，未提交任务。", file=output)
        return 0

    if client is None:
        client = VidFastVideoClient()
    result = client.generate(
        model=model, prompt=prompt, first_frame=first_frame,
        last_frame=last_frame, reference_images=reference_images,
        reference_videos=reference_videos, reference_audios=reference_audios,
        duration=duration, resolution=resolution, aspect_ratio=aspect_ratio,
        generate_audio=generate_audio, enhance_prompt=enhance_prompt,
        on_status=lambda status: print(f"[{status}]", file=output))
    if result.get("video_url") and save_path:
        result["saved_to"] = client.download_video(result["video_url"], save_path)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str), file=output)
    return 1 if result.get("success") is False else 0


# --------------------------------------------------------------------------- #
# 命令行入口
# --------------------------------------------------------------------------- #

def _build_parser():
    p = argparse.ArgumentParser(
        prog="vidfast_video",
        description="VidFast 视频生成客户端（seedance-2.0 / minimax-h3），纯标准库，无需 ComfyUI。",
    )
    p.add_argument("--api-key", default=None,
                   help=f"VidFast API Key（默认读环境变量 {API_KEY_ENV}）")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("configure", help="把 API Key 安全保存到 macOS 钥匙串")

    g = sub.add_parser("generate", help="创建并等待视频生成任务")
    g.add_argument("--model", choices=SUPPORTED_MODELS, default=SEEDANCE_MODEL,
                   help="模型（默认 seedance-2.0）")
    g.add_argument("--prompt", required=True, help="文字提示词")
    g.add_argument("--first-frame", help="首帧图片（本地路径或公网 URL）")
    g.add_argument("--last-frame", help="尾帧图片（本地路径或公网 URL）")
    g.add_argument("--reference-image", action="append", default=[],
                   help="参考图，可多次指定")
    g.add_argument("--reference-video", action="append", default=[],
                   help="参考视频，可多次指定")
    g.add_argument("--reference-audio", action="append", default=[],
                   help="参考音频，可多次指定")
    g.add_argument("--duration", type=int, help="时长 4-15 秒")
    g.add_argument("--resolution",
                   help="seedance: 480p/720p/1080p/4k；h3: 768P/2K")
    g.add_argument("--ratio", "--aspect-ratio", dest="aspect_ratio",
                   help="宽高比：16:9 / 9:16 / 1:1 / 4:3 / 3:4 / 21:9 / adaptive")
    g.add_argument("--generate-audio", dest="generate_audio",
                   action="store_true", default=None, help="生成音频")
    g.add_argument("--no-audio", dest="generate_audio",
                   action="store_false", help="不生成音频")
    g.add_argument("--watermark", action="store_true", default=None,
                   help="（仅 seedance）添加水印")
    g.add_argument("--enhance-prompt", action="store_true",
                   help="（仅 h3）提示词增强")
    g.add_argument("--storage-mode", choices=("Permanent", "Temporary"),
                   default=None, help="（仅 h3）存储模式，默认 Permanent")
    g.add_argument("--media-name", help="（仅 h3）媒资名称")
    g.add_argument("--callback-url", help="任务终态回调地址")
    g.add_argument("--save", help="下载视频到该路径（目录或 .mp4 文件）")
    g.add_argument("--no-wait", action="store_true", help="只提交任务，不等待结果")
    g.add_argument("--timeout", type=int, default=1200, help="等待超时秒数")
    g.add_argument("--poll-interval", type=int, default=5, help="轮询间隔秒数")
    g.add_argument("--yes", action="store_true",
                   help="确认提交付费任务，不再交互询问")

    q = sub.add_parser("query", help="查询任务状态")
    q.add_argument("--model", choices=SUPPORTED_MODELS, required=True)
    q.add_argument("--task-id", required=True)

    d = sub.add_parser("download", help="下载视频文件")
    d.add_argument("--url", required=True)
    d.add_argument("--save", required=True)
    return p


def main(argv=None):
    actual_argv = list(sys.argv[1:] if argv is None else argv)
    if not actual_argv:
        try:
            return run_wizard()
        except (VidFastAPIError, ValueError, FileNotFoundError) as e:
            print(f"错误: {e}", file=sys.stderr)
            return 1

    args = _build_parser().parse_args(actual_argv)
    try:
        if args.command == "configure":
            key = getpass.getpass("请输入VidFast API Key（输入不会显示）: ").strip()
            if not key:
                raise ValueError("API Key 不能为空")
            save_keychain_api_key(key)
            print("API Key 已保存到 macOS 钥匙串。")
            return 0

        if args.command == "download":
            saved = download_video_url(args.url, args.save)
            print(json.dumps({"saved_to": saved}, ensure_ascii=False, indent=2))
            return 0

        client = VidFastVideoClient(api_key=args.api_key)

        if args.command == "generate":
            if not args.yes:
                _print_generation_summary(
                    model=args.model, prompt=args.prompt,
                    reference_images=args.reference_image,
                    reference_videos=args.reference_video,
                    reference_audios=args.reference_audio,
                    duration=args.duration, resolution=args.resolution,
                    aspect_ratio=args.aspect_ratio,
                    generate_audio=args.generate_audio, save_path=args.save,
                    output=sys.stdout)
                if not _confirm_paid_request():
                    print("已取消，未提交任务。")
                    return 0
            result = client.generate(
                model=args.model, prompt=args.prompt,
                first_frame=args.first_frame, last_frame=args.last_frame,
                reference_images=args.reference_image,
                reference_videos=args.reference_video,
                reference_audios=args.reference_audio,
                duration=args.duration, resolution=args.resolution,
                aspect_ratio=args.aspect_ratio, generate_audio=args.generate_audio,
                watermark=args.watermark, enhance_prompt=args.enhance_prompt or None,
                storage_mode=args.storage_mode, media_name=args.media_name,
                callback_url=args.callback_url,
                wait=not args.no_wait, timeout=args.timeout,
                poll_interval=args.poll_interval,
                on_status=lambda s: print(f"[{s}]", file=sys.stderr),
            )
            if result.get("video_url") and args.save:
                result["saved_to"] = client.download_video(result["video_url"], args.save)
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            if result.get("success") is False:
                return 1
        elif args.command == "query":
            q = client.query_task(args.model, args.task_id)
            print(json.dumps(client._finalize(args.model, args.task_id, q),
                             ensure_ascii=False, indent=2, default=str))
        return 0
    except (VidFastAPIError, ValueError, FileNotFoundError) as e:
        print(f"错误: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
