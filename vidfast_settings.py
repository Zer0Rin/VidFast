#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视频工作台的非敏感本机连接设置。"""

import json
import os
import threading
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def normalize_base_url(value):
    """校验并规范化 API Base URL。"""
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("API Base URL 不能为空")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("API Base URL 格式无效") from exc
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("API Base URL 必须是完整的 http:// 或 https:// 地址")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("API Base URL 不能包含用户名或密码")
    if parsed.query or parsed.fragment:
        raise ValueError("API Base URL 不能包含查询参数或片段")
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    return urlunsplit((parsed.scheme.lower(), netloc,
                       parsed.path.rstrip("/"), "", ""))


class LocalSettingsStore:
    """版本化、线程安全、原子写入的 Base URL 设置仓库。"""

    VERSION = 1

    def __init__(self, path, default_base_url):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._base_url = normalize_base_url(default_base_url)
        self.load_warning = None
        self._load()

    def _load(self):
        if not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if (not isinstance(payload, dict)
                    or payload.get("version") != self.VERSION):
                raise ValueError("设置文件版本无效")
            self._base_url = normalize_base_url(payload.get("base_url"))
            os.chmod(self.path, 0o600)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            self.load_warning = "本机连接设置无效，已使用启动默认地址"

    def get_base_url(self):
        with self._lock:
            return self._base_url

    def set_base_url(self, value):
        normalized = normalize_base_url(value)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = Path(str(self.path) + ".tmp")
            payload = {"version": self.VERSION, "base_url": normalized}
            try:
                descriptor = os.open(
                    temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                    json.dump(payload, output, ensure_ascii=False, indent=2)
                    output.write("\n")
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, self.path)
                os.chmod(self.path, 0o600)
            finally:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
            self._base_url = normalized
            return normalized
