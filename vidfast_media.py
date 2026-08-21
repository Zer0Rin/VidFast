"""Conservative local media checks for the video clients.

Only an image which needs resizing or has crossed its model-specific upload
threshold is re-encoded.  Generated files are always task-owned copies.
"""

from dataclasses import dataclass
from pathlib import Path
import shutil
import subprocess
from typing import Optional
import uuid


class MediaError(ValueError):
    """Raised when a local media file cannot safely be uploaded."""


LOCAL_CLEANUP_WARNING = "本地临时文件清理失败，请稍后重试"


@dataclass(frozen=True)
class ImageInfo:
    format: str
    bytes: int
    width: int
    height: int
    has_alpha: bool


@dataclass(frozen=True)
class MediaNotice:
    level: str
    code: str
    message: str


@dataclass(frozen=True)
class PreparedImage:
    path: Path
    before: ImageInfo
    after: ImageInfo
    changed: bool
    quality: Optional[int]
    notices: tuple

    def public_dict(self):
        return {
            "changed": self.changed,
            "before": self.before.__dict__,
            "after": self.after.__dict__,
            "quality": self.quality,
            "notices": [notice.__dict__ for notice in self.notices],
        }


def _readable_path(path):
    path = Path(path)
    try:
        with path.open("rb") as source:
            source.read(1)
    except OSError as exc:
        raise MediaError("文件不存在或无法读取") from exc
    return path


def _parse_sips_properties(output):
    values = {}
    for line in output.splitlines():
        line = line.strip()
        if ": " in line:
            key, value = line.split(": ", 1)
            values[key] = value
    return values


def inspect_image(path, runner=None):
    """Inspect the real image format and dimensions using macOS ``sips``."""
    path = _readable_path(path)
    runner = runner or subprocess.run
    command = [
        "/usr/bin/sips", "-g", "format", "-g", "pixelWidth", "-g",
        "pixelHeight", "-g", "hasAlpha", str(path),
    ]
    try:
        completed = runner(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, check=False,
        )
    except OSError as exc:
        raise MediaError("无法读取图片格式或尺寸") from exc
    if completed.returncode != 0:
        raise MediaError("无法读取图片格式或尺寸")
    values = _parse_sips_properties(completed.stdout)
    try:
        return ImageInfo(
            values["format"].lower(), path.stat().st_size,
            int(values["pixelWidth"]), int(values["pixelHeight"]),
            values.get("hasAlpha", "no").lower() == "yes",
        )
    except (KeyError, ValueError, OSError) as exc:
        raise MediaError("图片元数据不完整") from exc


def _scaled_dimensions(info, max_edge):
    if max_edge is None or max(info.width, info.height) <= max_edge:
        return info.width, info.height
    scale = float(max_edge) / max(info.width, info.height)
    return max(1, round(info.width * scale)), max(1, round(info.height * scale))


def _safe_size(info, safe_bytes, inclusive):
    if safe_bytes is None:
        return True
    return info.bytes < safe_bytes if inclusive else info.bytes <= safe_bytes


def _format_is_allowed(image_format, extensions):
    if not extensions:
        return True
    aliases = {
        "jpeg": {".jpg", ".jpeg"},
        "jpg": {".jpg", ".jpeg"},
        "tiff": {".tif", ".tiff"},
        "tif": {".tif", ".tiff"},
    }
    candidates = aliases.get(image_format.lower(), {"." + image_format.lower()})
    return bool(candidates.intersection(set(extensions or ())))


def _notice(level, code, message):
    return MediaNotice(level, code, message)


def _validate_image(info, rule):
    if not _format_is_allowed(info.format, rule.get("extensions")):
        raise MediaError("图片格式不支持")
    min_edge = rule.get("min_edge")
    if min_edge is not None and min(info.width, info.height) < min_edge:
        raise MediaError("图片最小边长低于模型要求")
    ratio = info.width / info.height
    lower = rule.get("aspect_ratio_min")
    upper = rule.get("aspect_ratio_max")
    if ((lower is not None and ratio < lower) or
            (upper is not None and ratio > upper)):
        raise MediaError("图片宽高比超出模型允许范围")


