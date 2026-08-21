"""Provider protocol adapters for the VidFast video API.

The transport remains responsible for HTTP, authentication, retries, and error
redaction.  Adapters own only provider request and response shapes.
"""

import json
import re
import time
from pathlib import Path
from urllib.parse import quote

from vidfast_safety import (
    sanitize_provider_payload,
    sanitize_text,
    sanitize_usage,
    validated_http_url,
)


class AdapterError(RuntimeError):
    """A provider response did not satisfy the adapter contract."""


class UploadTooLarge(AdapterError):
    """The provider explicitly rejected multipart field ``file`` by size."""


_INCONCLUSIVE_UPLOAD_STATUSES = {401, 403, 408, 429, 500, 502, 503, 504}
_ASSET_GROUP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_OMIT_PROVIDER_PARAMETER = object()


def validate_asset_group_id(group_id):
    """Return a provider group ID only when it is safe for requests/state."""
    if (not isinstance(group_id, str) or
            not _ASSET_GROUP_ID_RE.fullmatch(group_id)):
        raise AdapterError("素材组 ID 无效")
    return group_id


def _explicit_file_size_error(error):
    """Classify only structured, field-specific provider size failures."""
    status = getattr(error, "http_status", getattr(error, "status", None))
    if status in _INCONCLUSIVE_UPLOAD_STATUSES or (
            isinstance(status, int) and status >= 500):
        return False
    location = getattr(error, "field_location", ())
    if isinstance(location, str):
        location = (location,)
    if not isinstance(location, (list, tuple)) or not location:
        return False
    if str(location[-1]).strip().lower() != "file":
        return False

    raw_code = str(getattr(error, "provider_code", "") or "")
    code_words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", raw_code).lower()
    code = raw_code.lower()
    message = str(getattr(error, "provider_message", "") or "").lower()
    compact_code = code_words.replace("-", "_").replace(".", "_")
    combined = f"{compact_code} {message}"
    squashed = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", combined)
    if (re.search(
            r"(?<![a-z0-9])(?:dimensions?|width|height|pixels?|"
            r"resolution|ratio|aspect|format)(?![a-z0-9])",
            combined) or any(marker in combined for marker in (
                "尺寸", "像素", "分辨率", "宽高", "比例", "格式"))):
        return False

    known_codes = {
        "filetoolarge", "filesizeexceeded", "maxfilesizeexceeded",
        "maximumfilesizeexceeded", "payloadtoolarge",
        "requestentitytoolarge", "entitytoolarge", "contenttoolarge",
    }
    normalized_code = re.sub(r"[^a-z0-9]+", "", code)
    known_code = normalized_code in known_codes or status == 413
    has_size_context = any(marker in combined for marker in (
        "file size", "filesize", "byte", "payload", "entity",
        "content length", "文件大小", "字节")) or re.search(
            r"\bfile\b.{0,24}\b(?:too[ _-]?large|exceed)", combined)
    has_exceeded_direction = any(marker in combined for marker in (
        "too_large", "exceed", "greater than", "larger than",
        "more than", "over the limit", "above the maximum", "too large",
        "超过", "超出", "大于", "过大")) or "toolarge" in squashed
    return known_code or (bool(has_size_context) and has_exceeded_direction)


class _StructuredProviderError:
    def __init__(self, code, message, location, status=None):
        self.provider_code = code
        self.provider_message = message
        self.field_location = location
        self.http_status = status


def _structured_response_error(response):
    if not isinstance(response, dict):
        return None
    candidates = []
    nested = response.get("Response")
    if isinstance(nested, dict) and isinstance(nested.get("Error"), dict):
        candidates.append(nested["Error"])
    for key in ("error", "Error"):
        if isinstance(response.get(key), dict):
            candidates.append(response[key])
    for key in ("detail", "errors"):
        value = response.get(key)
        if isinstance(value, list):
            candidates.extend(item for item in value if isinstance(item, dict))
        elif isinstance(value, dict):
            candidates.append(value)
    for candidate in candidates:
        code = (candidate.get("code") or candidate.get("Code") or
                candidate.get("type") or candidate.get("Type"))
        message = (candidate.get("message") or candidate.get("Message") or
                   candidate.get("msg") or candidate.get("detail"))
        location = (candidate.get("loc") or candidate.get("location") or
                    candidate.get("field") or candidate.get("Field"))
        if isinstance(location, str):
            location = tuple(
                part for part in re.split(r"[.\[\]/]+", location)
                if part)
        elif isinstance(location, list):
            location = tuple(location)
        elif not isinstance(location, tuple):
            location = ()
        if code or message or location:
            return _StructuredProviderError(code, message, location)
    return None


