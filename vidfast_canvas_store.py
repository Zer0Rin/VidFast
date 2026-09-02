#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VidFast 原生画布的版本化、本地、原子项目仓库。"""

import copy
import json
import math
import os
import re
import threading
import time
import uuid
from pathlib import Path

from vidfast_safety import sanitize_text


SCHEMA_VERSION = 2
LEGACY_SCHEMA_VERSION = 1
CANVAS_KINDS = {"classic", "smart"}
CODEX_BINDING_STATUSES = {"unbound", "prompt_ready", "handed_off"}
COMPOSER_MODES = {
    "codex_llm", "codex_image", "vidfast_llm", "vidfast_video", "comfyui",
}
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
NODE_TYPES = {
    "asset", "prompt", "llm", "image_generation", "video_generation",
    "comfyui", "group", "loop", "result",
}
NODE_DATA_FIELDS = {
    "asset": {"asset_id", "display_name", "kind"},
    "prompt": {"text"},
    "llm": {
        "prompt", "system_prompt", "model", "parameters", "run_id", "status",
        "output_text",
    },
    "image_generation": {
        "prompt", "model", "parameters", "run_id", "status",
    },
    "video_generation": {
        "model_id", "parameters", "save_name", "run_id", "task_id", "status",
    },
    "comfyui": {"workflow_id", "parameters", "run_id", "status"},
    "group": {"label", "color"},
    "loop": {"iterations", "label"},
    "result": {
        "run_id", "task_id", "media_url", "completed_at", "source",
        "output_kind", "text", "asset_ids", "summary", "status",
    },
}
_SENSITIVE_PARAMETER_PARTS = {
    "api_key", "apikey", "authorization", "credential", "password",
    "secret", "signed_url", "token", "path", "private_key",
}