def _advisory_notices(info, rule, output_resolution, output_aspect_ratio):
    notices = []
    transport = rule.get("transport", {})
    warning_bytes = transport.get("warning_bytes")
    hard_bytes = transport.get("hard_bytes")
    if (warning_bytes is not None and info.bytes >= warning_bytes and
            (hard_bytes is None or info.bytes <= hard_bytes)):
        notices.append(_notice(
            "warning", "large_file", "文件较大，可优化后再上传。"))

    if output_aspect_ratio:
        try:
            left, right = output_aspect_ratio.split(":", 1)
            target_ratio = float(left) / float(right)
        except (AttributeError, ValueError, ZeroDivisionError):
            target_ratio = None
        if target_ratio is not None and abs(info.width / info.height - target_ratio) > 0.01:
            notices.append(_notice(
                "warning", "ratio_mismatch", "图片比例与输出画幅不一致。"))

    recommended = rule.get("recommended", {})
    per_resolution = recommended.get("long_edge_min_by_resolution", {})
    resolution_key = str(output_resolution or "")
    long_edge_min = (per_resolution.get(resolution_key)
                     if isinstance(per_resolution, dict) else None)
    if long_edge_min is None:
        long_edge_min = recommended.get("long_edge_min")
    if long_edge_min is not None and max(info.width, info.height) < long_edge_min:
        notices.append(_notice(
            "warning", "low_resolution", "图片长边低于当前输出的建议尺寸。"))
    return notices


class _SipsEncoder:
    def __init__(self, runner=None):
        self._runner = runner or subprocess.run

    def encode(self, source, destination, quality, max_edge, flatten_white):
        temporary_paths = []
        try:
            input_path = source
            if flatten_white:
                source_info = inspect_image(source, runner=self._runner)
                width, height = _scaled_dimensions(source_info, max_edge)
                if max_edge is not None:
                    resized = destination.with_name(destination.stem + "-resized.png")
                    temporary_paths.append(resized)
                    self._run([
                        "/usr/bin/sips", "--resampleHeightWidthMax", str(max_edge),
                        str(source), "--out", str(resized),
                    ])
                    input_path = resized
                padded = destination.with_name(destination.stem + "-white.png")
                temporary_paths.append(padded)
                # Adding a one-pixel white frame forces sips to composite the
                # transparent image onto an opaque white canvas.  The crop below
                # removes the frame while retaining the original dimensions.
                self._run([
                    "/usr/bin/sips", "--padToHeightWidth", str(height + 2),
                    str(width + 2), "--padColor", "FFFFFF", str(input_path),
                    "--out", str(padded),
                ])
                flattened = destination.with_name(destination.stem + "-opaque.jpg")
                temporary_paths.append(flattened)
                self._run([
                    "/usr/bin/sips", "-s", "format", "jpeg", "-s",
                    "formatOptions", str(quality), str(padded), "--out",
                    str(flattened),
                ])
                command = [
                    "/usr/bin/sips", "-s", "format", "jpeg", "-s",
                    "formatOptions", str(quality), "--cropToHeightWidth",
                    str(height), str(width), "--cropOffset", "1", "1",
                    str(flattened), "--out", str(destination),
                ]
            else:
                command = [
                    "/usr/bin/sips", "-s", "format", "jpeg", "-s",
                    "formatOptions", str(quality),
                ]
                if max_edge is not None:
                    command.extend(["--resampleHeightWidthMax", str(max_edge)])
                command.extend([str(source), "--out", str(destination)])
            self._run(command)
        except OSError as exc:
            raise MediaError("无法优化图片") from exc
        finally:
            for temporary_path in temporary_paths:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass
        if not destination.is_file():
            raise MediaError("无法优化图片")
        return inspect_image(destination, runner=self._runner)

    def _run(self, command):
        completed = self._runner(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, check=False,
        )
        if completed.returncode != 0:
            raise MediaError("无法优化图片")


def _output_info(destination, before, max_edge, returned_info):
    if isinstance(returned_info, ImageInfo):
        return returned_info
    try:
        byte_count = destination.stat().st_size
    except OSError as exc:
        raise MediaError("优化后的图片无法读取") from exc
    width, height = _scaled_dimensions(before, max_edge)
    return ImageInfo("jpeg", byte_count, width, height, False)


def _inside_work_dir(path, work_dir):
    try:
        path.resolve().relative_to(work_dir.resolve())
    except ValueError as exc:
        raise MediaError("优化文件路径不安全") from exc


