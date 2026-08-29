#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Managed, project-scoped media assets for the VidFast canvas."""

import copy
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from vidfast_canvas_store import ID_RE


SCHEMA_VERSION = 1
EXTENSIONS = {
    "image": {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"},
    "video": {".mp4", ".mov", ".mkv", ".webm", ".avi"},
    "audio": {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"},
}
MIME_PREFIX = {"image": "image/", "video": "video/", "audio": "audio/"}
MAX_IMPORT_BYTES = 200 * 1024 * 1024


class CanvasAssetError(ValueError):
    """A stable, API-ready asset storage error."""

    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def _new_id():
    return uuid.uuid4().hex


def _default_mime_probe(path):
    try:
        completed = subprocess.run(
            ["/usr/bin/file", "--brief", "--mime-type", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CanvasAssetError(
            "mime_probe_failed", "无法检查素材真实类型") from error
    if completed.returncode != 0:
        raise CanvasAssetError("mime_probe_failed", "无法检查素材真实类型")
    value = completed.stdout.strip().lower()
    if not value or "/" not in value:
        raise CanvasAssetError("mime_probe_failed", "无法检查素材真实类型")
    return value


class CanvasAssetStore:
    """Store imported bytes under generated IDs, never source paths."""

    def __init__(self, root, canvas_store, clock=time.time, id_factory=_new_id,
                 mime_probe=_default_mime_probe):
        self.root = Path(root)
        self.canvas_store = canvas_store
        self.clock = clock
        self.id_factory = id_factory
        self.mime_probe = mime_probe
        self.metadata_path = self.root / "assets.json"
        self.assets_root = self.root / "assets"
        self.trash_root = self.root / "trash" / "assets"
        self.staging_root = self.root / ".staging"
        self._lock = threading.RLock()
        with self._lock:
            self._secure_directory(self.root)
            self._assets = self._load_or_create()
            self._metadata_signature = self._file_signature(self.metadata_path)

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

    @staticmethod
    def _validate_id(value, label="素材 ID"):
        if not isinstance(value, str) or not ID_RE.fullmatch(value):
            raise CanvasAssetError("invalid_id", f"{label} 无效")
        return value

    def _atomic_json(self, payload):
        self._secure_directory(self.metadata_path.parent)
        temporary = Path(str(self.metadata_path) + ".tmp")
        descriptor = None
        try:
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor = None
                json.dump(payload, handle, ensure_ascii=False, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.metadata_path)
            self._restrict_file(self.metadata_path)
        finally:
            if descriptor is not None:
                os.close(descriptor)
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def _persist(self):
        self._atomic_json({
            "schema_version": SCHEMA_VERSION,
            "assets": self._assets,
        })
        self._metadata_signature = self._file_signature(self.metadata_path)

    def _refresh_if_changed(self):
        signature = self._file_signature(self.metadata_path)
        if signature != self._metadata_signature:
            self._assets = self._load_or_create()
            self._metadata_signature = self._file_signature(self.metadata_path)

    def _load_or_create(self):
        if not self.metadata_path.exists():
            self._atomic_json({"schema_version": SCHEMA_VERSION, "assets": []})
            return []
        try:
            data = json.loads(self.metadata_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise CanvasAssetError(
                "assets_corrupt", "素材索引文件损坏", 500) from error
        if not isinstance(data, dict):
            raise CanvasAssetError("assets_corrupt", "素材索引文件损坏", 500)
        if data.get("schema_version") != SCHEMA_VERSION:
            raise CanvasAssetError(
                "unsupported_assets_schema", "不支持的素材索引版本", 409)
        assets = data.get("assets")
        if not isinstance(assets, list):
            raise CanvasAssetError("assets_corrupt", "素材索引文件损坏", 500)
        required = {
            "id", "project_id", "kind", "display_name", "stored_name",
            "sha256", "size", "mime_type", "created_at", "deleted_at",
        }
        result = []
        seen = set()
        for item in assets:
            if not isinstance(item, dict) or not required.issubset(item):
                raise CanvasAssetError("assets_corrupt", "素材索引文件损坏", 500)
            asset_id = self._validate_id(item.get("id"))
            project_id = self._validate_id(item.get("project_id"), "项目 ID")
            if asset_id in seen or item.get("kind") not in EXTENSIONS:
                raise CanvasAssetError("assets_corrupt", "素材索引文件损坏", 500)
            seen.add(asset_id)
            if (not isinstance(item.get("display_name"), str) or
                    not isinstance(item.get("stored_name"), str) or
                    not isinstance(item.get("mime_type"), str) or
                    not isinstance(item.get("sha256"), str) or
                    len(item["sha256"]) != 64 or
                    type(item.get("size")) is not int or item["size"] < 0 or
                    type(item.get("created_at")) is not int or
                    (item.get("deleted_at") is not None and
                     type(item.get("deleted_at")) is not int)):
                raise CanvasAssetError("assets_corrupt", "素材索引文件损坏", 500)
            result.append({key: copy.deepcopy(item[key]) for key in required})
        self._restrict_file(self.metadata_path)
        return result

    def _live_project(self, project_id):
        self._validate_id(project_id, "项目 ID")
        if project_id not in {
                item["id"] for item in self.canvas_store.list_projects()}:
            raise CanvasAssetError("project_not_found", "项目不存在", 404)

    @staticmethod
    def _kind_for_extension(extension):
        for kind, extensions in EXTENSIONS.items():
            if extension in extensions:
                return kind
        raise CanvasAssetError("unsupported_extension", "素材扩展名不受支持")

    @staticmethod
    def _display_name(filename):
        if not isinstance(filename, str):
            raise CanvasAssetError("invalid_filename", "素材文件名无效")
        normalized = filename.replace("\\", "/")
        name = Path(normalized).name.strip()
        if (not name or name in {".", ".."} or len(name) > 255 or
                any(ord(character) < 32 for character in name)):
            raise CanvasAssetError("invalid_filename", "素材文件名无效")
        return name

    def _fresh_id(self):
        existing = {item["id"] for item in self._assets}
        for _ in range(100):
            value = self._validate_id(self.id_factory(), "生成的素材 ID")
            if value not in existing:
                return value
        raise CanvasAssetError("id_exhausted", "无法生成唯一素材 ID", 500)

    @staticmethod
    def _normalized_mime(value):
        if not isinstance(value, str):
            return ""
        return value.split(";", 1)[0].strip().lower()

    def import_bytes(self, project_id, filename, content_type, data):
        with self._lock:
            self._refresh_if_changed()
            self._live_project(project_id)
            display_name = self._display_name(filename)
            extension = Path(display_name).suffix.lower()
            kind = self._kind_for_extension(extension)
            declared_mime = self._normalized_mime(content_type)
            if not declared_mime.startswith(MIME_PREFIX[kind]):
                raise CanvasAssetError(
                    "declared_mime_mismatch",
                    "素材声明类型与扩展名不一致",
                )
            if not isinstance(data, (bytes, bytearray, memoryview)):
                raise CanvasAssetError("invalid_content", "素材内容必须是字节数据")
            data = bytes(data)
            if not data:
                raise CanvasAssetError("empty_asset", "不能导入空文件")
            if len(data) > MAX_IMPORT_BYTES:
                raise CanvasAssetError(
                    "asset_too_large", "单个素材不能超过 200 MB")

            asset_id = self._fresh_id()
            stored_name = f"{asset_id}{extension}"
            staging = self.staging_root / asset_id
            self._secure_directory(staging)
            staged_path = staging / stored_name
            final_path = self.assets_root / project_id / stored_name
            moved = False
            try:
                descriptor = os.open(
                    staged_path,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600,
                )
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                self._restrict_file(staged_path)
                try:
                    real_mime = self._normalized_mime(self.mime_probe(staged_path))
                except CanvasAssetError:
                    raise
                except Exception as error:
                    raise CanvasAssetError(
                        "mime_probe_failed", "无法检查素材真实类型") from error
                if not real_mime.startswith(MIME_PREFIX[kind]):
                    raise CanvasAssetError(
                        "real_mime_mismatch",
                        "素材真实类型与扩展名或声明类型不一致",
                    )
                digest = hashlib.sha256(data).hexdigest()
                self._secure_directory(final_path.parent)
                if final_path.exists() or final_path.is_symlink():
                    raise CanvasAssetError(
                        "asset_exists", "受管素材文件已存在", 409)
                os.replace(staged_path, final_path)
                moved = True
                self._restrict_file(final_path)
                item = {
                    "id": asset_id,
                    "project_id": project_id,
                    "kind": kind,
                    "display_name": display_name,
                    "stored_name": stored_name,
                    "sha256": digest,
                    "size": len(data),
                    "mime_type": real_mime,
                    "created_at": int(self.clock()),
                    "deleted_at": None,
                }
                self._assets.append(item)
                try:
                    self._persist()
                except Exception:
                    self._assets.remove(item)
                    raise
                return self._public(item)
            except Exception:
                if moved:
                    try:
                        final_path.unlink()
                    except OSError:
                        pass
                raise
            finally:
                try:
                    shutil.rmtree(staging)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass

    def _find(self, asset_id, deleted=False):
        self._refresh_if_changed()
        self._validate_id(asset_id)
        for item in self._assets:
            if (item["id"] == asset_id and
                    (item["deleted_at"] is not None) is deleted):
                return item
        raise CanvasAssetError("asset_not_found", "素材不存在", 404)

    def get(self, asset_id, deleted=False):
        with self._lock:
            return self._public(self._find(asset_id, deleted=deleted))

    def list(self, project_id=None, deleted=False):
        with self._lock:
            self._refresh_if_changed()
            if project_id is not None:
                self._validate_id(project_id, "项目 ID")
            values = [
                item for item in self._assets
                if ((item["deleted_at"] is not None) is deleted and
                    (project_id is None or item["project_id"] == project_id))
            ]
            values.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
            return self._public(values)

    def rename(self, asset_id, display_name):
        with self._lock:
            item = self._find(asset_id, deleted=False)
            name = self._display_name(display_name)
            if Path(name).suffix.lower() not in EXTENSIONS[item["kind"]]:
                raise CanvasAssetError(
                    "invalid_filename", "素材显示名扩展名与素材类型不一致")
            previous = item["display_name"]
            item["display_name"] = name
            try:
                self._persist()
            except Exception:
                item["display_name"] = previous
                raise
            return self._public(item)

    def move(self, asset_id, project_id):
        with self._lock:
            item = self._find(asset_id, deleted=False)
            self._live_project(project_id)
            if item["project_id"] == project_id:
                return self._public(item)
            if self._is_referenced(asset_id):
                raise CanvasAssetError(
                    "asset_referenced", "素材仍被画布引用，不能移动到其他项目", 409)
            source = self._registered_path(item)
            if not source.is_file():
                raise CanvasAssetError(
                    "asset_content_missing", "受管素材内容不存在", 404)
            previous_project = item["project_id"]
            item["project_id"] = project_id
            destination = self._registered_path(item)
            self._secure_directory(destination.parent)
            if destination.exists() or destination.is_symlink():
                item["project_id"] = previous_project
                raise CanvasAssetError(
                    "asset_exists", "目标项目中已有同名受管素材", 409)
            os.replace(source, destination)
            try:
                self._persist()
            except Exception:
                item["project_id"] = previous_project
                os.replace(destination, source)
                raise
            return self._public(item)

    def _registered_path(self, item, deleted=False):
        root = self.trash_root if deleted else self.assets_root
        stored_name = item["stored_name"]
        expected_extensions = EXTENSIONS[item["kind"]]
        if (not isinstance(stored_name, str) or
                Path(stored_name).name != stored_name or
                Path(stored_name).stem != item["id"] or
                Path(stored_name).suffix.lower() not in expected_extensions):
            raise CanvasAssetError(
                "unsafe_asset_path", "受管素材路径不安全", 500)
        project_root = root / item["project_id"]
        candidate = project_root / stored_name
        if project_root.is_symlink() or candidate.is_symlink():
            raise CanvasAssetError(
                "unsafe_asset_path", "受管素材路径不安全", 500)
        try:
            candidate.resolve(strict=False).relative_to(root.resolve(strict=False))
        except (OSError, ValueError) as error:
            raise CanvasAssetError(
                "unsafe_asset_path", "受管素材路径不安全", 500) from error
        return candidate

    def resolve_content(self, asset_id):
        with self._lock:
            item = self._find(asset_id, deleted=False)
            path = self._registered_path(item)
            if not path.is_file():
                raise CanvasAssetError(
                    "asset_content_missing", "受管素材内容不存在", 404)
            return path, item["mime_type"]

    def trash(self, asset_id):
        with self._lock:
            item = self._find(asset_id, deleted=False)
            source = self._registered_path(item)
            if not source.is_file():
                raise CanvasAssetError(
                    "asset_content_missing", "受管素材内容不存在", 404)
            destination = self._registered_path(item, deleted=True)
            self._secure_directory(destination.parent)
            if destination.exists() or destination.is_symlink():
                raise CanvasAssetError(
                    "asset_exists", "回收站中已有同名素材", 409)
            os.replace(source, destination)
            previous = item["deleted_at"]
            item["deleted_at"] = int(self.clock())
            try:
                self._persist()
            except Exception:
                item["deleted_at"] = previous
                os.replace(destination, source)
                raise
            return self._public(item)

    def restore(self, asset_id):
        with self._lock:
            item = self._find(asset_id, deleted=True)
            self._live_project(item["project_id"])
            source = self._registered_path(item, deleted=True)
            if not source.is_file():
                raise CanvasAssetError(
                    "asset_content_missing", "回收站素材内容不存在", 404)
            destination = self._registered_path(item)
            self._secure_directory(destination.parent)
            if destination.exists() or destination.is_symlink():
                raise CanvasAssetError(
                    "asset_exists", "活动素材中已有同名内容", 409)
            os.replace(source, destination)
            previous = item["deleted_at"]
            item["deleted_at"] = None
            try:
                self._persist()
            except Exception:
                item["deleted_at"] = previous
                os.replace(destination, source)
                raise
            return self._public(item)

    def _is_referenced(self, asset_id):
        for canvas in self.canvas_store.list_canvases():
            for node in canvas.get("nodes", []):
                if (node.get("type") == "asset" and
                        node.get("data", {}).get("asset_id") == asset_id):
                    return True
        return False

    def purge(self, asset_id):
        with self._lock:
            item = self._find(asset_id, deleted=True)
            if self._is_referenced(asset_id):
                raise CanvasAssetError(
                    "asset_referenced", "素材仍被画布引用，不能永久删除", 409)
            path = self._registered_path(item, deleted=True)
            if path.is_symlink():
                raise CanvasAssetError(
                    "unsafe_asset_path", "受管素材路径不安全", 500)
            if not path.is_file():
                raise CanvasAssetError(
                    "asset_content_missing", "回收站素材内容不存在", 404)
            quarantine = self.staging_root / f"purge-{item['id']}"
            self._secure_directory(quarantine)
            quarantined_path = quarantine / item["stored_name"]
            os.replace(path, quarantined_path)
            self._assets.remove(item)
            try:
                self._persist()
            except Exception:
                self._assets.append(item)
                os.replace(quarantined_path, path)
                raise
            finally:
                try:
                    shutil.rmtree(quarantine)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass


__all__ = [
    "CanvasAssetStore", "CanvasAssetError", "EXTENSIONS", "MIME_PREFIX",
    "MAX_IMPORT_BYTES",
]
