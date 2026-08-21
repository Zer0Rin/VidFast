import copy
import json
import math
import re
from pathlib import Path


KNOWN_ADAPTERS = {"seedance-v1", "h3-v1"}
KNOWN_PARAMETER_TYPES = {"text", "textarea", "integer", "select", "boolean"}
_ASSET_KINDS = {"image", "video", "audio"}
_LIMIT_FIELDS = ("hard_bytes", "safe_bytes", "warning_bytes", "auto_optimize_bytes")
_H3_PROVIDER_LOCATIONS = {"output_config", "top_level"}
_H3_PROVIDER_ENCODINGS = {
    "identity", "enabled_disabled", "enabled_only", "enum",
}
_H3_PROVIDER_KEYS = {"location", "provider_name", "encoding", "values"}
_H3_RESERVED_PROVIDER_FIELDS = {
    "output_config": {"StorageMode", "MediaName"},
    "top_level": {"Prompt", "OutputConfig", "FileInfos", "callback_url"},
}
_PROVIDER_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}\Z")
_WARNING_KEYS = {
    "image_cost_after", "image_cost_each", "rate_parameter",
    "per_second_rates", "billing_note",
}
_RECOMMENDED_KEYS = {
    "format", "quality", "long_edge_min", "long_edge_max", "count_max",
    "long_edge_min_by_resolution",
}


class RegistryError(ValueError):
    """Raised when the model registry cannot be read or fails validation."""


def _fail(path, message):
    raise RegistryError(f"{path} {message}")


def _positive_or_none(value, path):
    if value is not None and (type(value) is not int or value <= 0):
        _fail(path, "必须是正整数或 null")


def _positive_int(value, path):
    if type(value) is not int or value <= 0:
        _fail(path, "必须是正整数")


def _nonempty_string(value, path):
    if not isinstance(value, str) or not value.strip():
        _fail(path, "必须是非空字符串")


def _object(value, path):
    if not isinstance(value, dict):
        _fail(path, "必须是对象")


def _reject_json_constant(value):
    raise ValueError(f"不允许的非有限数字: {value}")