class CanvasStoreError(ValueError):
    """A stable, API-ready canvas storage error."""

    def __init__(self, code, message, status=400, latest=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.latest = copy.deepcopy(latest)


def _new_id():
    return uuid.uuid4().hex


class CanvasStore:
    """Thread-safe project and canvas persistence rooted in one directory."""

    def __init__(self, root, clock=time.time, id_factory=_new_id):
        self.root = Path(root)
        self.clock = clock
        self.id_factory = id_factory
        self.projects_path = self.root / "projects.json"
        self.canvases_root = self.root / "canvases"
        self.trash_canvases_root = self.root / "trash" / "canvases"
        self._lock = threading.RLock()
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            self._projects = self._load_or_create_projects()
            self._projects_signature = self._file_signature(self.projects_path)

    @staticmethod
    def _file_signature(path):
        try:
            stat_result = Path(path).stat()
            return stat_result.st_mtime_ns, stat_result.st_size
        except OSError:
            return None

    @staticmethod
    def _public(value):
        return json.loads(json.dumps(
            value, ensure_ascii=False, allow_nan=False))

    @staticmethod
    def _validate_id(value, label="ID"):
        if not isinstance(value, str) or not ID_RE.fullmatch(value):
            raise CanvasStoreError("invalid_id", f"{label} 无效")
        return value

    @staticmethod
    def _validate_name(value, label, maximum):
        if not isinstance(value, str):
            raise CanvasStoreError("invalid_name", f"{label}必须是文本")
        value = value.strip()
        if not value or len(value) > maximum:
            raise CanvasStoreError(
                "invalid_name", f"{label}长度必须为 1–{maximum} 个字符")
        return value

    @staticmethod
    def _finite_number(value, label):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise CanvasStoreError("invalid_canvas", f"{label}必须是有限数字")
        if not math.isfinite(value):
            raise CanvasStoreError("invalid_canvas", f"{label}必须是有限数字")
        return value

    @staticmethod
    def _restrict_permissions(path):
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _atomic_json(self, path, payload):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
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
            self._restrict_permissions(path)
        finally:
            if descriptor is not None:
                os.close(descriptor)
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def _corrupt_backup(self, path):
        stamp = int(self.clock())
        backup = path.with_name(
            f"{path.stem}.corrupt-{stamp}{path.suffix}")
        os.replace(path, backup)
        self._restrict_permissions(backup)
        return backup

    def _load_json(self, path, corrupt_code, corrupt_message,
                   unsupported_code, kind, accepted_versions=None):
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            try:
                self._corrupt_backup(path)
            except OSError:
                pass
            raise CanvasStoreError(
                corrupt_code, corrupt_message, 500) from error
        if not isinstance(data, dict):
            try:
                self._corrupt_backup(path)
            except OSError:
                pass
            raise CanvasStoreError(corrupt_code, corrupt_message, 500)
        accepted = ({SCHEMA_VERSION} if accepted_versions is None
                    else set(accepted_versions))
        if data.get("schema_version") not in accepted:
            raise CanvasStoreError(
                unsupported_code,
                f"不支持的{kind}数据版本：{data.get('schema_version')!r}",
                409,
            )
        return data

    def _load_or_create_projects(self):
        if not self.projects_path.exists():
            now = int(self.clock())
            projects = [{
                "id": "default",
                "name": "默认项目",
                "created_at": now,
                "updated_at": now,
                "deleted_at": None,
            }]
            self._atomic_json(self.projects_path, {
                "schema_version": SCHEMA_VERSION,
                "projects": projects,
            })
            return projects
        data = self._load_json(
            self.projects_path,
            "projects_corrupt",
            "项目索引文件损坏，原文件已备份",
            "unsupported_projects_schema",
            "项目",
            accepted_versions={LEGACY_SCHEMA_VERSION, SCHEMA_VERSION},
        )
        needs_migration = data.get("schema_version") == LEGACY_SCHEMA_VERSION
        projects = data.get("projects")
        if not isinstance(projects, list):
            try:
                self._corrupt_backup(self.projects_path)
            except OSError:
                pass
            raise CanvasStoreError(
                "projects_corrupt", "项目索引文件损坏，原文件已备份", 500)
        validated = []
        try:
            for item in projects:
                if not isinstance(item, dict):
                    raise ValueError("project must be an object")
                project_id = self._validate_id(item.get("id"), "项目 ID")
                name = self._validate_name(item.get("name"), "项目名", 60)
                created_at = item.get("created_at")
                updated_at = item.get("updated_at")
                deleted_at = item.get("deleted_at")
                for value in (created_at, updated_at):
                    if type(value) is not int or value < 0:
                        raise ValueError("invalid project timestamp")
                if deleted_at is not None and (
                        type(deleted_at) is not int or deleted_at < 0):
                    raise ValueError("invalid project deletion timestamp")
                validated.append({
                    "id": project_id, "name": name,
                    "created_at": created_at, "updated_at": updated_at,
                    "deleted_at": deleted_at,
                })
            if len({item["id"] for item in validated}) != len(validated):
                raise ValueError("duplicate project ID")
            default = next(
                (item for item in validated if item["id"] == "default"), None)
            if default is None or default["deleted_at"] is not None:
                raise ValueError("missing live default project")
        except (CanvasStoreError, ValueError, TypeError) as error:
            try:
                self._corrupt_backup(self.projects_path)
            except OSError:
                pass
            raise CanvasStoreError(
                "projects_corrupt", "项目索引文件损坏，原文件已备份", 500
            ) from error
        if needs_migration:
            self._atomic_json(self.projects_path, {
                "schema_version": SCHEMA_VERSION,
                "projects": validated,
            })
        return validated

    def _persist_projects(self):
        self._atomic_json(self.projects_path, {
            "schema_version": SCHEMA_VERSION,
            "projects": self._projects,
        })
        self._projects_signature = self._file_signature(self.projects_path)

    def _refresh_projects_if_changed(self):
        signature = self._file_signature(self.projects_path)
        if signature != self._projects_signature:
            self._projects = self._load_or_create_projects()
            self._projects_signature = self._file_signature(self.projects_path)

    def _project(self, project_id, deleted=None):
        self._refresh_projects_if_changed()
        self._validate_id(project_id, "项目 ID")
        for project in self._projects:
            if project["id"] != project_id:
                continue
            is_deleted = project["deleted_at"] is not None
            if deleted is None or is_deleted is deleted:
                return project
        raise CanvasStoreError("project_not_found", "项目不存在", 404)

    def _fresh_id(self, existing):
        for _ in range(100):
            value = self._validate_id(self.id_factory(), "生成的 ID")
            if value not in existing:
                return value
        raise CanvasStoreError("id_exhausted", "无法生成唯一 ID", 500)

    def list_projects(self, deleted=False):
        with self._lock:
            self._refresh_projects_if_changed()
            return self._public([
                item for item in self._projects
                if (item["deleted_at"] is not None) is deleted
            ])

    def create_project(self, name):
        with self._lock:
            self._refresh_projects_if_changed()
            name = self._validate_name(name, "项目名", 60)
            project_id = self._fresh_id({item["id"] for item in self._projects})
            now = int(self.clock())
            project = {
                "id": project_id, "name": name,
                "created_at": now, "updated_at": now, "deleted_at": None,
            }
            self._projects.append(project)
            self._persist_projects()
            return self._public(project)

    def rename_project(self, project_id, name):
        with self._lock:
            project = self._project(project_id, deleted=False)
            project["name"] = self._validate_name(name, "项目名", 60)
            project["updated_at"] = int(self.clock())
            self._persist_projects()
            return self._public(project)

    def trash_project(self, project_id):
        with self._lock:
            if project_id == "default":
                raise CanvasStoreError(
                    "default_project_protected", "默认项目不能移入回收站", 409)
            project = self._project(project_id, deleted=False)
            if self.list_canvases(project_id=project_id):
                raise CanvasStoreError(
                    "project_not_empty", "项目仍包含画布，不能移入回收站", 409)
            now = int(self.clock())
            project["deleted_at"] = now
            project["updated_at"] = now
            self._persist_projects()
            return self._public(project)

    def restore_project(self, project_id):
        with self._lock:
            project = self._project(project_id, deleted=True)
            project["deleted_at"] = None
            project["updated_at"] = int(self.clock())
            self._persist_projects()
            return self._public(project)

    def purge_project(self, project_id):
        with self._lock:
            if project_id == "default":
                raise CanvasStoreError(
                    "default_project_protected", "默认项目不能永久删除", 409)
            project = self._project(project_id)
            if (self.list_canvases(project_id=project_id) or
                    self.list_canvases(project_id=project_id, deleted=True)):
                raise CanvasStoreError(
                    "project_not_empty", "项目仍包含画布，不能永久删除", 409)
            if project["deleted_at"] is None:
                raise CanvasStoreError(
                    "project_not_trashed", "请先移入回收站再永久删除", 409)
            self._projects.remove(project)
            self._persist_projects()

    def _canvas_path(self, canvas_id, deleted=False):
        self._validate_id(canvas_id, "画布 ID")
        root = self.trash_canvases_root if deleted else self.canvases_root
        return root / f"{canvas_id}.json"

    def _load_canvas_path(self, path):
        data = self._load_json(
            path,
            "canvas_corrupt",
            "画布文件损坏，原文件已备份",
            "unsupported_canvas_schema",
            "画布",
            accepted_versions={LEGACY_SCHEMA_VERSION, SCHEMA_VERSION},
        )
        needs_migration = data.get("schema_version") == LEGACY_SCHEMA_VERSION
        if needs_migration:
            data = copy.deepcopy(data)
            data["schema_version"] = SCHEMA_VERSION
            data["kind"] = "classic"
            data["codex_binding"] = {
                "status": "unbound",
                "prompt_version": 1,
                "last_handoff_at": None,
            }
            data["composer"] = None
        try:
            validated = self._validate_stored_canvas(data)
            if needs_migration:
                self._atomic_json(path, validated)
            return validated
        except CanvasStoreError as error:
            if error.code == "unsupported_canvas_schema":
                raise
            try:
                self._corrupt_backup(path)
            except OSError:
                pass
            raise CanvasStoreError(
                "canvas_corrupt", "画布文件损坏，原文件已备份", 500
            ) from error

    def _load_canvas(self, canvas_id, deleted=False):
        path = self._canvas_path(canvas_id, deleted=deleted)
        if not path.is_file():
            raise CanvasStoreError("canvas_not_found", "画布不存在", 404)
        return self._load_canvas_path(path)

    def _validate_stored_canvas(self, data):
        self._validate_id(data.get("id"), "画布 ID")
        self._validate_id(data.get("project_id"), "项目 ID")
        title = self._validate_name(data.get("title"), "画布标题", 80)
        revision = data.get("revision")
        if type(revision) is not int or revision < 0:
            raise CanvasStoreError("invalid_canvas", "画布修订号无效")
        for key in ("created_at", "updated_at"):
            value = data.get(key)
            if type(value) is not int or value < 0:
                raise CanvasStoreError("invalid_canvas", "画布时间戳无效")
        deleted_at = data.get("deleted_at")
        if deleted_at is not None and (
                type(deleted_at) is not int or deleted_at < 0):
            raise CanvasStoreError("invalid_canvas", "画布删除时间无效")
        kind = data.get("kind")
        if kind not in CANVAS_KINDS:
            raise CanvasStoreError("invalid_canvas", "画布类型无效")
        codex_binding = self._validate_codex_binding(data.get("codex_binding"))
        document = self._validate_document(data, kind=kind)
        return {
            "schema_version": SCHEMA_VERSION,
            "id": data["id"],
            "project_id": data["project_id"],
            "title": title,
            "kind": kind,
            "codex_binding": codex_binding,
            "composer": document["composer"],
            "revision": revision,
            "nodes": document["nodes"],
            "edges": document["edges"],
            "viewport": document["viewport"],
            "created_at": data["created_at"],
            "updated_at": data["updated_at"],
            "deleted_at": deleted_at,
        }

    def _validate_document(self, document, kind=None):
        if not isinstance(document, dict):
            raise CanvasStoreError("invalid_canvas", "画布文档必须是对象")
        title = self._validate_name(document.get("title"), "画布标题", 80)
        nodes = document.get("nodes")
        edges = document.get("edges")
        viewport = document.get("viewport")
        if not isinstance(nodes, list) or not isinstance(edges, list):
            raise CanvasStoreError("invalid_canvas", "节点和连线必须是数组")
        if len(nodes) > 5000 or len(edges) > 10000:
            raise CanvasStoreError("invalid_canvas", "画布规模超过限制")
        if not isinstance(viewport, dict):
            raise CanvasStoreError("invalid_canvas", "视口必须是对象")
        safe_viewport = {
            key: self._finite_number(viewport.get(key), f"视口 {key}")
            for key in ("x", "y", "zoom")
        }
        if safe_viewport["zoom"] <= 0 or safe_viewport["zoom"] > 8:
            raise CanvasStoreError("invalid_canvas", "视口缩放比例无效")
        composer = self._validate_composer(document.get("composer"))
        if kind == "classic" and composer is not None:
            raise CanvasStoreError(
                "invalid_canvas", "普通画布不能保存智能生成面板")

        safe_nodes = []
        node_ids = set()
        for node in nodes:
            if not isinstance(node, dict):
                raise CanvasStoreError("invalid_canvas", "节点必须是对象")
            node_id = self._validate_id(node.get("id"), "节点 ID")
            if node_id in node_ids:
                raise CanvasStoreError("invalid_canvas", "节点 ID 不能重复")
            node_ids.add(node_id)
            node_type = node.get("type")
            if node_type not in NODE_TYPES:
                raise CanvasStoreError("invalid_canvas", "未知节点类型")
            position = node.get("position")
            if not isinstance(position, dict):
                raise CanvasStoreError("invalid_canvas", "节点位置必须是对象")
            data = node.get("data")
            if not isinstance(data, dict):
                raise CanvasStoreError("invalid_canvas", "节点数据必须是对象")
            safe_data = self._validate_node_data(node_type, data)
            safe_nodes.append({
                "id": node_id,
                "type": node_type,
                "position": {
                    "x": self._finite_number(position.get("x"), "节点 x"),
                    "y": self._finite_number(position.get("y"), "节点 y"),
                },
                "data": safe_data,
            })

        safe_edges = []
        edge_ids = set()
        for edge in edges:
            if not isinstance(edge, dict):
                raise CanvasStoreError("invalid_canvas", "连线必须是对象")
            edge_id = self._validate_id(edge.get("id"), "连线 ID")
            if edge_id in edge_ids:
                raise CanvasStoreError("invalid_canvas", "连线 ID 不能重复")
            edge_ids.add(edge_id)
            source = self._validate_id(edge.get("source"), "起点 ID")
            target = self._validate_id(edge.get("target"), "终点 ID")
            if source not in node_ids or target not in node_ids:
                raise CanvasStoreError("invalid_canvas", "连线引用了不存在的节点")
            safe_edge = {"id": edge_id, "source": source, "target": target}
            for key in ("sourceHandle", "targetHandle"):
                value = edge.get(key)
                if value is not None:
                    safe_edge[key] = self._validate_id(value, key)
            safe_edges.append(safe_edge)
        return {
            "title": title,
            "composer": composer,
            "nodes": safe_nodes,
            "edges": safe_edges,
            "viewport": safe_viewport,
        }

    def _validate_codex_binding(self, value):
        if not isinstance(value, dict):
            raise CanvasStoreError("invalid_canvas", "Codex 绑定状态必须是对象")
        fields = {"status", "prompt_version", "last_handoff_at"}
        if set(value) != fields:
            raise CanvasStoreError("invalid_canvas", "Codex 绑定状态字段无效")
        status = value.get("status")
        if status not in CODEX_BINDING_STATUSES:
            raise CanvasStoreError("invalid_canvas", "Codex 绑定状态无效")
        prompt_version = value.get("prompt_version")
        if type(prompt_version) is not int or prompt_version < 1:
            raise CanvasStoreError("invalid_canvas", "Codex 绑定提示版本无效")
        last_handoff_at = value.get("last_handoff_at")
        if last_handoff_at is not None and (
                type(last_handoff_at) is not int or last_handoff_at < 0):
            raise CanvasStoreError("invalid_canvas", "Codex 最近交接时间无效")
        return {
            "status": status,
            "prompt_version": prompt_version,
            "last_handoff_at": last_handoff_at,
        }

    def _validate_composer(self, value):
        if value is None:
            return None
        if not isinstance(value, dict):
            raise CanvasStoreError("invalid_canvas", "智能生成面板必须是对象")
        fields = {"mode", "prompt", "parameters", "selected_asset_ids"}
        if set(value) != fields:
            raise CanvasStoreError("invalid_canvas", "智能生成面板字段无效")
        mode = value.get("mode")
        if mode not in COMPOSER_MODES:
            raise CanvasStoreError("invalid_canvas", "智能生成模式无效")
        prompt = value.get("prompt")
        if not isinstance(prompt, str):
            raise CanvasStoreError("invalid_canvas", "智能生成提示词必须是文本")
        parameters = value.get("parameters")
        if not isinstance(parameters, dict) or len(parameters) > 100:
            raise CanvasStoreError("invalid_canvas", "智能生成参数必须是对象")
        safe_parameters = {}
        for key, item in parameters.items():
            if (not isinstance(key, str) or ID_RE.fullmatch(key) is None or
                    any(part in key.casefold()
                        for part in _SENSITIVE_PARAMETER_PARTS)):
                raise CanvasStoreError("invalid_canvas", "智能生成参数名无效")
            if isinstance(item, str):
                safe_parameters[key] = sanitize_text(item, 4096)
            elif type(item) in {int, bool}:
                safe_parameters[key] = item
            elif isinstance(item, float) and math.isfinite(item):
                safe_parameters[key] = item
            else:
                raise CanvasStoreError("invalid_canvas", "智能生成参数值无效")
        asset_ids = value.get("selected_asset_ids")
        if not isinstance(asset_ids, list) or len(asset_ids) > 100:
            raise CanvasStoreError("invalid_canvas", "智能生成素材列表无效")
        safe_asset_ids = [
            self._validate_id(item, "素材 ID") for item in asset_ids
        ]
        if len(set(safe_asset_ids)) != len(safe_asset_ids):
            raise CanvasStoreError("invalid_canvas", "智能生成素材不能重复")
        return {
            "mode": mode,
            "prompt": sanitize_text(prompt, 32768),
            "parameters": safe_parameters,
            "selected_asset_ids": safe_asset_ids,
        }

    def _validate_node_data(self, node_type, data):
        unexpected = sorted(set(data) - NODE_DATA_FIELDS[node_type])
        if unexpected:
            raise CanvasStoreError(
                "invalid_canvas", f"{node_type} 节点字段不受支持：{unexpected[0]}")
        safe = {}
        if node_type == "asset":
            if "asset_id" in data:
                safe["asset_id"] = self._validate_id(data["asset_id"], "素材 ID")
            if "display_name" in data:
                if not isinstance(data["display_name"], str):
                    raise CanvasStoreError("invalid_canvas", "素材显示名必须是文本")
                safe["display_name"] = sanitize_text(data["display_name"], 255)
            if "kind" in data:
                if data["kind"] not in {"image", "video", "audio"}:
                    raise CanvasStoreError("invalid_canvas", "素材类型无效")
                safe["kind"] = data["kind"]
        elif node_type == "prompt":
            if "text" in data:
                if not isinstance(data["text"], str):
                    raise CanvasStoreError("invalid_canvas", "提示词必须是文本")
                safe["text"] = sanitize_text(data["text"], 8192)
        elif node_type in {"llm", "image_generation"}:
            for key, maximum in (("prompt", 32768), ("system_prompt", 16384),
                                 ("model", 128), ("status", 64),
                                 ("output_text", 65536)):
                if key in data:
                    if not isinstance(data[key], str):
                        raise CanvasStoreError(
                            "invalid_canvas", f"{node_type} {key} 必须是文本")
                    safe[key] = sanitize_text(data[key], maximum)
            if "parameters" in data:
                safe["parameters"] = self._validate_parameter_map(
                    data["parameters"], "生成参数")
            if "run_id" in data:
                safe["run_id"] = self._validate_id(data["run_id"], "运行 ID")
        elif node_type == "video_generation":
            if "model_id" in data:
                model_id = data["model_id"]
                if (not isinstance(model_id, str) or
                        MODEL_ID_RE.fullmatch(model_id) is None):
                    raise CanvasStoreError("invalid_canvas", "模型 ID 无效")
                safe["model_id"] = model_id
            if "parameters" in data:
                safe["parameters"] = self._validate_parameter_map(
                    data["parameters"], "模型参数")
            for key, maximum in (
                    ("save_name", 255), ("task_id", 256), ("status", 64)):
                if key in data:
                    if not isinstance(data[key], str):
                        raise CanvasStoreError(
                            "invalid_canvas", f"{key} 必须是文本")
                    safe[key] = sanitize_text(data[key], maximum)
            if "run_id" in data:
                safe["run_id"] = self._validate_id(data["run_id"], "运行 ID")
        elif node_type == "comfyui":
            if "workflow_id" in data:
                safe["workflow_id"] = self._validate_id(
                    data["workflow_id"], "工作流 ID")
            if "parameters" in data:
                safe["parameters"] = self._validate_parameter_map(
                    data["parameters"], "ComfyUI 参数")
            if "run_id" in data:
                safe["run_id"] = self._validate_id(data["run_id"], "运行 ID")
            if "status" in data:
                if not isinstance(data["status"], str):
                    raise CanvasStoreError("invalid_canvas", "ComfyUI 状态必须是文本")
                safe["status"] = sanitize_text(data["status"], 64)
        elif node_type == "group":
            for key, maximum in (("label", 120), ("color", 32)):
                if key in data:
                    if not isinstance(data[key], str):
                        raise CanvasStoreError("invalid_canvas", f"分组 {key} 必须是文本")
                    safe[key] = sanitize_text(data[key], maximum)
        elif node_type == "loop":
            if "iterations" in data:
                iterations = data["iterations"]
                if type(iterations) is not int or not 1 <= iterations <= 20:
                    raise CanvasStoreError("invalid_canvas", "循环次数必须为 1–20")
                safe["iterations"] = iterations
            if "label" in data:
                if not isinstance(data["label"], str):
                    raise CanvasStoreError("invalid_canvas", "循环标签必须是文本")
                safe["label"] = sanitize_text(data["label"], 120)
        else:
            for key in ("run_id",):
                if key in data:
                    safe[key] = self._validate_id(data[key], "运行 ID")
            if "task_id" in data:
                if not isinstance(data["task_id"], str):
                    raise CanvasStoreError("invalid_canvas", "任务 ID 必须是文本")
                safe["task_id"] = sanitize_text(data["task_id"], 256)
            if "media_url" in data:
                value = data["media_url"]
                if (not isinstance(value, str) or not value.startswith("/media/") or
                        "?" in value or "#" in value or
                        ID_RE.fullmatch(value[len("/media/"):]) is None):
                    raise CanvasStoreError("invalid_canvas", "结果媒体地址无效")
                safe["media_url"] = value
            if "completed_at" in data:
                value = data["completed_at"]
                if type(value) is not int or value < 0:
                    raise CanvasStoreError("invalid_canvas", "结果完成时间无效")
                safe["completed_at"] = value
            if "source" in data:
                if data["source"] not in {
                        "codex", "native_llm", "video", "comfyui"}:
                    raise CanvasStoreError("invalid_canvas", "结果来源无效")
                safe["source"] = data["source"]
            if "output_kind" in data:
                if data["output_kind"] not in {
                        "text", "image", "video", "audio", "mixed"}:
                    raise CanvasStoreError("invalid_canvas", "结果类型无效")
                safe["output_kind"] = data["output_kind"]
            for key, maximum in (("text", 65536), ("summary", 1024),
                                 ("status", 64)):
                if key in data:
                    if not isinstance(data[key], str):
                        raise CanvasStoreError(
                            "invalid_canvas", f"结果 {key} 必须是文本")
                    safe[key] = sanitize_text(data[key], maximum)
            if "asset_ids" in data:
                asset_ids = data["asset_ids"]
                if not isinstance(asset_ids, list) or len(asset_ids) > 20:
                    raise CanvasStoreError("invalid_canvas", "结果素材列表无效")
                safe["asset_ids"] = [
                    self._validate_id(item, "素材 ID") for item in asset_ids
                ]
                if len(set(safe["asset_ids"])) != len(safe["asset_ids"]):
                    raise CanvasStoreError("invalid_canvas", "结果素材不能重复")
        try:
            return json.loads(json.dumps(
                safe, ensure_ascii=False, allow_nan=False))
        except (TypeError, ValueError, UnicodeError) as error:
            raise CanvasStoreError(
                "invalid_canvas", "节点数据不是有效 JSON") from error

    def _validate_parameter_map(self, parameters, label):
        if not isinstance(parameters, dict) or len(parameters) > 100:
            raise CanvasStoreError("invalid_canvas", f"{label}必须是对象")
        safe = {}
        for key, value in parameters.items():
            if (not isinstance(key, str) or ID_RE.fullmatch(key) is None or
                    any(part in key.casefold()
                        for part in _SENSITIVE_PARAMETER_PARTS)):
                raise CanvasStoreError(
                    "invalid_canvas", f"{label}名包含不安全字段")
            if isinstance(value, str):
                safe[key] = sanitize_text(value, 4096)
            elif type(value) in {int, bool}:
                safe[key] = value
            elif isinstance(value, float) and math.isfinite(value):
                safe[key] = value
            else:
                raise CanvasStoreError(
                    "invalid_canvas", f"{label}值类型不受支持")
        return safe

    def list_canvases(self, project_id=None, deleted=False):
        with self._lock:
            if project_id is not None:
                self._validate_id(project_id, "项目 ID")
            root = self.trash_canvases_root if deleted else self.canvases_root
            if not root.exists():
                return []
            result = []
            for path in sorted(root.glob("*.json")):
                canvas = self._load_canvas_path(path)
                if project_id is None or canvas["project_id"] == project_id:
                    result.append(canvas)
            result.sort(key=lambda item: (item["updated_at"], item["id"]), reverse=True)
            return self._public(result)

    def create_canvas(self, project_id, title, kind="classic"):
        with self._lock:
            self._project(project_id, deleted=False)
            title = self._validate_name(title, "画布标题", 80)
            if kind not in CANVAS_KINDS:
                raise CanvasStoreError(
                    "invalid_canvas_kind", "画布类型必须是 classic 或 smart")
            existing = {
                item["id"] for item in self.list_canvases()
            } | {
                item["id"] for item in self.list_canvases(deleted=True)
            }
            canvas_id = self._fresh_id(existing)
            now = int(self.clock())
            canvas = {
                "schema_version": SCHEMA_VERSION,
                "id": canvas_id,
                "project_id": project_id,
                "title": title,
                "kind": kind,
                "codex_binding": {
                    "status": "unbound",
                    "prompt_version": 1,
                    "last_handoff_at": None,
                },
                "composer": None,
                "revision": 0,
                "nodes": [],
                "edges": [],
                "viewport": {"x": 0, "y": 0, "zoom": 1},
                "created_at": now,
                "updated_at": now,
                "deleted_at": None,
            }
            self._atomic_json(self._canvas_path(canvas_id), canvas)
            return self._public(canvas)

    def get_canvas(self, canvas_id, deleted=False):
        with self._lock:
            return self._public(self._load_canvas(canvas_id, deleted=deleted))

    def save_canvas(self, canvas_id, base_revision, document):
        return self.save_canvas_patch(canvas_id, base_revision, document)

    def save_canvas_patch(self, canvas_id, base_revision, document,
                          project_id=None, codex_binding=None):
        with self._lock:
            canvas = self._load_canvas(canvas_id)
            if type(base_revision) is not int or base_revision < 0:
                raise CanvasStoreError("invalid_revision", "基础修订号无效")
            if canvas["revision"] != base_revision:
                raise CanvasStoreError(
                    "canvas_conflict", "画布已在其他窗口更新", 409,
                    latest=canvas,
                )
            validated = self._validate_document(document, kind=canvas["kind"])
            destination = None
            source = None
            if project_id is not None:
                destination = self._project(project_id, deleted=False)
                if project_id != canvas["project_id"]:
                    source = self._project(canvas["project_id"], deleted=False)
                    canvas["project_id"] = project_id
            if codex_binding is not None:
                canvas["codex_binding"] = self._validate_codex_binding(
                    codex_binding)
            canvas.update(validated)
            canvas["revision"] += 1
            now = int(self.clock())
            canvas["updated_at"] = now
            self._atomic_json(self._canvas_path(canvas_id), canvas)
            if source is not None and destination is not None:
                source["updated_at"] = now
                destination["updated_at"] = now
                self._persist_projects()
            return self._public(canvas)

    def rename_canvas(self, canvas_id, base_revision, title):
        with self._lock:
            canvas = self._load_canvas(canvas_id)
            if type(base_revision) is not int or base_revision < 0:
                raise CanvasStoreError("invalid_revision", "基础修订号无效")
            if canvas["revision"] != base_revision:
                raise CanvasStoreError(
                    "canvas_conflict", "画布已在其他窗口更新", 409,
                    latest=canvas,
                )
            canvas["title"] = self._validate_name(title, "画布标题", 80)
            canvas["revision"] += 1
            canvas["updated_at"] = int(self.clock())
            self._atomic_json(self._canvas_path(canvas_id), canvas)
            return self._public(canvas)

    def move_canvas(self, canvas_id, base_revision, project_id):
        with self._lock:
            canvas = self._load_canvas(canvas_id)
            destination = self._project(project_id, deleted=False)
            if type(base_revision) is not int or base_revision < 0:
                raise CanvasStoreError("invalid_revision", "基础修订号无效")
            if canvas["revision"] != base_revision:
                raise CanvasStoreError(
                    "canvas_conflict", "画布已在其他窗口更新", 409,
                    latest=canvas,
                )
            if canvas["project_id"] == project_id:
                return self._public(canvas)
            source = self._project(canvas["project_id"], deleted=False)
            now = int(self.clock())
            canvas["project_id"] = project_id
            canvas["revision"] += 1
            canvas["updated_at"] = now
            source["updated_at"] = now
            destination["updated_at"] = now
            self._atomic_json(self._canvas_path(canvas_id), canvas)
            self._persist_projects()
            return self._public(canvas)

    def duplicate_canvas(self, canvas_id, title=None):
        with self._lock:
            original = self._load_canvas(canvas_id)
            copy_title = self._validate_name(
                title if title is not None else f"{original['title']} 副本",
                "画布标题", 80,
            )
            existing = {
                item["id"] for item in self.list_canvases()
            } | {
                item["id"] for item in self.list_canvases(deleted=True)
            }
            copy_id = self._fresh_id(existing)
            nodes = []
            kept_ids = set()
            for node in original["nodes"]:
                if node["type"] == "result":
                    continue
                copied = copy.deepcopy(node)
                if copied["type"] == "video_generation":
                    for key in ("run_id", "task_id", "status"):
                        copied["data"].pop(key, None)
                elif copied["type"] in {"llm", "image_generation", "comfyui"}:
                    for key in ("run_id", "status"):
                        copied["data"].pop(key, None)
                    if copied["type"] == "llm":
                        copied["data"].pop("output_text", None)
                nodes.append(copied)
                kept_ids.add(copied["id"])
            edges = [
                copy.deepcopy(edge) for edge in original["edges"]
                if edge["source"] in kept_ids and edge["target"] in kept_ids
            ]
            now = int(self.clock())
            duplicated = {
                "schema_version": SCHEMA_VERSION,
                "id": copy_id,
                "project_id": original["project_id"],
                "title": copy_title,
                "kind": original["kind"],
                "codex_binding": {
                    "status": "unbound",
                    "prompt_version": original["codex_binding"]["prompt_version"],
                    "last_handoff_at": None,
                },
                "composer": copy.deepcopy(original["composer"]),
                "revision": 0,
                "nodes": nodes,
                "edges": edges,
                "viewport": copy.deepcopy(original["viewport"]),
                "created_at": now,
                "updated_at": now,
                "deleted_at": None,
            }
            self._atomic_json(self._canvas_path(copy_id), duplicated)
            return self._public(duplicated)

    def trash_canvas(self, canvas_id):
        with self._lock:
            canvas = self._load_canvas(canvas_id)
            canvas["deleted_at"] = int(self.clock())
            canvas["updated_at"] = int(self.clock())
            source = self._canvas_path(canvas_id)
            destination = self._canvas_path(canvas_id, deleted=True)
            self._atomic_json(source, canvas)
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, destination)
            self._restrict_permissions(destination)
            return self._public(canvas)

    def restore_canvas(self, canvas_id):
        with self._lock:
            canvas = self._load_canvas(canvas_id, deleted=True)
            self._project(canvas["project_id"], deleted=False)
            canvas["deleted_at"] = None
            canvas["updated_at"] = int(self.clock())
            source = self._canvas_path(canvas_id, deleted=True)
            destination = self._canvas_path(canvas_id)
            if destination.exists():
                raise CanvasStoreError(
                    "canvas_exists", "同 ID 的活动画布已经存在", 409)
            self._atomic_json(source, canvas)
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, destination)
            self._restrict_permissions(destination)
            return self._public(canvas)

    def purge_canvas(self, canvas_id):
        with self._lock:
            self._load_canvas(canvas_id, deleted=True)
            self._canvas_path(canvas_id, deleted=True).unlink()


__all__ = [
    "CanvasStore", "CanvasStoreError", "SCHEMA_VERSION", "ID_RE",
    "NODE_TYPES", "NODE_DATA_FIELDS", "MODEL_ID_RE", "CANVAS_KINDS",
    "COMPOSER_MODES",
]