def _value_at_path(source, path):
    """Read a bounded dotted dictionary path without evaluating expressions."""
    if (not isinstance(source, dict) or not isinstance(path, str) or
            not path or len(path) > 256):
        return None
    current = source
    for part in path.split("."):
        if not part or not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


class BaseAdapter:
    supports_probe = False
    legacy_statuses = {}

    def __init__(self, transport, model):
        self.transport = transport
        self.model = model
        self.model_id = model["id"]
        self.endpoints = model["endpoints"]

    def create_task(self, **kwargs):
        raise NotImplementedError

    def query_task(self, task_id):
        response = self.transport._get(
            f"{self.endpoints['tasks']}/{task_id}", self.model_id, retries=2)
        return sanitize_provider_payload(
            response,
            preserve_url_paths=self._transient_video_url_paths())

    def _transient_video_url_paths(self):
        configured = (self.model.get("response_fields") or {}).get(
            "video_url", ())
        if not isinstance(configured, (list, tuple)):
            return ()
        return tuple(
            path for path in configured
            if isinstance(path, str) and path)

    def status_of(self, query_json):
        raise NotImplementedError

    def is_terminal(self, query_json):
        raise NotImplementedError

    def finalize(self, task_id, query_json):
        raise NotImplementedError

    def _response_value(self, field, *sources, fallback_paths=(),
                        predicate=None):
        configured = (self.model.get("response_fields") or {}).get(field, ())
        paths = configured if isinstance(configured, (list, tuple)) else ()
        for source in sources:
            if not isinstance(source, dict):
                continue
            for path in paths:
                value = _value_at_path(source, path)
                if value is not None and (
                        predicate is None or predicate(value)):
                    return value
        for source in sources:
            if not isinstance(source, dict):
                continue
            for path in fallback_paths:
                value = _value_at_path(source, path)
                if value is not None and (
                        predicate is None or predicate(value)):
                    return value
        return None

    def _status_category(self, status):
        if not isinstance(status, str):
            return None
        target = status.strip().casefold()
        configured = self.model.get("statuses") or {}
        for category in ("queued", "running", "succeeded", "failed"):
            values = configured.get(category, ())
            if isinstance(values, (list, tuple)) and any(
                    isinstance(value, str) and value.strip().casefold() == target
                    for value in values):
                return category
        for category, values in self.legacy_statuses.items():
            if target in values:
                return category
        return None

    def _registered_parameters(self, kwargs, aliases=None):
        explicit = kwargs.get("parameters")
        if explicit is not None and not isinstance(explicit, dict):
            raise AdapterError("parameters 必须是已校验对象")
        explicit = explicit or {}
        aliases = aliases or {}
        result = {}
        definitions = self.model.get("parameters")
        if not isinstance(definitions, list):
            return result
        for definition in definitions:
            if not isinstance(definition, dict):
                continue
            name = definition.get("name")
            if not isinstance(name, str):
                continue
            if name in explicit:
                result[name] = explicit[name]
                continue
            legacy_name = aliases.get(name, name)
            if legacy_name in kwargs:
                result[name] = kwargs.get(legacy_name)
        return result

    @staticmethod
    def _safe_error_value(value):
        if isinstance(value, str):
            return sanitize_text(value)
        if isinstance(value, (int, float)) and type(value) is not bool:
            return sanitize_text(str(value))
        return ""

    def _extract_error(self, response):
        extractor = getattr(self.transport, "_extract_error", None)
        if extractor is not None:
            return self._safe_error_value(extractor(response))
        if not isinstance(response, dict):
            return ""
        for key in ("message", "msg", "error_message", "ErrorMessage"):
            value = response.get(key)
            if isinstance(value, str) and value.strip():
                return sanitize_text(value)
        return ""