def prepare_image(path, rule, work_dir, output_resolution, runner=None, info=None,
                  encoder=None, output_aspect_ratio=None):
    """Return a safe upload image, preserving compliant source bytes exactly."""
    source = _readable_path(path)
    before = info if info is not None else inspect_image(source, runner=runner)
    _validate_image(before, rule)
    transport = rule.get("transport", {})
    hard_bytes = transport.get("hard_bytes")
    target_bytes = transport.get("safe_bytes")
    trigger_bytes = transport.get("auto_optimize_bytes")
    trigger_inclusive = transport.get("auto_optimize_inclusive", False)
    exceeds_edge = (rule.get("max_edge") is not None and
                    max(before.width, before.height) > rule["max_edge"])
    if trigger_bytes is None:
        needs_optimization = exceeds_edge
    elif trigger_inclusive:
        needs_optimization = exceeds_edge or before.bytes >= trigger_bytes
    else:
        needs_optimization = exceeds_edge or before.bytes > trigger_bytes

    notices = _advisory_notices(
        before, rule, output_resolution, output_aspect_ratio)
    if not needs_optimization:
        if hard_bytes is not None and before.bytes > hard_bytes:
            raise MediaError("图片文件大小超过模型允许上限")
        return PreparedImage(source, before, before, False, None, tuple(notices))

    work_dir = Path(work_dir)
    try:
        work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise MediaError("无法创建图片优化目录") from exc
    max_edge = rule.get("max_edge") if exceeds_edge else None
    encoder = encoder or _SipsEncoder(runner=runner)
    for quality in (90, 85, 80):
        destination = work_dir / ("image-" + uuid.uuid4().hex + ".jpg")
        _inside_work_dir(destination, work_dir)
        try:
            encoded = encoder.encode(source, destination, quality, max_edge, before.has_alpha)
            after = _output_info(destination, before, max_edge, encoded)
        except MediaError:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        except (OSError, StopIteration) as exc:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
            raise MediaError("无法优化图片") from exc
        try:
            _validate_image(after, rule)
        except MediaError:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        if _safe_size(after, target_bytes, trigger_inclusive):
            if before.has_alpha:
                notices.append(_notice(
                    "warning", "alpha_flattened_white",
                    "透明区域已合成到白色背景后转换为 JPEG。"))
            return PreparedImage(destination, before, after, True, quality, tuple(notices))
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
    raise MediaError("图片在 q80 后仍无法达到安全上传大小")


def check_binary_media(path, rule):
    """Validate video/audio paths without inspecting or transcoding their content."""
    path = _readable_path(path)
    extensions = {item.lower() for item in rule.get("extensions", ())}
    if path.suffix.lower() not in extensions:
        raise MediaError("文件扩展名不支持")
    try:
        byte_count = path.stat().st_size
    except OSError as exc:
        raise MediaError("文件不存在或无法读取") from exc
    hard_bytes = rule.get("transport", {}).get("hard_bytes")
    if hard_bytes is not None and byte_count > hard_bytes:
        raise MediaError("文件大小超过模型允许上限")
    return ()


def prepare_media_assets(assets, rule_resolver, work_dir, output_resolution,
                         output_aspect_ratio=None, image_preparer=None,
                         binary_checker=None):
    """Run the same offline media checks for API, CLI, and WebUI callers.

    ``assets`` contains only explicit keys, kinds, labels, and paths.  The
    caller owns ``work_dir`` and remains responsible for deleting it.
    """
    image_preparer = image_preparer or prepare_image
    binary_checker = binary_checker or check_binary_media
    prepared_paths = {}
    reports = []
    for asset in assets:
        key = asset["key"]
        kind = asset["kind"]
        path = asset["path"]
        label = str(asset.get("label") or key)
        if (isinstance(path, str) and
                path.lower().startswith(("http://", "https://"))):
            prepared_paths[key] = path
            continue
        rule = rule_resolver(kind)
        if kind == "image":
            prepared = image_preparer(
                path, rule, Path(work_dir) / "prepared", output_resolution,
                output_aspect_ratio=output_aspect_ratio)
            prepared_paths[key] = str(prepared.path)
            report = prepared.public_dict()
        else:
            notices = binary_checker(path, rule)
            prepared_paths[key] = str(path)
            report = {
                "changed": False,
                "notices": [notice.__dict__ for notice in notices],
            }
        reports.append({"label": label, **report})
    return prepared_paths, reports


def cleanup_task_workspace(path, remover=None):
    """Best-effort exact-directory cleanup with a path-free warning."""
    if path is None:
        return None
    target = Path(path)
    try:
        resolved = target.resolve()
        if resolved == resolved.parent:
            return LOCAL_CLEANUP_WARNING
        (remover or shutil.rmtree)(target)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError):
        return LOCAL_CLEANUP_WARNING
    return None
