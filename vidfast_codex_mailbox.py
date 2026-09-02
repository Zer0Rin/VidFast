#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Durable local hand-off mailbox between VidFast canvases and Codex.

VidFast only writes requests and imports explicit READY deliveries.  It never
starts Codex, reads Codex internals, or proxies a model request.
"""

import copy
import json
import os
import posixpath
import re
import shutil
import stat
import threading
import time
import uuid
from pathlib import Path, PurePosixPath

from vidfast_canvas_assets import CanvasAssetError, MAX_IMPORT_BYTES
from vidfast_canvas_layout import result_position
from vidfast_canvas_store import CanvasStoreError, ID_RE
from vidfast_safety import sanitize_text


SCHEMA_VERSION = 1
REQUEST_MODES = {"codex_llm", "codex_image", "workflow"}
REQUEST_STATUSES = {
    "waiting_codex", "claimed", "failed", "cancelled", "quarantined",
    "imported",
}
OUTPUT_KINDS = {"text", "image", "video", "audio", "mixed"}
MAX_TEXT_BYTES = 1024 * 1024
MAX_FILES = 20
MAX_TOTAL_BYTES = 500 * 1024 * 1024
MIME_RE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$")


class CodexMailboxError(ValueError):
    """Stable error returned by HTTP and MCP mailbox adapters."""

    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def _new_id():
    return uuid.uuid4().hex


class CodexMailbox:
    """Persist frozen requests and import validated filesystem deliveries."""

    def __init__(self, root, canvas_store, asset_store, clock=time.time,
                 id_factory=_new_id):
        self.root = Path(root)
        self.canvas_store = canvas_store
        self.asset_store = asset_store
        self.clock = clock
        self.id_factory = id_factory
        self.codex_root = self.root / "codex"
        self._lock = threading.RLock()
        self._secure_directory(self.codex_root)

    @staticmethod
    def _public(value):
        return json.loads(json.dumps(
            value, ensure_ascii=False, allow_nan=False))

    @staticmethod
    def _id(value, label):
        if not isinstance(value, str) or ID_RE.fullmatch(value) is None:
            raise CodexMailboxError("invalid_id", f"{label}无效")
        return value

    @staticmethod
    def _secure_directory(path):
        Path(path).mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass

    @staticmethod
    def _restrict_file(path):
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _canvas_root(self, canvas_id):
        return self.codex_root / self._id(canvas_id, "画布 ID")

    def _request_path(self, canvas_id, run_id):
        return (self._canvas_root(canvas_id) / "requests" /
                f"{self._id(run_id, '运行 ID')}.json")

    def _delivery_path(self, canvas_id, run_id):
        return (self._canvas_root(canvas_id) / "deliveries" /
                self._id(run_id, "运行 ID"))

    def _atomic_json(self, path, payload):
        path = Path(path)
        self._secure_directory(path.parent)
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
            self._restrict_file(path)
        finally:
            if descriptor is not None:
                os.close(descriptor)
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def _load_json(self, path, missing_code="request_not_found"):
        try:
            if path.is_symlink() or not path.is_file():
                raise FileNotFoundError
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise CodexMailboxError(missing_code, "Codex 待办不存在", 404) from error
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise CodexMailboxError(
                "mailbox_corrupt", "Codex 待办文件损坏", 500) from error
        if not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION:
            raise CodexMailboxError("mailbox_corrupt", "Codex 待办文件损坏", 500)
        return value

    def _persist_request(self, request):
        request["updated_at"] = int(self.clock())
        self._atomic_json(
            self._request_path(request["canvas_id"], request["run_id"]),
            request,
        )
        return self._public(request)

    def _fresh_run_id(self, canvas_id):
        for _ in range(100):
            run_id = self._id(self.id_factory(), "生成的运行 ID")
            if not self._request_path(canvas_id, run_id).exists():
                return run_id
        raise CodexMailboxError("id_exhausted", "无法生成唯一运行 ID", 500)

    def _asset_metadata(self, canvas, nodes):
        asset_ids = []
        for node in nodes:
            if node.get("type") == "asset" and node.get("data", {}).get("asset_id"):
                asset_ids.append(node["data"]["asset_id"])
        composer = canvas.get("composer")
        if composer:
            asset_ids.extend(composer.get("selected_asset_ids", []))
        result = []
        for asset_id in dict.fromkeys(asset_ids):
            try:
                item = self.asset_store.get(asset_id)
            except CanvasAssetError as error:
                raise CodexMailboxError(error.code, str(error), error.status) from error
            if item["project_id"] != canvas["project_id"]:
                raise CodexMailboxError(
                    "asset_project_mismatch", "待办素材不属于画布项目", 409)
            result.append({key: item[key] for key in (
                "id", "kind", "display_name", "sha256", "size", "mime_type")})
        return result

    @staticmethod
    def _dependency_order(nodes, edges):
        """Return a stable topological order for one frozen subgraph."""
        by_id = {node["id"]: node for node in nodes}
        order_index = {node["id"]: index for index, node in enumerate(nodes)}
        incoming = {node_id: 0 for node_id in by_id}
        outgoing = {node_id: [] for node_id in by_id}
        for edge in edges:
            if edge["source"] in by_id and edge["target"] in by_id:
                outgoing[edge["source"]].append(edge["target"])
                incoming[edge["target"]] += 1
        ready = sorted(
            (node_id for node_id, count in incoming.items() if count == 0),
            key=order_index.get,
        )
        result = []
        while ready:
            node_id = ready.pop(0)
            result.append(copy.deepcopy(by_id[node_id]))
            for target in sorted(outgoing[node_id], key=order_index.get):
                incoming[target] -= 1
                if incoming[target] == 0:
                    ready.append(target)
                    ready.sort(key=order_index.get)
        if len(result) != len(nodes):
            raise CodexMailboxError(
                "workflow_cycle", "待办节点包含循环依赖，请先修正连线", 409)
        return result

    def _write_context(self, canvas_root, request):
        snapshot = request["snapshot"]
        lines = [
            f"# VidFast 画布待办：{snapshot['title']}", "",
            f"- 画布 ID：`{request['canvas_id']}`",
            f"- 运行 ID：`{request['run_id']}`",
            f"- 模式：`{request['mode']}`",
            f"- 冻结修订：`{request['canvas_revision']}`", "",
            "请读取 requests 中对应 JSON，并将产物写入同一运行 ID 的 deliveries 目录。",
            "写完 manifest.json、result.md/文件后，最后创建空的 READY 文件。",
            "VidFast 只会导入 READY 交付；不要修改 requests 文件。", "",
        ]
        composer = snapshot.get("composer")
        if composer and composer.get("prompt"):
            lines.extend(["## 智能画布提示", "", composer["prompt"], ""])
        path = canvas_root / "context.md"
        temporary = Path(str(path) + ".tmp")
        self._secure_directory(path.parent)
        temporary.write_text("\n".join(lines), encoding="utf-8")
        self._restrict_file(temporary)
        os.replace(temporary, path)
        self._restrict_file(path)

    def create_request(self, canvas_id, node_ids, mode, base_revision,
                       composer=None):
        with self._lock:
            canvas_id = self._id(canvas_id, "画布 ID")
            if mode not in REQUEST_MODES:
                raise CodexMailboxError("invalid_mode", "Codex 待办模式无效")
            if type(base_revision) is not int or base_revision < 0:
                raise CodexMailboxError("invalid_revision", "基础修订号无效")
            try:
                canvas = self.canvas_store.get_canvas(canvas_id)
            except CanvasStoreError as error:
                raise CodexMailboxError(error.code, str(error), error.status) from error
            if canvas["revision"] != base_revision:
                raise CodexMailboxError(
                    "canvas_conflict", "画布已更新，请按最新内容重新创建待办", 409)
            if not isinstance(node_ids, list) or len(node_ids) > 500:
                raise CodexMailboxError("invalid_nodes", "待办节点列表无效")
            safe_ids = [self._id(item, "节点 ID") for item in node_ids]
            if len(set(safe_ids)) != len(safe_ids):
                raise CodexMailboxError("invalid_nodes", "待办节点不能重复")
            by_id = {node["id"]: node for node in canvas["nodes"]}
            missing = [item for item in safe_ids if item not in by_id]
            if missing:
                raise CodexMailboxError("node_not_found", "待办节点不存在", 404)
            if composer is not None and composer != canvas.get("composer"):
                raise CodexMailboxError(
                    "canvas_conflict", "智能画布内容尚未保存", 409)
            selected = [copy.deepcopy(by_id[item]) for item in safe_ids]
            selected_set = set(safe_ids)
            edges = [copy.deepcopy(edge) for edge in canvas["edges"]
                     if edge["source"] in selected_set and edge["target"] in selected_set]
            selected = self._dependency_order(selected, edges)
            ordered_ids = [node["id"] for node in selected]
            snapshot = {
                "id": canvas["id"],
                "project_id": canvas["project_id"],
                "title": canvas["title"],
                "kind": canvas["kind"],
                "revision": canvas["revision"],
                "composer": copy.deepcopy(canvas.get("composer")),
                "nodes": selected,
                "edges": edges,
                "assets": self._asset_metadata(canvas, selected),
            }
            run_id = self._fresh_run_id(canvas_id)
            now = int(self.clock())
            request = {
                "schema_version": SCHEMA_VERSION,
                "canvas_id": canvas_id,
                "project_id": canvas["project_id"],
                "run_id": run_id,
                "node_id": ordered_ids[-1] if ordered_ids else None,
                "node_ids": ordered_ids,
                "mode": mode,
                "status": "waiting_codex",
                "canvas_revision": canvas["revision"],
                "snapshot": snapshot,
                "created_at": now,
                "updated_at": now,
                "claimed_at": None,
                "error": None,
                "delivery_result": None,
            }
            canvas_root = self._canvas_root(canvas_id)
            for child in ("requests", "deliveries", "processed", "quarantine"):
                self._secure_directory(canvas_root / child)
            self._atomic_json(self._request_path(canvas_id, run_id), request)
            self._write_context(canvas_root, request)
            return self._public(request)

    def get_request(self, canvas_id, run_id):
        with self._lock:
            return self._public(self._load_json(
                self._request_path(canvas_id, run_id)))

    def list_requests(self, canvas_id=None, status=None):
        with self._lock:
            if status is not None and status not in REQUEST_STATUSES:
                raise CodexMailboxError("invalid_status", "待办状态无效")
            roots = []
            if canvas_id is not None:
                roots = [self._canvas_root(canvas_id) / "requests"]
            elif self.codex_root.exists():
                roots = [item / "requests" for item in self.codex_root.iterdir()
                         if item.is_dir() and not item.is_symlink() and
                         ID_RE.fullmatch(item.name)]
            result = []
            for root in roots:
                if not root.exists() or root.is_symlink():
                    continue
                for path in root.glob("*.json"):
                    item = self._load_json(path)
                    if status is None or item.get("status") == status:
                        result.append(item)
            result.sort(key=lambda item: (
                item.get("created_at", 0), item.get("run_id", "")), reverse=True)
            return self._public(result)

    def claim_request(self, canvas_id, run_id):
        with self._lock:
            request = self._load_json(self._request_path(canvas_id, run_id))
            if request.get("status") == "claimed":
                return self._public(request)
            if request.get("status") not in {"waiting_codex", "failed"}:
                raise CodexMailboxError(
                    "request_not_claimable", "当前待办不能领取", 409)
            request["status"] = "claimed"
            request["claimed_at"] = int(self.clock())
            request["error"] = None
            return self._persist_request(request)

    def fail_request(self, canvas_id, run_id, error):
        with self._lock:
            request = self._load_json(self._request_path(canvas_id, run_id))
            if request.get("status") not in {"waiting_codex", "claimed", "failed"}:
                raise CodexMailboxError("request_not_failable", "当前待办不能标记失败", 409)
            if not isinstance(error, str) or not error.strip():
                raise CodexMailboxError("invalid_error", "失败原因不能为空")
            request["status"] = "failed"
            request["error"] = sanitize_text(error, 2048)
            return self._persist_request(request)

    def cancel_request(self, canvas_id, run_id):
        with self._lock:
            request = self._load_json(self._request_path(canvas_id, run_id))
            if request.get("status") == "cancelled":
                return self._public(request)
            if request.get("status") not in {"waiting_codex", "claimed", "failed"}:
                raise CodexMailboxError("request_not_cancellable", "当前待办不能取消", 409)
            request["status"] = "cancelled"
            request["error"] = None
            return self._persist_request(request)

    @staticmethod
    def _safe_relative(value):
        if not isinstance(value, str) or not value or "\\" in value:
            raise CodexMailboxError("delivery_unsafe_path", "交付文件路径不安全")
        pure = PurePosixPath(value)
        if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
            raise CodexMailboxError("delivery_unsafe_path", "交付文件路径不安全")
        normalized = posixpath.normpath(value)
        if normalized != value or normalized.startswith("../"):
            raise CodexMailboxError("delivery_unsafe_path", "交付文件路径不安全")
        return pure

    @staticmethod
    def _regular_file(path, code="delivery_unsafe_path"):
        try:
            mode = path.lstat().st_mode
        except OSError as error:
            raise CodexMailboxError("delivery_file_missing", "交付文件不存在") from error
        if not stat.S_ISREG(mode):
            raise CodexMailboxError(code, "交付文件必须是普通文件")

    def _read_manifest(self, delivery):
        if delivery.is_symlink() or not delivery.is_dir():
            raise CodexMailboxError("delivery_unsafe_path", "交付目录不安全")
        ready = delivery / "READY"
        if not ready.exists():
            raise CodexMailboxError("delivery_not_ready", "交付尚未 READY", 409)
        self._regular_file(ready)
        manifest_path = delivery / "manifest.json"
        self._regular_file(manifest_path)
        try:
            if manifest_path.stat().st_size > 1024 * 1024:
                raise CodexMailboxError("delivery_manifest_invalid", "交付清单过大")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except CodexMailboxError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise CodexMailboxError("delivery_manifest_invalid", "交付清单无效") from error
        fields = {"schema_version", "canvas_id", "node_id", "run_id",
                  "output_kind", "text_file", "files", "summary", "created_at"}
        if not isinstance(manifest, dict) or set(manifest) != fields:
            raise CodexMailboxError("delivery_manifest_invalid", "交付清单字段无效")
        if manifest.get("schema_version") != SCHEMA_VERSION:
            raise CodexMailboxError("delivery_manifest_invalid", "交付清单版本无效")
        if manifest.get("output_kind") not in OUTPUT_KINDS:
            raise CodexMailboxError("delivery_manifest_invalid", "交付结果类型无效")
        if not isinstance(manifest.get("summary"), str):
            raise CodexMailboxError("delivery_manifest_invalid", "交付摘要无效")
        if type(manifest.get("created_at")) is not int or manifest["created_at"] < 0:
            raise CodexMailboxError("delivery_manifest_invalid", "交付时间无效")
        files = manifest.get("files")
        if not isinstance(files, list) or len(files) > MAX_FILES:
            raise CodexMailboxError("delivery_manifest_invalid", "交付文件列表无效")
        return manifest

    def _resolve_delivery_file(self, delivery, relative):
        pure = self._safe_relative(relative)
        current = delivery
        for part in pure.parts:
            current = current / part
            try:
                mode = current.lstat().st_mode
            except OSError as error:
                raise CodexMailboxError(
                    "delivery_file_missing", "交付文件不存在") from error
            if stat.S_ISLNK(mode):
                raise CodexMailboxError("delivery_unsafe_path", "交付文件路径不安全")
        self._regular_file(current)
        try:
            current.resolve(strict=True).relative_to(delivery.resolve(strict=True))
        except (OSError, ValueError) as error:
            raise CodexMailboxError("delivery_unsafe_path", "交付文件路径不安全") from error
        return current

    def _validate_delivery(self, request, delivery):
        manifest = self._read_manifest(delivery)
        if (manifest["canvas_id"] != request["canvas_id"] or
                manifest["run_id"] != request["run_id"] or
                manifest["node_id"] != request.get("node_id")):
            raise CodexMailboxError("delivery_identity_mismatch", "交付与待办不匹配", 409)
        text = ""
        if manifest["text_file"] is not None:
            path = self._resolve_delivery_file(delivery, manifest["text_file"])
            if path.stat().st_size > MAX_TEXT_BYTES:
                raise CodexMailboxError("delivery_text_too_large", "交付文本过大")
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as error:
                raise CodexMailboxError("delivery_text_invalid", "交付文本不是 UTF-8") from error
        prepared = []
        seen = set()
        total = 0
        for item in manifest["files"]:
            if not isinstance(item, dict) or set(item) != {"path", "mime_type"}:
                raise CodexMailboxError("delivery_manifest_invalid", "交付文件字段无效")
            relative = str(self._safe_relative(item["path"]))
            if relative in seen:
                raise CodexMailboxError("delivery_manifest_invalid", "交付文件不能重复")
            seen.add(relative)
            mime_type = item["mime_type"]
            if not isinstance(mime_type, str) or MIME_RE.fullmatch(mime_type.lower()) is None:
                raise CodexMailboxError("delivery_manifest_invalid", "交付 MIME 类型无效")
            path = self._resolve_delivery_file(delivery, relative)
            size = path.stat().st_size
            if size <= 0 or size > MAX_IMPORT_BYTES:
                raise CodexMailboxError("delivery_file_size", "交付文件大小无效")
            total += size
            if total > MAX_TOTAL_BYTES:
                raise CodexMailboxError("delivery_too_large", "交付文件总量过大")
            prepared.append((path, PurePosixPath(relative).name, mime_type.lower()))
        if not text and not prepared:
            raise CodexMailboxError("delivery_empty", "交付内容为空")
        return manifest, text, prepared

    def _quarantine(self, request, delivery, error):
        request["status"] = "quarantined"
        request["error"] = sanitize_text(str(error), 2048)
        self._persist_request(request)
        if delivery.exists() or delivery.is_symlink():
            target_root = self._canvas_root(request["canvas_id"]) / "quarantine"
            self._secure_directory(target_root)
            target = target_root / request["run_id"]
            if not target.exists() and not target.is_symlink():
                try:
                    os.replace(delivery, target)
                except OSError:
                    pass

    def _append_result(self, request, manifest, text, asset_ids):
        try:
            canvas = self.canvas_store.get_canvas(request["canvas_id"])
        except CanvasStoreError:
            return False
        source_id = request.get("node_id")
        source = next((node for node in canvas["nodes"]
                       if node["id"] == source_id), None)
        if source_id is not None and source is None:
            return False
        result_id = f"result-{request['run_id']}"
        if any(node["id"] == result_id for node in canvas["nodes"]):
            return True
        result = {
            "id": result_id,
            "type": "result",
            "position": (result_position(canvas["nodes"], source["position"])
                         if source else result_position(canvas["nodes"],
                                                        {"x": -240, "y": 80})),
            "data": {
                "run_id": request["run_id"],
                "source": "codex",
                "output_kind": manifest["output_kind"],
                "text": text,
                "asset_ids": asset_ids,
                "summary": sanitize_text(manifest["summary"], 1024),
                "status": "completed",
                "completed_at": int(self.clock()),
            },
        }
        document = {
            "title": canvas["title"],
            "composer": copy.deepcopy(canvas.get("composer")),
            "nodes": canvas["nodes"] + [result],
            "edges": canvas["edges"] + ([{
                "id": f"edge-{request['run_id']}",
                "source": source_id,
                "target": result_id,
            }] if source else []),
            "viewport": canvas["viewport"],
        }
        try:
            self.canvas_store.save_canvas(
                canvas["id"], canvas["revision"], document)
        except CanvasStoreError as error:
            if error.code == "canvas_conflict":
                return self._append_result(request, manifest, text, asset_ids)
            raise
        return True

    def publish_delivery(self, canvas_id, run_id):
        with self._lock:
            request = self._load_json(self._request_path(canvas_id, run_id))
            if request.get("status") == "imported":
                result = copy.deepcopy(request.get("delivery_result"))
                result["created"] = False
                return self._public(result)
            delivery = self._delivery_path(canvas_id, run_id)
            if request.get("status") == "cancelled":
                error = CodexMailboxError(
                    "request_cancelled_delivery", "已取消待办的迟到交付已隔离", 409)
                self._quarantine(request, delivery, error)
                raise error
            if request.get("status") not in {"waiting_codex", "claimed", "failed"}:
                raise CodexMailboxError("request_not_publishable", "当前待办不能发布", 409)
            try:
                manifest, text, prepared = self._validate_delivery(request, delivery)
            except CodexMailboxError as error:
                if error.code != "delivery_not_ready":
                    self._quarantine(request, delivery, error)
                raise
            asset_ids = []
            try:
                for path, filename, mime_type in prepared:
                    asset = self.asset_store.import_bytes(
                        request["project_id"], filename, mime_type,
                        path.read_bytes())
                    asset_ids.append(asset["id"])
                attached = self._append_result(
                    request, manifest, text, asset_ids)
            except (CanvasAssetError, CanvasStoreError, OSError) as error:
                wrapped = CodexMailboxError(
                    getattr(error, "code", "delivery_import_failed"),
                    str(error), getattr(error, "status", 500))
                self._quarantine(request, delivery, wrapped)
                raise wrapped from error
            result = {
                "run_id": request["run_id"],
                "canvas_id": request["canvas_id"],
                "node_id": request.get("node_id"),
                "output_kind": manifest["output_kind"],
                "text": text,
                "asset_ids": asset_ids,
                "summary": sanitize_text(manifest["summary"], 1024),
                "attached": attached,
                "created": True,
                "imported_at": int(self.clock()),
            }
            request["status"] = "imported"
            request["error"] = None
            request["delivery_result"] = copy.deepcopy(result)
            self._persist_request(request)
            processed_root = self._canvas_root(canvas_id) / "processed"
            self._secure_directory(processed_root)
            processed = processed_root / run_id
            if delivery.exists() and not processed.exists():
                try:
                    os.replace(delivery, processed)
                except OSError:
                    pass
            return self._public(result)

    def list_unattached(self, canvas_id=None):
        values = []
        for request in self.list_requests(canvas_id=canvas_id, status="imported"):
            result = request.get("delivery_result")
            if isinstance(result, dict) and result.get("attached") is False:
                values.append(copy.deepcopy(result))
        return self._public(values)

    def recover_ready_deliveries(self):
        recovered = []
        with self._lock:
            if not self.codex_root.exists():
                return recovered
            candidates = []
            for canvas_root in self.codex_root.iterdir():
                deliveries = canvas_root / "deliveries"
                if (not ID_RE.fullmatch(canvas_root.name) or
                        not deliveries.is_dir() or deliveries.is_symlink()):
                    continue
                for delivery in deliveries.iterdir():
                    if (ID_RE.fullmatch(delivery.name) and delivery.is_dir() and
                            not delivery.is_symlink() and (delivery / "READY").exists()):
                        candidates.append((canvas_root.name, delivery.name))
            for canvas_id, run_id in candidates:
                try:
                    recovered.append(self.publish_delivery(canvas_id, run_id))
                except CodexMailboxError:
                    continue
        return recovered


__all__ = ["CodexMailbox", "CodexMailboxError", "REQUEST_MODES", "REQUEST_STATUSES"]
