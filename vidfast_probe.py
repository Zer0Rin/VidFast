"""Manual, non-generating Seedance multipart upload capability probe."""

import math
import re
import socket
import struct
import tempfile
import time
import urllib.error
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from vidfast_adapters import (
    AdapterError,
    UploadTooLarge,
    validate_asset_group_id,
)


class ProbeError(RuntimeError):
    """Safe, typed terminal failure from a manual capability probe."""

    code = "probe_failed"
    default_message = "上传能力检测失败"

    def __init__(self, message=None, *, cleanup_warning=None):
        super().__init__(message or self.default_message)
        self.cleanup_warning = cleanup_warning

    def with_cleanup_warning(self, cleanup_warning):
        """Return a detached copy carrying a caller-owned safe warning."""
        return type(self)(str(self), cleanup_warning=cleanup_warning)


class ProbeCancelled(ProbeError):
    """The user cancelled a manual capability probe."""

    code = "cancelled"
    default_message = "用户已取消检测"


class ProbeAuthenticationError(ProbeError):
    """The provider rejected the captured credentials."""

    code = "authentication_failed"
    default_message = "鉴权失败"


class ProbeNetworkError(ProbeError):
    """The probe could not reach the provider through the current network."""

    code = "network_failed"
    default_message = "网络、DNS 或代理连接失败"


class ProbeProviderRejected(ProbeError):
    """The provider responded but rejected the probe operation."""

    code = "provider_rejected"
    default_message = "平台拒绝素材上传"


class ProbeCacheError(ProbeError):
    """A measured result could not be saved by the caller."""

    code = "cache_failed"
    default_message = "检测结果保存失败"


class ProbeInconclusive(ProbeError):
    """The provider response did not establish an upload-size boundary."""

    code = "inconclusive"
    default_message = "无法可靠判断上传上限"


_AUTH_HTTP_RE = re.compile(r"(?:^|\b)HTTP\s*(401|403)\b", re.IGNORECASE)
_PROXY_HTTP_RE = re.compile(r"(?:^|\b)HTTP\s*407\b", re.IGNORECASE)
_NETWORK_MARKERS = (
    "网络请求失败",
    "connection refused",
    "connection reset",
    "name or service not known",
    "temporary failure in name resolution",
    "nodename nor servname provided",
    "proxy connection",
    "proxy error",
    "tunnel connection failed",
    "timed out",
    "timeout",
    "dns",
)


def _exception_chain(error):
    """Yield an exception and its wrapper chain without exposing their text."""
    pending = [error]
    seen = set()
    while pending:
        item = pending.pop(0)
        if not isinstance(item, BaseException) or id(item) in seen:
            continue
        seen.add(id(item))
        yield item
        for nested in (item.__cause__, item.__context__):
            if isinstance(nested, BaseException):
                pending.append(nested)


def _http_status(error):
    for name in ("http_status", "status", "status_code"):
        try:
            value = getattr(error, name, None)
        except Exception:
            continue
        if type(value) is int:
            return value
    return None


def _detached_probe_error(error):
    """Copy only the safe public fields, dropping provider exception chains."""
    return type(error)(
        str(error), cleanup_warning=getattr(error, "cleanup_warning", None))