def _validate_finite_numbers(value, path="registry"):
    if isinstance(value, float) and not math.isfinite(value):
        _fail(path, "必须是有限数字")
    if isinstance(value, dict):
        for key, item in value.items():
            _validate_finite_numbers(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _validate_finite_numbers(item, f"{path}.{index}")


def _validate_h3_provider_binding(parameter, path, adapter):
    """Validate and return the unique provider destination for one parameter."""
    provider_path = f"{path}.provider"
    provider = parameter.get("provider")
    if adapter != "h3-v1":
        if provider is not None:
            _fail(provider_path, "仅 h3-v1 参数支持显式 provider 绑定")
        return None
    if not isinstance(provider, dict):
        _fail(provider_path, "必须是对象")
    unexpected = sorted(set(provider) - _H3_PROVIDER_KEYS)
    if unexpected:
        _fail(f"{provider_path}.{unexpected[0]}", "不受支持")
    location = provider.get("location")
    if location not in _H3_PROVIDER_LOCATIONS:
        _fail(f"{provider_path}.location",
              "必须是 output_config 或 top_level")
    provider_name = provider.get("provider_name")
    if (not isinstance(provider_name, str) or
            _PROVIDER_NAME_RE.fullmatch(provider_name) is None):
        _fail(f"{provider_path}.provider_name",
              "必须是安全的 provider 字段名")
    if provider_name in _H3_RESERVED_PROVIDER_FIELDS[location]:
        _fail(f"{provider_path}.provider_name", "与固定请求字段冲突")
    encoding = provider.get("encoding")
    if encoding not in _H3_PROVIDER_ENCODINGS:
        _fail(f"{provider_path}.encoding", "不受支持")
    parameter_type = parameter.get("type")
    if encoding in {"enabled_disabled", "enabled_only"}:
        if parameter_type != "boolean":
            _fail(f"{provider_path}.encoding", "仅适用于 boolean 参数")
        if "values" in provider:
            _fail(f"{provider_path}.values", "此编码不接受 values")
    elif encoding == "enum":
        if parameter_type != "select":
            _fail(f"{provider_path}.encoding", "仅适用于 select 参数")
        values = provider.get("values")
        if not isinstance(values, dict):
            _fail(f"{provider_path}.values", "必须是完整枚举映射")
        options = parameter.get("options") or []
        if set(values) != set(options):
            _fail(f"{provider_path}.values", "必须覆盖且只覆盖全部选项")
        if any(not isinstance(value, str) or not value.strip()
               for value in values.values()):
            _fail(f"{provider_path}.values", "映射值必须是非空字符串")
    elif "values" in provider:
        _fail(f"{provider_path}.values", "仅 enum 编码接受 values")
    return location, provider_name


def _validate_warning_rules(warnings, path, parameters, assets):
    unexpected = sorted(set(warnings) - _WARNING_KEYS)
    if unexpected:
        _fail(f"{path}.{unexpected[0]}", "不受支持")

    cost_after = warnings.get("image_cost_after")
    cost_each = warnings.get("image_cost_each")
    has_cost_after = cost_after is not None
    has_cost_each = cost_each is not None
    if has_cost_after:
        image_max = assets["image"]["max_count"]
        if (type(cost_after) is not int or cost_after < 0 or
                cost_after >= image_max):
            _fail(f"{path}.image_cost_after",
                  "必须是小于图片数量上限的非负整数或 null")
    if has_cost_each and (
            type(cost_each) not in {int, float} or cost_each <= 0):
        _fail(f"{path}.image_cost_each", "必须是正数或 null")
    if has_cost_after != has_cost_each:
        missing = "image_cost_each" if has_cost_after else "image_cost_after"
        _fail(f"{path}.{missing}", "必须与图片增量费用字段同时配置")

    rate_parameter = warnings.get("rate_parameter")
    per_second_rates = warnings.get("per_second_rates")
    has_rate_parameter = rate_parameter is not None
    has_rates = per_second_rates is not None
    if has_rate_parameter != has_rates:
        missing = "per_second_rates" if has_rate_parameter else "rate_parameter"
        _fail(f"{path}.{missing}", "必须与按秒费率字段同时配置")
    if has_rate_parameter:
        if not isinstance(rate_parameter, str) or not rate_parameter:
            _fail(f"{path}.rate_parameter", "必须是下拉参数名")
        parameter = parameters.get(rate_parameter)
        if parameter is None or parameter.get("type") != "select":
            _fail(f"{path}.rate_parameter", "必须引用已注册的下拉参数")
        if not isinstance(per_second_rates, dict):
            _fail(f"{path}.per_second_rates", "必须是完整费率对象")
        options = parameter["options"]
        if set(per_second_rates) != set(options):
            _fail(f"{path}.per_second_rates", "必须覆盖且只覆盖全部参数选项")
        for option, rate in per_second_rates.items():
            if type(rate) not in {int, float} or rate < 0:
                _fail(f"{path}.per_second_rates.{option}", "必须是非负数")

    if "billing_note" in warnings:
        billing_note = warnings["billing_note"]
        if (not isinstance(billing_note, str) or not billing_note.strip() or
                len(billing_note) > 512):
            _fail(f"{path}.billing_note", "必须是 1 至 512 个字符的非空字符串")


def _validate_recommended_rules(recommended, path, kind, rule, parameters):
    if kind != "image":
        _fail(path, "仅图片资源支持 recommended")
    unexpected = sorted(set(recommended) - _RECOMMENDED_KEYS)
    if unexpected:
        _fail(f"{path}.{unexpected[0]}", "不受支持")

    has_format = "format" in recommended
    has_quality = "quality" in recommended
    if has_format != has_quality:
        missing = "quality" if has_format else "format"
        _fail(f"{path}.{missing}", "必须与图片格式同时配置")
    if has_format and recommended["format"] != "jpeg":
        _fail(f"{path}.format", "当前仅支持 jpeg")
    if has_quality:
        quality = recommended["quality"]
        if type(quality) is not int or not 1 <= quality <= 100:
            _fail(f"{path}.quality", "必须是 1 至 100 的整数")

    for field in ("long_edge_min", "long_edge_max"):
        if field in recommended:
            _positive_int(recommended[field], f"{path}.{field}")
            hard_max = rule.get("max_edge")
            if hard_max is not None and recommended[field] > hard_max:
                _fail(f"{path}.{field}", "不能大于资源硬性边长上限")
            hard_min = rule.get("min_edge")
            if (field == "long_edge_max" and hard_min is not None and
                    recommended[field] < hard_min):
                _fail(f"{path}.{field}", "不能小于资源硬性边长下限")
    if ("long_edge_min" in recommended and
            "long_edge_max" in recommended and
            recommended["long_edge_min"] > recommended["long_edge_max"]):
        _fail(f"{path}.long_edge_max", "不能小于 long_edge_min")

    if "count_max" in recommended:
        _positive_int(recommended["count_max"], f"{path}.count_max")
        if recommended["count_max"] > rule["max_count"]:
            _fail(f"{path}.count_max", "不能大于资源数量上限")

    by_resolution = recommended.get("long_edge_min_by_resolution")
    if by_resolution is None:
        return
    if not isinstance(by_resolution, dict) or not by_resolution:
        _fail(f"{path}.long_edge_min_by_resolution", "必须是非空对象")
    resolution = parameters.get("resolution")
    if resolution is None or resolution.get("type") != "select":
        _fail(f"{path}.long_edge_min_by_resolution",
              "需要名为 resolution 的下拉参数")
    allowed_resolutions = set(resolution["options"])
    for name, pixels in by_resolution.items():
        if not isinstance(name, str) or not name or name not in allowed_resolutions:
            _fail(f"{path}.long_edge_min_by_resolution.{name}",
                  "必须引用 resolution 的有效选项")
        _positive_int(pixels, f"{path}.long_edge_min_by_resolution.{name}")
        hard_max = rule.get("max_edge")
        if hard_max is not None and pixels > hard_max:
            _fail(f"{path}.long_edge_min_by_resolution.{name}",
                  "不能大于资源硬性边长上限")


class ModelRegistry:
    def __init__(self, payload):
        self._validate(payload)
        self._payload = copy.deepcopy(payload)
        self._models = {item["id"]: item for item in self._payload["models"]}
        self.supported_ids = tuple(item["id"] for item in self._payload["models"])

    @classmethod
    def load(cls, path):
        path = Path(path)
        try:
            payload = json.loads(
                path.read_text(encoding="utf-8"),
                parse_constant=_reject_json_constant)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise RegistryError(f"无法读取模型注册表 {path.name}: {exc}") from exc
        return cls(payload)

    @staticmethod
    def _validate(payload):
        _validate_finite_numbers(payload)
        if not isinstance(payload, dict) or type(payload.get("version")) is not int or payload.get("version") != 1:
            _fail("version", "必须是 1")
        models = payload.get("models")
        if not isinstance(models, list) or not models:
            _fail("models", "必须是非空数组")

        seen = set()
        for model in models:
            if not isinstance(model, dict) or not isinstance(model.get("id"), str) or not model.get("id"):
                _fail("models", "每项必须包含字符串 id")
            model_id = model["id"]
            base = f"models.{model_id}"
            if model_id != model_id.lower():
                _fail(f"{base}.id", "必须使用小写")
            if model_id in seen:
                _fail(base, "模型 id 重复")
            seen.add(model_id)

            _nonempty_string(model.get("label"), f"{base}.label")
            if model.get("adapter") not in KNOWN_ADAPTERS:
                _fail(f"{base}.adapter", "未知适配器")

            endpoints = model.get("endpoints")
            _object(endpoints, f"{base}.endpoints")
            tasks_path = f"{base}.endpoints.tasks"
            if not isinstance(endpoints.get("tasks"), str) or not endpoints["tasks"].startswith("/"):
                _fail(tasks_path, "必须是以 / 开头的路径")
            if "materials" in endpoints and (
                    not isinstance(endpoints["materials"], str) or
                    not endpoints["materials"].startswith("/")):
                _fail(f"{base}.endpoints.materials", "必须是以 / 开头的路径")

            parameters = model.get("parameters")
            if not isinstance(parameters, list):
                _fail(f"{base}.parameters", "必须是数组")
            parameter_names = set()
            provider_targets = set()
            for index, parameter in enumerate(parameters):
                ppath = f"{base}.parameters.{index}"
                if not isinstance(parameter, dict):
                    _fail(ppath, "必须是对象")
                name = parameter.get("name")
                if not isinstance(name, str) or not name:
                    _fail(f"{ppath}.name", "必须是非空字符串")
                if name in parameter_names:
                    _fail(f"{ppath}.name", "参数名重复")
                parameter_names.add(name)
                _nonempty_string(parameter.get("label"), f"{ppath}.label")
                parameter_type = parameter.get("type")
                if parameter_type not in KNOWN_PARAMETER_TYPES:
                    _fail(f"{ppath}.type", "不受支持")
                if "default" not in parameter:
                    _fail(f"{ppath}.default", "必须存在")
                default = parameter["default"]
                if parameter_type == "integer":
                    if type(parameter.get("min")) is not int or type(parameter.get("max")) is not int:
                        _fail(ppath, "整数参数必须包含整数 min/max")
                    if parameter["min"] > parameter["max"]:
                        _fail(ppath, "整数参数 min 不能大于 max")
                    if type(default) is not int or not parameter["min"] <= default <= parameter["max"]:
                        _fail(f"{ppath}.default", "必须位于整数范围内")
                elif parameter_type == "select":
                    options = parameter.get("options")
                    if not isinstance(options, list) or not options:
                        _fail(f"{ppath}.options", "下拉参数必须有选项")
                    if any(not isinstance(option, str) for option in options):
                        _fail(f"{ppath}.options", "选项必须是字符串")
                    if len(set(options)) != len(options):
                        _fail(f"{ppath}.options", "选项不能重复")
                    if default not in options:
                        _fail(f"{ppath}.default", "必须是下拉选项之一")
                elif parameter_type in {"text", "textarea"}:
                    if not isinstance(default, str):
                        _fail(f"{ppath}.default", "必须是字符串")
                elif parameter_type == "boolean":
                    if type(default) is not bool:
                        _fail(f"{ppath}.default", "必须是布尔值")
                provider_target = _validate_h3_provider_binding(
                    parameter, ppath, model["adapter"])
                if provider_target is not None:
                    if provider_target in provider_targets:
                        _fail(f"{ppath}.provider.provider_name",
                              "provider 目标字段重复")
                    provider_targets.add(provider_target)

            assets = model.get("assets")
            _object(assets, f"{base}.assets")
            for kind, rule in assets.items():
                asset_path = f"{base}.assets.{kind}"
                _object(rule, asset_path)
                extensions = rule.get("extensions")
                if not isinstance(extensions, list) or not extensions:
                    _fail(f"{asset_path}.extensions", "必须是非空数组")
                if any(not isinstance(ext, str) or not ext.startswith(".") or ext != ext.lower()
                       for ext in extensions):
                    _fail(f"{asset_path}.extensions", "必须是以 . 开头的小写扩展名")
                if len(set(extensions)) != len(extensions):
                    _fail(f"{asset_path}.extensions", "扩展名不能重复")
                _positive_int(rule.get("max_count"), f"{asset_path}.max_count")
                if "min_edge" in rule:
                    _positive_int(rule["min_edge"], f"{asset_path}.min_edge")
                if "max_edge" in rule:
                    _positive_int(rule["max_edge"], f"{asset_path}.max_edge")
                if "min_edge" in rule and "max_edge" in rule and rule["min_edge"] > rule["max_edge"]:
                    _fail(asset_path, "min_edge 不能大于 max_edge")
                if "aspect_ratio_min" in rule or "aspect_ratio_max" in rule:
                    if type(rule.get("aspect_ratio_min")) not in {int, float} or type(rule.get("aspect_ratio_max")) not in {int, float}:
                        _fail(asset_path, "aspect_ratio_min/max 必须是数字")
                    if not 0 < rule["aspect_ratio_min"] <= rule["aspect_ratio_max"]:
                        _fail(asset_path, "aspect_ratio_min/max 关系无效")
                transports = rule.get("transports")
                _object(transports, f"{asset_path}.transports")
                for transport, limit in transports.items():
                    limit_path = f"{asset_path}.transports.{transport}"
                    _object(limit, limit_path)
                    for key in _LIMIT_FIELDS:
                        if key in limit:
                            _positive_or_none(limit[key], f"{limit_path}.{key}")
                    if ("safe_bytes" in limit and "hard_bytes" in limit and
                            limit["safe_bytes"] is not None and limit["hard_bytes"] is not None and
                            limit["safe_bytes"] > limit["hard_bytes"]):
                        _fail(limit_path, "safe_bytes 不能大于 hard_bytes")
                    if "auto_optimize_inclusive" in limit:
                        if type(limit["auto_optimize_inclusive"]) is not bool:
                            _fail(f"{limit_path}.auto_optimize_inclusive", "必须是布尔值")
                        if "auto_optimize_bytes" not in limit:
                            _fail(f"{limit_path}.auto_optimize_bytes", "auto_optimize_inclusive 需要此字段")
            for required_kind in _ASSET_KINDS:
                if required_kind not in assets:
                    _fail(f"{base}.assets.{required_kind}", "必须存在")

            for object_name in ("modes", "warnings", "statuses", "response_fields", "probe"):
                _object(model.get(object_name), f"{base}.{object_name}")
            parameters_by_name = {
                parameter["name"]: parameter for parameter in parameters
            }
            _validate_warning_rules(
                model["warnings"], f"{base}.warnings",
                parameters_by_name, assets)
            statuses = model["statuses"]
            status_owners = {}
            for canonical in ("queued", "running", "succeeded", "failed"):
                values = statuses.get(canonical)
                if (not isinstance(values, list) or not values or
                        any(not isinstance(item, str) or not item.strip()
                            for item in values) or
                        len({item.strip().casefold() for item in values}) != len(values)):
                    _fail(f"{base}.statuses.{canonical}",
                          "必须是非空且不重复的状态字符串数组")
                for item in values:
                    normalized = item.strip().casefold()
                    if normalized in status_owners:
                        _fail(
                            f"{base}.statuses.{canonical}",
                            f"不能与 {status_owners[normalized]} 类别重复")
                    status_owners[normalized] = canonical
            response_fields = model["response_fields"]
            for field in ("task_id", "video_url", "error"):
                paths = response_fields.get(field)
                if (not isinstance(paths, list) or not paths or
                        any(not isinstance(item, str) or not item.strip()
                            for item in paths)):
                    _fail(f"{base}.response_fields.{field}",
                          "必须是非空路径字符串数组")
            for kind, rule in assets.items():
                recommended = rule.get("recommended")
                if recommended is None:
                    continue
                recommended_path = f"{base}.assets.{kind}.recommended"
                _object(recommended, recommended_path)
                _validate_recommended_rules(
                    recommended, recommended_path, kind, rule,
                    parameters_by_name)
            probe = model["probe"]
            if type(probe.get("supported")) is not bool:
                _fail(f"{base}.probe.supported", "必须是布尔值")
            if probe["supported"]:
                if not isinstance(endpoints.get("materials"), str) or not endpoints["materials"].startswith("/"):
                    _fail(f"{base}.probe", "supported 为 true 时需要 materials endpoint")
                _positive_int(probe.get("max_bytes"), f"{base}.probe.max_bytes")
                _positive_int(probe.get("precision_bytes"), f"{base}.probe.precision_bytes")
                safe_ratio = probe.get("safe_ratio")
                if type(safe_ratio) not in {int, float} or not 0 < safe_ratio <= 1:
                    _fail(f"{base}.probe.safe_ratio", "必须满足 0 < safe_ratio <= 1")

    def get(self, model_id):
        try:
            return copy.deepcopy(self._models[model_id])
        except KeyError as exc:
            raise RegistryError(f"不支持的模型: {model_id}") from exc

    def public_models(self):
        return [self.get(model_id) for model_id in self.supported_ids]

    def file_rule(self, model_id, kind, transport="multipart"):
        model = self.get(model_id)
        try:
            rule = model["assets"][kind]
        except KeyError as exc:
            raise RegistryError(f"不支持的资源类型: {kind}") from exc
        result = copy.deepcopy(rule)
        result["transport"] = copy.deepcopy(rule["transports"].get(transport, {}))
        return result


DEFAULT_REGISTRY = ModelRegistry.load(Path(__file__).with_name("model_registry.json"))
