#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Portable VidFast workflow ZIP packages with managed media assets."""

import copy
import hashlib
import io
import json
import stat
import zipfile
from pathlib import Path, PurePosixPath

from vidfast_canvas_assets import CanvasAssetError
from vidfast_canvas_store import CanvasStoreError


MAX_PACKAGE_BYTES = 512 * 1024 * 1024
MAX_MEMBERS = 502


class WorkflowPackageError(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


class WorkflowPackageService:
    def __init__(self, canvas_store, asset_store):
        self.canvas_store = canvas_store
        self.asset_store = asset_store

    @staticmethod
    def _json_bytes(value):
        return (json.dumps(
            value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")

    def _validate_workflow(self, workflow):
        if (not isinstance(workflow, dict) or set(workflow) != {
                "schema_version", "title", "nodes", "edges", "viewport"} or
                workflow.get("schema_version") != 1):
            raise WorkflowPackageError("invalid_workflow", "工作流结构或版本无效")
        if any(isinstance(node, dict) and node.get("type") == "result"
               for node in workflow.get("nodes", [])):
            raise WorkflowPackageError("invalid_workflow", "工作流不能包含历史结果节点")
        try:
            validated = self.canvas_store._validate_document({
                "title": workflow.get("title"), "composer": None,
                "nodes": workflow.get("nodes"), "edges": workflow.get("edges"),
                "viewport": workflow.get("viewport"),
            }, kind="classic")
        except CanvasStoreError as error:
            raise WorkflowPackageError(
                "invalid_workflow", str(error), error.status) from error
        return {
            "schema_version": 1, "title": validated["title"],
            "nodes": validated["nodes"], "edges": validated["edges"],
            "viewport": validated["viewport"],
        }

    def export_zip(self, project_id, workflow):
        workflow = self._validate_workflow(workflow)
        asset_ids = []
        for node in workflow["nodes"]:
            if node["type"] == "asset":
                asset_id = node["data"].get("asset_id")
                if asset_id not in asset_ids:
                    asset_ids.append(asset_id)
        metadata = []
        contents = []
        for asset_id in asset_ids:
            try:
                asset = self.asset_store.get(asset_id)
                path, _mime = self.asset_store.resolve_content(asset_id)
            except CanvasAssetError as error:
                raise WorkflowPackageError(
                    "asset_missing", f"工作流素材不可用：{asset_id}", error.status
                ) from error
            if asset["project_id"] != project_id:
                raise WorkflowPackageError(
                    "asset_project_mismatch", "工作流素材不属于当前项目", 409)
            extension = Path(asset["stored_name"]).suffix.lower()
            package_path = f"assets/{asset_id}{extension}"
            data = Path(path).read_bytes()
            metadata.append({
                "asset_id": asset_id, "path": package_path,
                "display_name": asset["display_name"],
                "mime_type": asset["mime_type"], "sha256": asset["sha256"],
                "size": asset["size"],
            })
            contents.append((package_path, data))
        buffer = io.BytesIO()
        with zipfile.ZipFile(
                buffer, "w", compression=zipfile.ZIP_DEFLATED,
                compresslevel=6) as package:
            package.writestr("workflow.json", self._json_bytes(workflow))
            package.writestr("assets.json", self._json_bytes({
                "schema_version": 1, "assets": metadata,
            }))
            for name, data in contents:
                package.writestr(name, data)
        return buffer.getvalue()

    @staticmethod
    def _safe_member(info):
        name = info.filename
        path = PurePosixPath(name)
        mode = (info.external_attr >> 16) & 0o170000
        if (not name or "\\" in name or path.is_absolute() or
                any(part in {"", ".", ".."} for part in path.parts) or
                mode == stat.S_IFLNK or info.flag_bits & 0x1):
            raise WorkflowPackageError("unsafe_package", "工作流 ZIP 包含不安全路径")
        return name

    @staticmethod
    def _decode_json(package, name):
        try:
            return json.loads(package.read(name).decode("utf-8"))
        except (KeyError, UnicodeError, json.JSONDecodeError) as error:
            raise WorkflowPackageError(
                "invalid_package", f"{name} 缺失或损坏") from error

    def _validate_manifest(self, value, names):
        if (not isinstance(value, dict) or set(value) != {
                "schema_version", "assets"} or value.get("schema_version") != 1 or
                not isinstance(value.get("assets"), list)):
            raise WorkflowPackageError("invalid_package", "assets.json 结构无效")
        assets = []
        seen_ids = set()
        seen_paths = set()
        for item in value["assets"]:
            if (not isinstance(item, dict) or set(item) != {
                    "asset_id", "path", "display_name", "mime_type", "sha256", "size"}):
                raise WorkflowPackageError("invalid_package", "素材清单字段无效")
            asset_id = item.get("asset_id")
            path = item.get("path")
            if (not isinstance(asset_id, str) or not isinstance(path, str) or
                    asset_id in seen_ids or path in seen_paths or path not in names or
                    not path.startswith("assets/") or
                    not isinstance(item.get("display_name"), str) or
                    not isinstance(item.get("mime_type"), str) or
                    not isinstance(item.get("sha256"), str) or
                    len(item["sha256"]) != 64 or type(item.get("size")) is not int or
                    item["size"] < 0):
                raise WorkflowPackageError("invalid_package", "素材清单内容无效")
            seen_ids.add(asset_id)
            seen_paths.add(path)
            assets.append(copy.deepcopy(item))
        if names != {"workflow.json", "assets.json"} | seen_paths:
            raise WorkflowPackageError("invalid_package", "工作流 ZIP 包含未声明文件")
        return assets

    def import_zip(self, project_id, archive):
        if not isinstance(archive, (bytes, bytearray, memoryview)):
            raise WorkflowPackageError("invalid_package", "工作流 ZIP 内容无效")
        archive = bytes(archive)
        if not archive or len(archive) > MAX_PACKAGE_BYTES:
            raise WorkflowPackageError("package_too_large", "工作流 ZIP 不能超过 512 MB", 413)
        try:
            package = zipfile.ZipFile(io.BytesIO(archive))
        except (OSError, zipfile.BadZipFile) as error:
            raise WorkflowPackageError("invalid_package", "工作流文件不是有效 ZIP") from error
        imported_ids = []
        try:
            with package:
                infos = package.infolist()
                if len(infos) > MAX_MEMBERS:
                    raise WorkflowPackageError("package_too_large", "工作流 ZIP 文件数量过多", 413)
                names = [self._safe_member(info) for info in infos]
                if len(set(names)) != len(names):
                    raise WorkflowPackageError("unsafe_package", "工作流 ZIP 文件名重复")
                if sum(info.file_size for info in infos) > MAX_PACKAGE_BYTES:
                    raise WorkflowPackageError("package_too_large", "工作流 ZIP 解压内容过大", 413)
                name_set = set(names)
                workflow = self._validate_workflow(
                    self._decode_json(package, "workflow.json"))
                manifest = self._validate_manifest(
                    self._decode_json(package, "assets.json"), name_set)
                mapping = {}
                for item in manifest:
                    data = package.read(item["path"])
                    if (len(data) != item["size"] or
                            hashlib.sha256(data).hexdigest() != item["sha256"]):
                        raise WorkflowPackageError(
                            "asset_digest_mismatch", "工作流素材校验失败")
                    asset = self.asset_store.import_bytes(
                        project_id, item["display_name"], item["mime_type"], data)
                    imported_ids.append(asset["id"])
                    mapping[item["asset_id"]] = asset["id"]
                for node in workflow["nodes"]:
                    if node["type"] != "asset":
                        continue
                    old_id = node["data"].get("asset_id")
                    if old_id not in mapping:
                        raise WorkflowPackageError(
                            "asset_manifest_missing", "工作流素材未包含在 ZIP 清单中")
                    asset = self.asset_store.get(mapping[old_id])
                    node["data"].update({
                        "asset_id": asset["id"],
                        "display_name": asset["display_name"],
                        "kind": asset["kind"],
                    })
                return self._validate_workflow(workflow)
        except (WorkflowPackageError, CanvasAssetError):
            for asset_id in reversed(imported_ids):
                try:
                    self.asset_store.trash(asset_id)
                    self.asset_store.purge(asset_id)
                except CanvasAssetError:
                    pass
            raise


__all__ = ["WorkflowPackageError", "WorkflowPackageService"]