def _classify_remote_failure(error, inconclusive_message):
    """Map a remote failure to a safe public type without copying its text."""
    chain = tuple(_exception_chain(error))
    for item in chain:
        if isinstance(item, ProbeError):
            # A remote boundary must not choose browser-visible text or attach
            # an unvalidated cleanup warning, even if it raises our type.
            return type(item)()

    statuses = tuple(
        status for status in (_http_status(item) for item in chain)
        if status is not None)
    if any(status in (401, 403) for status in statuses):
        return ProbeAuthenticationError()
    if any(status in (407, 408) for status in statuses):
        return ProbeNetworkError()

    rendered = tuple(str(item) for item in chain)
    if any(_AUTH_HTTP_RE.search(message) for message in rendered):
        return ProbeAuthenticationError()
    if (any(isinstance(item, (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            socket.gaierror,
            socket.timeout,
    )) for item in chain) or
            any(_PROXY_HTTP_RE.search(message) for message in rendered) or
            any(marker in message.lower()
                for message in rendered for marker in _NETWORK_MARKERS)):
        return ProbeNetworkError()

    if any(status >= 400 for status in statuses):
        return ProbeProviderRejected()
    for item in chain:
        try:
            metadata = (
                getattr(item, "provider_code", None),
                getattr(item, "provider_message", None),
                getattr(item, "field_location", None),
            )
        except Exception:
            continue
        if any(metadata):
            return ProbeProviderRejected()
    if any(isinstance(item, AdapterError) for item in chain):
        return ProbeProviderRejected()
    return ProbeInconclusive(inconclusive_message)


def _cleanup_warning_for(group_id):
    """Build a manual-cleanup warning only from a validated safe group ID."""
    try:
        safe_group_id = validate_asset_group_id(group_id)
    except AdapterError:
        return None
    return f"临时素材组未能删除：{safe_group_id}"


@dataclass(frozen=True)
class ProbeResult:
    observed_bytes: int
    safe_bytes: int
    attempts: int
    cleanup_warning: Optional[str]


