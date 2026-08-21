#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Owner-only, versioned cache of manually observed upload capabilities."""

import copy
import json
import os
import threading
import time
from pathlib import Path

from vidfast_settings import normalize_base_url


class CapabilityStore:
    """Persist manual probe results without storing credentials or payloads."""

    VERSION = 1
    PROBE_VERSION = 1
    SOURCE = "manual_probe"
    _RECORD_FIELDS = {
        "base_url", "model", "transport", "kind", "observed_bytes",
        "safe_bytes", "checked_at", "source", "probe_version",
    }

    def __init__(self, path, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self.load_warning = None
        self._records = []
        self._lock = threading.RLock()
        self._load()

    @staticmethod
    def _owner_only(path):
        os.chmod(path, 0o600)

    @staticmethod
    def _text(value, name):
        if not isinstance(value, str) or not value:
            raise ValueError(f"{name} 必须是非空字符串")
        return value

    @classmethod
    def _key(cls, base_url, model, transport, kind):
        return (
            normalize_base_url(base_url),
            cls._text(model, "model"),
            cls._text(transport, "transport"),
            cls._text(kind, "kind"),
        )

    @classmethod
    def _record_key(cls, record):
        return tuple(record[name] for name in (
            "base_url", "model", "transport", "kind"))

    @classmethod
    def _validate_record(cls, value):
        if not isinstance(value, dict) or set(value) != cls._RECORD_FIELDS:
            raise ValueError("capability record is invalid")
        key = cls._key(value["base_url"], value["model"],
                       value["transport"], value["kind"])
        observed = value["observed_bytes"]
        safe = value["safe_bytes"]
        checked_at = value["checked_at"]
        if (type(observed) is not int or type(safe) is not int or
                observed <= 0 or safe <= 0 or safe > observed):
            raise ValueError("capability byte values are invalid")
        if type(checked_at) is not int:
            raise ValueError("capability timestamp is invalid")
        if value["source"] != cls.SOURCE:
            raise ValueError("capability source is invalid")
        if value["probe_version"] != cls.PROBE_VERSION:
            raise ValueError("capability probe version is invalid")
        return {
            "base_url": key[0], "model": key[1], "transport": key[2],
            "kind": key[3], "observed_bytes": observed,
            "safe_bytes": safe, "checked_at": checked_at,
            "source": cls.SOURCE, "probe_version": cls.PROBE_VERSION,
        }

    def _load(self):
        if not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if (not isinstance(payload, dict) or set(payload) != {"version", "records"}
                    or type(payload["version"]) is not int
                    or payload["version"] != self.VERSION
                    or not isinstance(payload["records"], list)):
                raise ValueError("capability cache schema is invalid")
            records = [self._validate_record(item) for item in payload["records"]]
            keys = [self._record_key(record) for record in records]
            if len(keys) != len(set(keys)):
                raise ValueError("duplicate capability cache keys")
            self._owner_only(self.path)
            self._records = records
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            stamp = int(self.clock())
            backup = self.path.with_name(
                f"{self.path.stem}.corrupt-{stamp}{self.path.suffix}")
            try:
                os.replace(self.path, backup)
                self._owner_only(backup)
            except OSError:
                pass
            self._records = []
            self.load_warning = "本地能力缓存文件损坏，已备份并使用空缓存启动"

    def _persist_locked(self, records):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(str(self.path) + ".tmp")
        payload = {"version": self.VERSION, "records": records}
        try:
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            self._owner_only(temporary)
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(payload, output, ensure_ascii=False, indent=2)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
            self._owner_only(self.path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def get(self, base_url, model, transport, kind):
        key = self._key(base_url, model, transport, kind)
        with self._lock:
            for record in self._records:
                if self._record_key(record) == key:
                    return copy.deepcopy(record)
        return None

    def put(self, base_url, model, transport, kind, observed_bytes, safe_bytes):
        key = self._key(base_url, model, transport, kind)
        if (type(observed_bytes) is not int or type(safe_bytes) is not int or
                observed_bytes <= 0 or safe_bytes <= 0 or
                safe_bytes > observed_bytes):
            raise ValueError("observed_bytes 和 safe_bytes 必须为有效正整数")
        record = {
            "base_url": key[0], "model": key[1], "transport": key[2],
            "kind": key[3], "observed_bytes": observed_bytes,
            "safe_bytes": safe_bytes, "checked_at": int(self.clock()),
            "source": self.SOURCE, "probe_version": self.PROBE_VERSION,
        }
        with self._lock:
            records = [item for item in self._records
                       if self._record_key(item) != key]
            records.append(record)
            self._persist_locked(records)
            self._records = records
            return copy.deepcopy(record)

    def clear(self, base_url, model, transport, kind):
        key = self._key(base_url, model, transport, kind)
        with self._lock:
            records = [item for item in self._records
                       if self._record_key(item) != key]
            if len(records) == len(self._records):
                return False
            self._persist_locked(records)
            self._records = records
            return True

    def list(self):
        with self._lock:
            return copy.deepcopy(self._records)
