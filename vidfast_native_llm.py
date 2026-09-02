#!/usr/bin/env python3
"""OpenAI-compatible native LLM execution for VidFast canvases."""

import base64
import copy
import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from vidfast_canvas_assets import CanvasAssetError
from vidfast_canvas_layout import result_position
from vidfast_canvas_store import CanvasStoreError, ID_RE
from vidfast_safety import sanitize_text


KEYCHAIN_SERVICE = "com.vidfast.canvas.llm"
KEYCHAIN_ACCOUNT = "api-key"
KEY_ENV = "VIDFAST_LLM_API_KEY"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MODEL_RE = re.compile(r"^[^\x00-\x20\x7f]{1,128}$")


class NativeLLMError(ValueError):
    """Stable, browser-safe native LLM error."""

    def __init__(self, code, message, status=400, latest=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.latest = copy.deepcopy(latest)


def load_native_llm_key():
    value = str(os.environ.get(KEY_ENV) or "").strip()
    if value:
        return value
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-w", "-s", KEYCHAIN_SERVICE,
             "-a", KEYCHAIN_ACCOUNT],
            capture_output=True, text=True, check=False, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def save_native_llm_key(value):
    value = str(value or "").strip()
    if not value:
        raise NativeLLMError("invalid_llm_config", "LLM API Key 不能为空")
    try:
        result = subprocess.run(
            ["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE,
             "-a", KEYCHAIN_ACCOUNT, "-w", value],
            capture_output=True, text=True, check=False, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise NativeLLMError(
            "llm_key_save_failed", "无法保存 LLM API Key 到系统钥匙串", 500
        ) from error
    if result.returncode != 0:
        raise NativeLLMError(
            "llm_key_save_failed", "无法保存 LLM API Key 到系统钥匙串", 500)


def _default_transport(url, headers, payload, timeout):
    request = Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST")
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        detail = error.read(8192).decode("utf-8", "replace").strip()
        raise NativeLLMError(
            "llm_upstream_error",
            f"LLM 平台返回错误（{error.code}）：{detail or error.reason}",
            502,
        ) from error
    except (URLError, TimeoutError, OSError) as error:
        raise NativeLLMError(
            "llm_unavailable", f"无法连接 LLM 平台：{error}", 502) from error
    if len(raw) > MAX_RESPONSE_BYTES:
        raise NativeLLMError("llm_response_too_large", "LLM 回复过大", 502)
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise NativeLLMError("llm_invalid_response", "LLM 平台返回的不是有效 JSON", 502) from error
    if not isinstance(value, dict):
        raise NativeLLMError("llm_invalid_response", "LLM 平台回复格式无效", 502)
    return value


def _new_id():
    return uuid.uuid4().hex


class NativeLLMService:
    """Persist one provider configuration and append native text runs."""

    def __init__(self, root, canvas_store, asset_store,
                 key_loader=load_native_llm_key, key_saver=save_native_llm_key,
                 transport=_default_transport, clock=time.time,
                 id_factory=_new_id, timeout=180):
        self.root = Path(root)
        self.config_path = self.root / "provider.json"
        self.canvas_store = canvas_store
        self.asset_store = asset_store
        self.key_loader = key_loader
        self.key_saver = key_saver
        self.transport = transport
        self.clock = clock
        self.id_factory = id_factory
        self.timeout = timeout

    @staticmethod
    def _invalid(message):
        raise NativeLLMError("invalid_llm_config", message)

    @staticmethod
    def _base_url(value):
        value = str(value or "").strip().rstrip("/")
        try:
            parsed = urlsplit(value)
        except ValueError as error:
            raise NativeLLMError("invalid_llm_config", "LLM Base URL 无效") from error
        if (parsed.scheme not in {"http", "https"} or not parsed.netloc or
                parsed.query or parsed.fragment or parsed.username or parsed.password):
            raise NativeLLMError(
                "invalid_llm_config", "LLM Base URL 必须是 http(s) 服务地址")
        return value

    @staticmethod
    def _models(values):
        if not isinstance(values, list) or not values or len(values) > 100:
            raise NativeLLMError("invalid_llm_config", "聊天模型列表必须包含 1–100 项")
        result = []
        for value in values:
            model = str(value or "").strip()
            if MODEL_RE.fullmatch(model) is None:
                raise NativeLLMError("invalid_llm_config", "聊天模型名称无效")
            if model not in result:
                result.append(model)
        return result

    def _read(self):
        if not self.config_path.is_file():
            return {"name": "原生 LLM", "base_url": "", "models": [],
                    "default_model": ""}
        try:
            value = json.loads(self.config_path.read_text("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise NativeLLMError("llm_config_corrupt", "LLM 平台配置损坏", 500) from error
        if not isinstance(value, dict) or set(value) != {
                "name", "base_url", "models", "default_model"}:
            raise NativeLLMError("llm_config_corrupt", "LLM 平台配置损坏", 500)
        return value

    def _write(self, value):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, temporary = tempfile.mkstemp(
            prefix="provider-", suffix=".tmp", dir=str(self.root))
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                descriptor = -1
                json.dump(value, target, ensure_ascii=False, indent=2, allow_nan=False)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self.config_path)
            os.chmod(self.config_path, 0o600)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def public_config(self):
        value = copy.deepcopy(self._read())
        value["configured"] = bool(str(self.key_loader() or "").strip())
        return value

    def configure(self, payload):
        if not isinstance(payload, dict) or set(payload) - {
                "name", "base_url", "models", "default_model", "api_key"}:
            self._invalid("LLM 平台配置字段无效")
        name = re.sub(r"\s+", " ", str(payload.get("name") or "").strip())[:60]
        if not name:
            self._invalid("LLM 平台名称不能为空")
        base_url = self._base_url(payload.get("base_url"))
        models = self._models(payload.get("models"))
        default_model = str(payload.get("default_model") or "").strip()
        if default_model not in models:
            self._invalid("默认聊天模型必须在模型列表中")
        key = str(payload.get("api_key") or "").strip()
        if key:
            self.key_saver(key)
        elif not str(self.key_loader() or "").strip():
            self._invalid("首次配置时 LLM API Key 不能为空")
        self._write({
            "name": name, "base_url": base_url, "models": models,
            "default_model": default_model,
        })
        return self.public_config()

    @staticmethod
    def _endpoint(base_url):
        if base_url.endswith("/chat/completions"):
            return base_url
        if base_url.endswith("/v1"):
            return f"{base_url}/chat/completions"
        return f"{base_url}/v1/chat/completions"

    @staticmethod
    def _text_from_response(raw):
        value = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        choices = value.get("choices") if isinstance(value, dict) else None
        if not isinstance(choices, list) or not choices:
            raise NativeLLMError("llm_invalid_response", "LLM 回复缺少 choices", 502)
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            text = "".join(
                str(part.get("text") or "") for part in content
                if isinstance(part, dict) and part.get("type") in {"text", "output_text"}
            ).strip()
        else:
            text = ""
        if not text:
            raise NativeLLMError("llm_empty_response", "LLM 平台返回了空回复", 502)
        return sanitize_text(text, 65536)

    @staticmethod
    def _document(canvas):
        return {
            "title": canvas["title"], "composer": copy.deepcopy(canvas["composer"]),
            "nodes": copy.deepcopy(canvas["nodes"]),
            "edges": copy.deepcopy(canvas["edges"]),
            "viewport": copy.deepcopy(canvas["viewport"]),
        }

    @staticmethod
    def _node_map(canvas):
        return {node["id"]: node for node in canvas["nodes"]}

    def _asset_part(self, asset_id, project_id):
        try:
            asset = self.asset_store.get(asset_id)
            path, mime = self.asset_store.resolve_content(asset_id)
        except CanvasAssetError as error:
            raise NativeLLMError(error.code, str(error), error.status) from error
        if asset["project_id"] != project_id or asset["kind"] != "image":
            raise NativeLLMError("invalid_llm_input", "原生 LLM 参考素材必须是当前项目图片")
        if path.stat().st_size > MAX_IMAGE_BYTES:
            raise NativeLLMError("invalid_llm_input", "原生 LLM 参考图片不能超过 20 MB")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}

    def _node_input(self, canvas, node_id):
        nodes = self._node_map(canvas)
        node = nodes.get(node_id)
        if node is None or node.get("type") != "llm":
            raise NativeLLMError("llm_node_not_found", "LLM 节点不存在", 404)
        incoming = sorted(
            (edge for edge in canvas["edges"] if edge.get("target") == node_id),
            key=lambda item: item["id"])
        texts = []
        images = []
        for edge in incoming:
            source = nodes.get(edge.get("source"))
            if source is None:
                raise NativeLLMError("invalid_llm_input", "LLM 连线引用了不存在的节点")
            handle = edge.get("targetHandle")
            if handle == "prompt":
                if source["type"] == "prompt":
                    value = source.get("data", {}).get("text")
                elif source["type"] == "llm":
                    value = source.get("data", {}).get("output_text")
                elif source["type"] == "result":
                    value = source.get("data", {}).get("text")
                else:
                    value = ""
                if value:
                    texts.append(str(value).strip())
            elif handle == "reference_image" and source["type"] == "asset":
                images.append(self._asset_part(
                    source.get("data", {}).get("asset_id"), canvas["project_id"]))
        own = str(node.get("data", {}).get("prompt") or "").strip()
        if own:
            texts.append(own)
        return node, "\n\n".join(value for value in texts if value), images

    def _composer_input(self, canvas):
        composer = canvas.get("composer")
        if not isinstance(composer, dict) or composer.get("mode") != "vidfast_llm":
            raise NativeLLMError("invalid_llm_input", "智能画布未选择 VidFast LLM")
        prompt = str(composer.get("prompt") or "").strip()
        images = [self._asset_part(asset_id, canvas["project_id"])
                  for asset_id in composer.get("selected_asset_ids", [])]
        return composer, prompt, images

    @staticmethod
    def _parameters(values):
        values = values if isinstance(values, dict) else {}
        result = {}
        if "temperature" in values:
            temperature = values["temperature"]
            if type(temperature) not in {int, float} or not 0 <= temperature <= 2:
                raise NativeLLMError("invalid_llm_input", "temperature 必须在 0–2 之间")
            result["temperature"] = temperature
        if "max_tokens" in values:
            maximum = values["max_tokens"]
            if type(maximum) is not int or not 1 <= maximum <= 131072:
                raise NativeLLMError("invalid_llm_input", "max_tokens 必须在 1–131072 之间")
            result["max_tokens"] = maximum
        return result

    def run(self, canvas_id, node_id=None):
        if not isinstance(canvas_id, str) or ID_RE.fullmatch(canvas_id) is None:
            raise NativeLLMError("invalid_llm_input", "画布 ID 无效")
        try:
            canvas = self.canvas_store.get_canvas(canvas_id)
        except CanvasStoreError as error:
            raise NativeLLMError(error.code, str(error), error.status, error.latest) from error
        config = self._read()
        key = str(self.key_loader() or "").strip()
        if not config.get("base_url") or not config.get("models") or not key:
            raise NativeLLMError("llm_not_configured", "请先配置原生 LLM 平台", 409)
        if node_id is None:
            source, prompt, image_parts = self._composer_input(canvas)
            parameters = source.get("parameters", {})
            system_prompt = str(parameters.get("system_prompt") or "").strip()
            model = str(parameters.get("model") or config["default_model"]).strip()
            source_position = None
        else:
            source, prompt, image_parts = self._node_input(canvas, node_id)
            parameters = source.get("data", {}).get("parameters", {})
            system_prompt = str(source.get("data", {}).get("system_prompt") or "").strip()
            model = str(source.get("data", {}).get("model") or config["default_model"]).strip()
            source_position = source.get("position")
        if not prompt:
            raise NativeLLMError("invalid_llm_input", "LLM 提示词不能为空")
        if model not in config["models"]:
            raise NativeLLMError("invalid_llm_input", "所选 LLM 模型不在已配置列表中")
        user_content = ([{"type": "text", "text": prompt}] + image_parts
                        if image_parts else prompt)
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_content})
        request_payload = {
            "model": model, "messages": messages,
            **self._parameters(parameters),
        }
        run_id = self.id_factory()
        raw = self.transport(
            self._endpoint(config["base_url"]),
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
             "Accept": "application/json"},
            request_payload, self.timeout)
        text = self._text_from_response(raw)
        result_node_id = self.id_factory()

        latest = self.canvas_store.get_canvas(canvas_id)
        document = self._document(latest)
        source_node = next(
            (item for item in document["nodes"] if item["id"] == node_id), None)
        if source_node is not None and source_node["type"] == "llm":
            source_node["data"].update({
                "run_id": run_id, "status": "succeeded", "output_text": text,
            })
        if source_position:
            position = result_position(document["nodes"], source_position)
        else:
            position = result_position(document["nodes"], {"x": -240, "y": 80})
        document["nodes"].append({
            "id": result_node_id, "type": "result", "position": position,
            "data": {
                "run_id": run_id, "completed_at": int(self.clock()),
                "source": "native_llm", "output_kind": "text", "text": text,
                "summary": f"{config['name']} · {model}", "status": "succeeded",
            },
        })
        if source_node is not None and source_node["type"] == "llm":
            document["edges"].append({
                "id": f"edge-{result_node_id}",
                "source": source_node["id"], "target": result_node_id,
                "sourceHandle": "text", "targetHandle": "video_result",
            })
        try:
            saved = self.canvas_store.save_canvas(
                canvas_id, latest["revision"], document)
        except CanvasStoreError as error:
            raise NativeLLMError(error.code, str(error), error.status, error.latest) from error
        return {
            "run_id": run_id, "result_node_id": result_node_id,
            "text": text, "model": model, "canvas": saved,
            "usage": raw.get("usage") if isinstance(raw.get("usage"), dict) else None,
        }


__all__ = [
    "NativeLLMError", "NativeLLMService", "load_native_llm_key",
    "save_native_llm_key",
]