class SeedanceAdapter(BaseAdapter):
    supports_probe = True
    legacy_statuses = {
        "queued": {"queued", "pending"},
        "running": {"running", "processing"},
        "succeeded": {"succeeded", "success", "completed"},
        "failed": {"failed", "error", "cancelled", "expired"},
    }

    def _transient_video_url_paths(self):
        return tuple(dict.fromkeys(
            super()._transient_video_url_paths() +
            ("content.video_url",)))

    def _asset_cache(self):
        cache = getattr(self.transport, "_asset_group_ids", None)
        if cache is None:
            cache = getattr(self, "_asset_group_ids", None)
            if cache is None:
                cache = {}
                self._asset_group_ids = cache
        return cache

    def create_asset_group(self, name):
        response = self.transport._post_json(
            self.endpoints["materials"] + "?action=CreateAssetGroup",
            self.model_id, {"Name": name})
        result = response.get("Result") if isinstance(response, dict) else None
        group_id = result.get("Id") if isinstance(result, dict) else None
        if not group_id:
            raise AdapterError("创建素材组的响应缺少 ID")
        return validate_asset_group_id(group_id)

    def ensure_asset_group(self):
        cache = self._asset_cache()
        group_id = cache.get(self.model_id)
        if group_id:
            return validate_asset_group_id(group_id)
        try:
            group_id = self.create_asset_group(
                f"vidfast-agent-{int(time.time())}")
        except AdapterError as exc:
            raise AdapterError(
                "Seedance 创建素材组失败：响应缺少素材组 ID") from exc
        except Exception as exc:
            raise AdapterError(f"Seedance 创建素材组失败：{exc}") from exc
        cache[self.model_id] = group_id
        return group_id

    def upload_local_asset(self, group_id, path, parts=None):
        group_id = validate_asset_group_id(group_id)
        path = Path(path)
        if parts is None:
            request_json = json.dumps(
                {"GroupId": group_id, "Name": path.name},
                ensure_ascii=False)
            parts = [
                ("request", request_json, "application/json"),
                ("file", self.transport.file_part(str(path))),
            ]
        try:
            response = self.transport._post_multipart(
                self.endpoints["materials"], self.model_id, parts)
        except Exception as exc:
            if _explicit_file_size_error(exc):
                raise UploadTooLarge(str(exc)) from exc
            raise AdapterError(str(exc)) from exc
        asset_id = (response.get("Result") or {}).get("Id")
        if not asset_id:
            structured_error = _structured_response_error(response)
            if (structured_error is not None and
                    _explicit_file_size_error(structured_error)):
                raise UploadTooLarge(
                    "multipart field file exceeds provider size limit")
            raise AdapterError("上传素材的响应缺少 ID")
        return asset_id

    def upload_url_asset(self, group_id, url, asset_type):
        group_id = validate_asset_group_id(group_id)
        try:
            response = self.transport._post_json(
                self.endpoints["materials"], self.model_id, {
                    "GroupId": group_id,
                    "AssetType": asset_type,
                    "URL": url,
                }, timeout=300)
        except Exception as exc:
            raise AdapterError(str(exc)) from exc
        asset_id = (response.get("Result") or {}).get("Id")
        if not asset_id:
            raise AdapterError("上传素材的响应缺少 ID")
        return asset_id

    def upload_asset(self, path_or_url, asset_type):
        group_id = self.ensure_asset_group()
        display_name = "公网 URL 素材"
        if _is_url(path_or_url):
            upload = lambda: self.upload_url_asset(
                group_id, path_or_url, asset_type)
        else:
            path = Path(path_or_url)
            display_name = path.name
            if not path.is_file():
                raise FileNotFoundError(f"本地素材不存在: {path}")
            upload = lambda: self.upload_local_asset(group_id, path)
        try:
            asset_id = upload()
        except AdapterError as exc:
            detail = ("响应缺少素材 ID"
                      if str(exc) == "上传素材的响应缺少 ID" else str(exc))
            raise AdapterError(
                f"Seedance 上传素材失败（{display_name}）：{detail}") from exc
        return (asset_id if asset_id.startswith("asset://")
                else f"asset://{asset_id}")

    def delete_asset_group(self, group_id):
        group_id = validate_asset_group_id(group_id)
        path = (self.endpoints["materials"] + "/_?group_id=" +
                quote(group_id, safe=""))
        response = self.transport._request("DELETE", path, self.model_id)
        if _structured_response_error(response) is not None:
            raise AdapterError("删除素材组失败：平台返回业务错误")

    def create_task(self, **kwargs):
        content = [{"type": "text", "text": kwargs["prompt"]}]
        mappings = (
            ("first_frame", "Image", "image_url", "image_url", "first_frame"),
            ("last_frame", "Image", "image_url", "image_url", "last_frame"),
            ("reference_images", "Image", "image_url", "image_url",
             "reference_image"),
            ("reference_videos", "Video", "video_url", "video_url",
             "reference_video"),
            ("reference_audios", "Audio", "audio_url", "audio_url",
             "reference_audio"),
        )
        for field, asset_type, content_type, url_field, role in mappings:
            for value in kwargs[field]:
                asset = self.upload_asset(value, asset_type)
                content.append({
                    "type": content_type,
                    url_field: {"url": asset},
                    "role": role,
                })

        body = {"content": content}
        parameters = self._registered_parameters(
            kwargs, aliases={"aspect_ratio": "ratio"})
        definitions = {
            item.get("name"): item for item in self.model.get("parameters", [])
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        }
        for name, value in parameters.items():
            if value is None:
                continue
            definition = definitions.get(name) or {}
            provider_name = "ratio" if name == "aspect_ratio" else name
            if name == "resolution" and isinstance(value, str):
                value = value.lower()
            elif definition.get("type") == "integer":
                value = int(value)
            elif definition.get("type") == "boolean":
                value = bool(value)
            body[provider_name] = value
        callback_url = kwargs.get("callback_url")
        if callback_url:
            body["callback_url"] = callback_url

        try:
            response = self.transport._post_json(
                self.endpoints["tasks"], self.model_id, body, timeout=300)
        except Exception as exc:
            raise AdapterError(
                f"Seedance 创建视频任务失败：{exc}") from exc
        task_id = self._response_value(
            "task_id", response,
            fallback_paths=("id", "task_id", "TaskId", "vod_task_id"),
            predicate=lambda value: isinstance(value, str) and bool(value))
        if not task_id:
            raise AdapterError("Seedance 创建视频任务失败：响应缺少任务 ID")
        return task_id

    def status_of(self, query_json):
        value = query_json.get("status") if isinstance(query_json, dict) else None
        return sanitize_text(value, 128) if isinstance(value, str) else None

    def is_terminal(self, query_json):
        status = self.status_of(query_json)
        return (status is None or
                self._status_category(status) not in ("queued", "running"))

    def finalize(self, task_id, query_json):
        status = self.status_of(query_json)
        category = self._status_category(status)
        candidate_url = self._response_value(
            "video_url", query_json, fallback_paths=("content.video_url",),
            predicate=lambda value: validated_http_url(value) is not None)
        video_url = validated_http_url(candidate_url)
        if category in ("queued", "running"):
            success, error = None, None
        elif category == "succeeded" and video_url:
            success, error = True, None
        elif category == "succeeded":
            success, error = False, "任务成功响应缺少视频地址"
        elif status is None:
            success, error = False, "任务查询响应格式错误：缺少 status"
        else:
            success = False
            provider_error = self._response_value(
                "error", query_json,
                fallback_paths=("message", "error", "detail"),
                predicate=lambda value: bool(self._safe_error_value(value)))
            error = (self._safe_error_value(provider_error) or
                     sanitize_text(f"任务状态: {status}"))
        return {
            "success": success,
            "model": self.model_id,
            "task_id": task_id,
            "status": status,
            "video_url": video_url if success else None,
            "usage": sanitize_usage(
                query_json.get("usage") if isinstance(query_json, dict) else None),
            "error": error,
            "raw": None,
        }