def make_probe_bmp(path, target_bytes, min_edge, max_edge):
    """Create a valid empty 24-bit BMP near ``target_bytes``.

    The pixel body is zero-filled by truncation, so it contains no user media.
    The returned size is the exact size declared in the BMP header.
    """
    path = Path(path)
    if (type(target_bytes) is not int or type(min_edge) is not int or
            type(max_edge) is not int or target_bytes <= 54 or
            min_edge <= 0 or max_edge < min_edge):
        raise ProbeInconclusive("检测图片参数无效")

    pixel_target = target_bytes - 54
    width = max(min_edge, min(
        max_edge, int(round(math.sqrt(pixel_target / 3.0)))))
    stride = ((width * 3 + 3) // 4) * 4
    height = max(min_edge, min(max_edge, pixel_target // stride))
    image_bytes = stride * height
    file_bytes = 54 + image_bytes
    if file_bytes > target_bytes:
        raise ProbeInconclusive("目标大小不足以创建合法检测图片")

    file_header = struct.pack("<2sIHHI", b"BM", file_bytes, 0, 0, 54)
    dib_header = struct.pack(
        "<IIIHHIIIIII", 40, width, height, 1, 24, 0,
        image_bytes, 2835, 2835, 0, 0)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as stream:
            stream.write(file_header)
            stream.write(dib_header)
            stream.truncate(file_bytes)
        if path.stat().st_size != file_bytes:
            raise OSError("probe file size mismatch")
    except OSError as exc:
        raise ProbeInconclusive("无法创建有效的检测图片") from exc
    return file_bytes


class UploadCapabilityProbe:
    """Measure a lower-bound upload capability without creating video tasks."""

    BASELINE_BYTES = 1 * 1024 * 1024
    MAX_ATTEMPTS = 8

    def __init__(self, adapter, work_dir, *, max_bytes,
                 precision_bytes, safe_ratio, min_edge=300, max_edge=6000):
        if not getattr(adapter, "supports_probe", False):
            raise ValueError("此协议适配器不支持上传能力检测")
        if (type(max_bytes) is not int or type(precision_bytes) is not int or
                max_bytes < self.BASELINE_BYTES or precision_bytes <= 0):
            raise ValueError("检测大小范围无效")
        if type(safe_ratio) not in (int, float) or not 0 < safe_ratio <= 1:
            raise ValueError("检测安全比例无效")
        if (type(min_edge) is not int or type(max_edge) is not int or
                min_edge <= 0 or max_edge < min_edge):
            raise ValueError("检测图片尺寸范围无效")
        self.adapter = adapter
        self.work_dir = Path(work_dir)
        self.max_bytes = min(max_bytes, 32 * 1024 * 1024)
        self.precision_bytes = max(precision_bytes, 512 * 1024)
        self.safe_ratio = min(float(safe_ratio), 0.8)
        self.min_edge = min_edge
        self.max_edge = max_edge

    @staticmethod
    def _cancelled(cancel_event):
        if cancel_event.is_set():
            raise ProbeCancelled("用户已取消检测")

    def _attempt(self, group_id, path, requested_bytes):
        actual = make_probe_bmp(
            path, requested_bytes, self.min_edge, self.max_edge)
        try:
            self.adapter.upload_local_asset(group_id, path)
        except UploadTooLarge:
            raise
        except Exception as exc:
            raise _classify_remote_failure(
                exc, "上传检测遇到非大小错误，检测无结论")
        return actual

    def run(self, cancel_event, on_progress):
        group_id = None
        result = None
        failure = None
        cleanup_warning = None
        attempts = 0

        try:
            self.work_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(
                    prefix="vidfast-upload-probe-",
                    dir=str(self.work_dir)) as directory:
                probe_path = Path(directory) / "probe.bmp"
                try:
                    created_group_id = self.adapter.create_asset_group(
                        f"vidfast-upload-probe-{int(time.time())}")
                except Exception as exc:
                    raise _classify_remote_failure(
                        exc, "无法创建临时素材组，检测无结论")
                try:
                    group_id = validate_asset_group_id(created_group_id)
                except AdapterError:
                    raise ProbeInconclusive(
                        "临时素材组返回无效 ID，检测无结论")
                on_progress("group_created", {"attempts": attempts})
                self._cancelled(cancel_event)

                try:
                    on_progress("uploading", {
                        "attempt": attempts + 1,
                        "requested_bytes": self.BASELINE_BYTES,
                    })
                    self._cancelled(cancel_event)
                    low = self._attempt(
                        group_id, probe_path, self.BASELINE_BYTES)
                    attempts += 1
                except UploadTooLarge as exc:
                    attempts += 1
                    raise ProbeInconclusive("1 MiB 基线上传失败，检测无结论") from exc
                except ProbeError:
                    raise
                except Exception as exc:
                    raise _classify_remote_failure(
                        exc, "上传检测遇到非大小错误，检测无结论")

                high = self.max_bytes
                while (high - low > self.precision_bytes and
                       attempts < self.MAX_ATTEMPTS):
                    self._cancelled(cancel_event)
                    requested = (low + high) // 2
                    on_progress("uploading", {
                        "attempt": attempts + 1,
                        "requested_bytes": requested,
                        "observed_bytes": low,
                    })
                    self._cancelled(cancel_event)
                    try:
                        actual = self._attempt(group_id, probe_path, requested)
                    except UploadTooLarge:
                        high = requested
                    except ProbeError:
                        raise
                    except Exception as exc:
                        raise _classify_remote_failure(
                            exc, "上传检测遇到非大小错误，检测无结论")
                    else:
                        low = actual
                    attempts += 1

                safe = int(low * self.safe_ratio)
                result = ProbeResult(low, safe, attempts, None)
                on_progress("measured", {
                    "attempts": attempts,
                    "observed_bytes": low,
                    "safe_bytes": safe,
                })
        except ProbeError as exc:
            failure = _detached_probe_error(exc)
        except Exception:
            failure = ProbeInconclusive("检测没有得到有效上传上限")
        finally:
            if group_id is not None:
                try:
                    self.adapter.delete_asset_group(group_id)
                except Exception:
                    cleanup_warning = _cleanup_warning_for(group_id)

        if failure is not None:
            if cleanup_warning:
                failure = failure.with_cleanup_warning(cleanup_warning)
            raise failure
        if result is None:
            raise ProbeInconclusive("检测没有得到有效上传上限")
        if cleanup_warning:
            result = ProbeResult(
                result.observed_bytes, result.safe_bytes,
                result.attempts, cleanup_warning)
        return result
