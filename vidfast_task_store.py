#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VidFast WebUI 的版本化、本地、原子任务历史仓库。"""

import copy
import json
import os
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path

from vidfast_safety import public_http_url, sanitize_text, sanitize_usage


SCHEMA_VERSION = 1
PUBLIC_FIELDS = (
    "status", "model", "prompt", "task_id", "provider_status", "error",
    "usage", "saved_path", "media_url", "source_url", "created_at",
    "updated_at", "duration", "resolution", "aspect_ratio", "assets",
    "save_name", "generate_audio", "enhance_prompt", "watermark", "base_url",
    "media_reports", "cleanup_warning",
    "source", "canvas_id", "node_id", "run_id",
    "provider", "workflow_id", "result_asset_ids", "attached",
)
ASSET_FIELDS = ("label", "kind", "name")
MEDIA_INFO_FIELDS = ("format", "bytes", "width", "height", "has_alpha")
NOTICE_FIELDS = ("level", "code", "message")
INTERRUPTIBLE_WITHOUT_TASK = {"queued", "submitting"}
_TEXT_LIMITS = {
    "status": 128,
    "model": 128,
    "prompt": 8192,
    "task_id": 256,
    "provider_status": 128,
    "error": 512,
    "saved_path": 4096,
    "resolution": 64,
    "aspect_ratio": 64,
    "save_name": 256,
    "cleanup_warning": 512,
}
_INTEGER_FIELDS = {"created_at", "updated_at", "duration"}
_BOOLEAN_FIELDS = {"generate_audio", "enhance_prompt", "watermark"}
_PROVENANCE_ID_FIELDS = {"canvas_id", "node_id", "run_id"}
_PROVENANCE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class PersistentTaskStore:
    """线程安全的任务仓库；每次变更以原子替换写入 JSON。"""

    def __init__(self, path, limit=100, clock=time.time):
        self.path = Path(path)
        self.limit = int(limit)
        self.clock = clock
        self.load_warning = None
        self._items = OrderedDict()
        self._lock = threading.RLock()
        self._load()
        self._signature = self._file_signature()

    def _file_signature(self):
        try:
            value = self.path.stat()
            return value.st_mtime_ns, value.st_size
        except OSError:
            return None

    def _refresh_locked(self):
        signature = self._file_signature()
        if signature != self._signature:
            self._items.clear()
            self._load()
            self._signature = self._file_signature()

    @staticmethod
    def _safe_assets(value):
        if not isinstance(value, list):
            return []
        result = []
        for item in value[:64]:
            if isinstance(item, dict):
                result.append({
                    key: sanitize_text(
                        item.get(key) if isinstance(item.get(key), str) else "",
                        256)
                    for key in ASSET_FIELDS})
        return result

    @staticmethod
    def _safe_media_info(value):
        if not isinstance(value, dict):
            return None
        result = {}
        raw_format = value.get("format")
        if isinstance(raw_format, str):
            result["format"] = sanitize_text(raw_format, 32)
        for key in ("bytes", "width", "height"):
            raw = value.get(key)
            if type(raw) is int and 0 <= raw <= 10 ** 18:
                result[key] = raw
        if type(value.get("has_alpha")) is bool:
            result["has_alpha"] = value["has_alpha"]
        return result

    @classmethod
    def _safe_media_reports(cls, value):
        if not isinstance(value, list):
            return []
        result = []
        for item in value[:64]:
            if not isinstance(item, dict):
                continue
            report = {
                "label": sanitize_text(
                    item.get("label") if isinstance(item.get("label"), str)
                    else "", 256),
                "changed": (item.get("changed")
                            if type(item.get("changed")) is bool else False),
            }
            for stage in ("before", "after"):
                info = cls._safe_media_info(item.get(stage))
                if info is not None:
                    report[stage] = info
            quality = item.get("quality")
            report["quality"] = (
                quality if type(quality) is int and 0 <= quality <= 100 else None)
            notices = item.get("notices")
            report["notices"] = []
            if isinstance(notices, list):
                for notice in notices[:32]:
                    if isinstance(notice, dict):
                        report["notices"].append({
                            key: sanitize_text(
                                notice.get(key)
                                if isinstance(notice.get(key), str) else "",
                                512 if key == "message" else 128)
                            for key in NOTICE_FIELDS
                        })
            result.append(report)
        return result

    @staticmethod
    def _restrict_permissions(path):
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    @classmethod
    def public_record(cls, job_id, record):
        """Return the closed, defensive representation safe for disk or UI."""
        source = record if isinstance(record, dict) else {}
        result = {"id": sanitize_text(str(job_id), 256)}
        for key in PUBLIC_FIELDS:
            if key not in source:
                continue
            if key == "assets":
                result[key] = cls._safe_assets(source[key])
            elif key == "media_reports":
                result[key] = cls._safe_media_reports(source[key])
            elif key == "usage":
                result[key] = sanitize_usage(source[key])
            elif key in {"source_url", "base_url"}:
                result[key] = public_http_url(source[key])
            elif key == "media_url":
                value = source[key]
                if isinstance(value, str) and value.startswith("/media/"):
                    result[key] = sanitize_text(
                        value.split("?", 1)[0].split("#", 1)[0], 512)
                else:
                    result[key] = public_http_url(value)
            elif key in _TEXT_LIMITS:
                value = source[key]
                result[key] = (None if value is None else sanitize_text(
                    value if isinstance(value, str) else "",
                    _TEXT_LIMITS[key]))
            elif key in _INTEGER_FIELDS:
                value = source[key]
                result[key] = (
                    value if type(value) is int and 0 <= value <= 10 ** 18
                    else None)
            elif key in _BOOLEAN_FIELDS:
                value = source[key]
                result[key] = value if type(value) is bool else None
            elif key == "attached":
                value = source[key]
                result[key] = value if type(value) is bool else None
            elif key in {"provider", "workflow_id"}:
                value = source[key]
                result[key] = (
                    value if isinstance(value, str) and
                    _PROVENANCE_ID_RE.fullmatch(value) is not None else None)
            elif key == "result_asset_ids":
                value = source[key]
                result[key] = [
                    item for item in value[:64]
                    if isinstance(item, str) and
                    _PROVENANCE_ID_RE.fullmatch(item) is not None
                ] if isinstance(value, list) else []
            elif key == "source":
                value = source[key]
                result[key] = value if value in {"quick", "canvas"} else None
            elif key in _PROVENANCE_ID_FIELDS:
                value = source[key]
                result[key] = (
                    value if isinstance(value, str) and
                    _PROVENANCE_ID_RE.fullmatch(value) is not None else None)
            else:
                # PUBLIC_FIELDS is deliberately closed.  This branch protects
                # future additions from silently becoming arbitrary deep-copy
                # sinks before a field-specific serializer is added.
                continue
        return json.loads(json.dumps(
            result, ensure_ascii=False, allow_nan=False))

    @classmethod
    def _public_record(cls, job_id, record):
        """Compatibility alias for older internal callers."""
        return cls.public_record(job_id, record)

    def _load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != SCHEMA_VERSION:
                raise ValueError("unsupported task history schema")
            jobs = data.get("jobs")
            if not isinstance(jobs, list):
                raise ValueError("jobs must be a list")
            # File order is newest-first; insert oldest-first internally.
            for item in reversed(jobs):
                if not isinstance(item, dict) or not str(item.get("id") or ""):
                    raise ValueError("invalid task history item")
                job_id = str(item["id"])
                self._items[job_id] = self._public_record(job_id, item)
            self._trim_locked()
            self._restrict_permissions(self.path)
            # A v1 file may have been written by an older build whose schema
            # admitted provider payloads or signed URLs.  Loading is therefore
            # also a migration boundary: atomically replace any non-canonical
            # representation now instead of waiting for a future mutation.
            canonical = {
                "version": SCHEMA_VERSION,
                "jobs": self._newest_locked(),
            }
            if data != canonical:
                try:
                    self._persist_locked()
                except OSError:
                    # The JSON was valid; a full/read-only disk must not turn
                    # usable history into a bogus corrupt backup.  Keep the
                    # already-sanitized in-memory view and surface the fact
                    # that the legacy disk representation could not migrate.
                    self.load_warning = (
                        "本地任务历史包含旧版字段，但暂时无法安全更新磁盘文件")
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            stamp = int(self.clock())
            backup = self.path.with_name(
                f"{self.path.stem}.corrupt-{stamp}{self.path.suffix}")
            try:
                os.replace(self.path, backup)
                self._restrict_permissions(backup)
            except OSError:
                pass
            self._items.clear()
            self.load_warning = "本地任务历史文件损坏，已备份并使用空历史启动"

    def _trim_locked(self):
        while len(self._items) > self.limit:
            self._items.popitem(last=False)

    def _newest_locked(self):
        return [copy.deepcopy(value)
                for value in reversed(self._items.values())]

    def _persist_locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(str(self.path) + ".tmp")
        payload = {"version": SCHEMA_VERSION, "jobs": self._newest_locked()}
        try:
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(payload, output, ensure_ascii=False, indent=2)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
            self._restrict_permissions(self.path)
            self._signature = self._file_signature()
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def put(self, job_id, record):
        with self._lock:
            self._refresh_locked()
            now = int(self.clock())
            value = dict(record or {})
            value.setdefault("created_at", now)
            value["updated_at"] = now
            public = self._public_record(job_id, value)
            self._items[str(job_id)] = public
            self._items.move_to_end(str(job_id))
            self._trim_locked()
            self._persist_locked()
            return copy.deepcopy(public)

    def get(self, job_id):
        with self._lock:
            self._refresh_locked()
            value = self._items.get(str(job_id))
            return copy.deepcopy(value) if value is not None else None

    def update(self, job_id, **changes):
        with self._lock:
            self._refresh_locked()
            key = str(job_id)
            current = self._items.get(key)
            if current is None:
                return None
            merged = dict(current)
            merged.update(changes)
            merged["updated_at"] = int(self.clock())
            public = self._public_record(key, merged)
            self._items[key] = public
            self._items.move_to_end(key)
            self._persist_locked()
            return copy.deepcopy(public)

    def remove(self, job_id):
        with self._lock:
            self._refresh_locked()
            if self._items.pop(str(job_id), None) is None:
                return False
            self._persist_locked()
            return True

    def list(self):
        with self._lock:
            self._refresh_locked()
            return self._newest_locked()

    def mark_interrupted(self):
        with self._lock:
            self._refresh_locked()
            changed = []
            now = int(self.clock())
            for job_id, record in self._items.items():
                if (record.get("status") in INTERRUPTIBLE_WITHOUT_TASK
                        and not record.get("task_id")):
                    record["status"] = "interrupted"
                    record["error"] = "本地服务退出前尚未取得平台任务 ID"
                    record["updated_at"] = now
                    changed.append(job_id)
            if changed:
                self._persist_locked()
            return changed