class H3Adapter(BaseAdapter):
    supports_probe = False
    legacy_statuses = {
        "queued": {"queue", "queued", "pending", "queueing", "preparing"},
        "running": {"running", "processing"},
        "succeeded": {"finish", "finished", "success", "succeeded", "completed"},
        "failed": {"fail", "failed", "error", "cancel", "cancelled"},
    }

    def _transient_video_url_paths(self):
        registered = super()._transient_video_url_paths()
        task_relative = tuple(
            "Response.AigcVideoTask." + path
            for path in registered
            if not path.startswith("Response."))
        legacy = (
            "Response.AigcVideoTask.Output.FileInfos.MediaUrl",
            "Response.AigcVideoTask.Output.FileInfos.FileUrl",
        )
        return tuple(dict.fromkeys(registered + task_relative + legacy))

    @staticmethod
    def _encode_provider_parameter(definition, value):
        if value is None:
            return _OMIT_PROVIDER_PARAMETER
        provider = definition.get("provider")
        if not isinstance(provider, dict):
            raise AdapterError(
                f"模型参数 {definition.get('name', '')} 缺少 provider 绑定")
        encoding = provider.get("encoding")
        if encoding == "identity":
            return value
        if encoding == "enabled_disabled":
            if type(value) is not bool:
                raise AdapterError("boolean provider 参数值无效")
            return "Enabled" if value else "Disabled"
        if encoding == "enabled_only":
            if type(value) is not bool:
                raise AdapterError("boolean provider 参数值无效")
            return "Enabled" if value else _OMIT_PROVIDER_PARAMETER
        if encoding == "enum":
            values = provider.get("values")
            if not isinstance(values, dict) or value not in values:
                raise AdapterError("enum provider 参数值无效")
            return values[value]
        raise AdapterError("provider 参数编码无效")

    def _apply_provider_parameters(self, parameters, output_config, top_level):
        definitions = self.model.get("parameters")
        if not isinstance(definitions, list):
            raise AdapterError("模型缺少参数定义")
        for definition in definitions:
            name = definition.get("name") if isinstance(definition, dict) else None
            if not isinstance(name, str) or name not in parameters:
                continue
            provider = definition.get("provider")
            if not isinstance(provider, dict):
                raise AdapterError(f"模型参数 {name} 缺少 provider 绑定")
            encoded = self._encode_provider_parameter(
                definition, parameters[name])
            if encoded is _OMIT_PROVIDER_PARAMETER:
                continue
            location = provider.get("location")
            provider_name = provider.get("provider_name")
            if (location not in {"output_config", "top_level"} or
                    not isinstance(provider_name, str) or not provider_name):
                raise AdapterError(f"模型参数 {name} 的 provider 绑定无效")
            target = output_config if location == "output_config" else top_level
            if provider_name in target:
                raise AdapterError(f"模型参数 {name} 的 provider 目标重复")
            target[provider_name] = encoded

    def create_task(self, **kwargs):
        output_config = {}
        parameters = self._registered_parameters(
            kwargs, aliases={"generate_audio": "audio_generation"})
        top_level_parameters = {}
        storage_mode = kwargs.get("storage_mode")
        if storage_mode:
            output_config["StorageMode"] = storage_mode
        media_name = kwargs.get("media_name")
        if media_name:
            output_config["MediaName"] = media_name
        self._apply_provider_parameters(
            parameters, output_config, top_level_parameters)

        first_frame = kwargs["first_frame"]
        last_frame = kwargs["last_frame"]
        reference_images = kwargs["reference_images"]
        reference_videos = kwargs["reference_videos"]
        reference_audios = kwargs["reference_audios"]
        all_inputs = (list(first_frame) + list(last_frame) +
                      list(reference_images) + list(reference_videos) +
                      list(reference_audios))
        has_local = any(not _is_url(value) for value in all_inputs)
        has_url = any(_is_url(value) for value in all_inputs)
        if has_local and has_url:
            raise ValueError(
                "minimax-h3 不能同时传 URL 和本地文件（会直接报错）")

        callback_url = kwargs.get("callback_url")
        if not has_local:
            file_infos = []
            mappings = (
                (first_frame, "Image", "FirstFrame"),
                (last_frame, "Image", "LastFrame"),
                (reference_images, "Image", "Reference"),
                (reference_videos, "Video", "Reference"),
                (reference_audios, "Audio", "Reference"),
            )
            for values, category, usage in mappings:
                for value in values:
                    file_infos.append({
                        "Type": "Url", "Category": category,
                        "Url": value, "Usage": usage,
                    })
            body = {"Prompt": kwargs["prompt"],
                    "OutputConfig": output_config}
            body.update(top_level_parameters)
            if file_infos:
                body["FileInfos"] = file_infos
            if callback_url:
                body["callback_url"] = callback_url
            response = self.transport._post_json(
                self.endpoints["tasks"], self.model_id, body, timeout=300)
        else:
            request = {"Prompt": kwargs["prompt"],
                       "OutputConfig": output_config}
            request.update(top_level_parameters)
            if callback_url:
                request["callback_url"] = callback_url
            parts = [("request", json.dumps(request, ensure_ascii=False),
                      "application/json")]
            mappings = (
                (first_frame, "first_frame"),
                (last_frame, "last_frame"),
                (reference_images, "files"),
                (reference_videos, "reference_video"),
                (reference_audios, "reference_audio"),
            )
            for values, field in mappings:
                for value in values:
                    parts.append((field, self.transport.file_part(value)))
            response = self.transport._post_multipart(
                self.endpoints["tasks"], self.model_id, parts)

        envelope = response.get("Response") if isinstance(response, dict) else None
        task_id = self._response_value(
            "task_id", envelope, response,
            fallback_paths=("TaskId", "task_id"),
            predicate=lambda value: isinstance(value, str) and bool(value))
        if not task_id:
            provider_error = self._response_value(
                "error", envelope, response,
                fallback_paths=("Error.Message", "message"),
                predicate=lambda value: bool(self._safe_error_value(value)))
            message = (self._safe_error_value(provider_error) or
                       self._extract_error(response))
            if message:
                raise AdapterError(f"创建任务失败：{message}")
            raise AdapterError("创建任务失败：响应缺少任务 ID")
        return task_id

    @staticmethod
    def task_from(query_json):
        if not isinstance(query_json, dict):
            return {}
        envelope = query_json.get("Response")
        if not isinstance(envelope, dict):
            return {}
        task = envelope.get("AigcVideoTask")
        return task if isinstance(task, dict) else {}

    @staticmethod
    def video_url(task):
        if not isinstance(task, dict):
            return None
        output = task.get("Output")
        if not isinstance(output, dict):
            return None
        infos = output.get("FileInfos")
        if not isinstance(infos, list):
            return None
        for item in infos:
            if not isinstance(item, dict):
                continue
            for value in (item.get("MediaUrl"), item.get("FileUrl")):
                validated = validated_http_url(value)
                if validated is not None:
                    return validated
        return None

    def status_of(self, query_json):
        value = self.task_from(query_json).get("Status")
        return sanitize_text(value, 128) if isinstance(value, str) else None

    def is_terminal(self, query_json):
        status = self.status_of(query_json)
        return (status is None or
                self._status_category(status) not in ("queued", "running"))

    def finalize(self, task_id, query_json):
        task = self.task_from(query_json)
        status = self.status_of(query_json)
        if not task or status is None:
            return {
                "success": False, "model": self.model_id,
                "task_id": task_id, "status": status, "video_url": None,
                "usage": None,
                "error": ("任务查询响应格式错误：缺少 "
                          "Response.AigcVideoTask 或 Status"),
                "raw": None,
            }
        errcode = task.get("ErrCode", 0)
        category = self._status_category(status)
        output = task.get("Output") if isinstance(task.get("Output"), dict) else {}
        video_url = None
        usage = sanitize_usage(output.get("Usage"))
        if category == "succeeded" and errcode == 0:
            configured_url = self._response_value(
                "video_url", task, query_json,
                predicate=lambda value: validated_http_url(value) is not None)
            video_url = validated_http_url(configured_url) or self.video_url(task)
            if video_url:
                success, error = True, None
            else:
                success, error = False, "任务成功响应缺少视频地址"
        elif category in ("queued", "running"):
            success, error = None, None
        else:
            success = False
            provider_error = self._response_value(
                "error", task, query_json,
                fallback_paths=("Message", "Error.Message", "message"),
                predicate=lambda value: bool(self._safe_error_value(value)))
            safe_errcode = self._safe_error_value(errcode)
            error = (self._safe_error_value(provider_error) or
                     (f"ErrCode={safe_errcode}" if safe_errcode else "任务失败"))
        return {
            "success": success,
            "model": self.model_id,
            "task_id": task_id,
            "status": status,
            "video_url": video_url,
            "usage": usage,
            "error": error,
            "raw": None,
        }


ADAPTER_TYPES = {
    "seedance-v1": SeedanceAdapter,
    "h3-v1": H3Adapter,
}


def build_adapter(name, transport, model):
    try:
        adapter_type = ADAPTER_TYPES[name]
    except KeyError as exc:
        raise AdapterError(f"未知协议适配器: {name}") from exc
    return adapter_type(transport, model)


def _is_url(value):
    return (isinstance(value, str) and
            value.startswith(("http://", "https://")))
