#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Typed canvas runs, paid-run confirmations, and result reconciliation."""

import copy
import hashlib
import hmac
import json
import math
import secrets
import threading
import time
import uuid

from vidfast_canvas_assets import CanvasAssetError
from vidfast_canvas_store import CanvasStoreError, ID_RE
from vidfast_registry import DEFAULT_REGISTRY, RegistryError


TARGET_HANDLES = {
    "prompt": ("prompt", "prompt"),
    "reference_image": ("asset", "image"),
    "first_frame": ("asset", "image"),
    "last_frame": ("asset", "image"),
    "reference_video": ("asset", "video"),
    "reference_audio": ("asset", "audio"),
}
ROLE_BY_HANDLE = {
    "reference_image": "reference",
    "first_frame": "first_frame",
    "last_frame": "last_frame",
    "reference_video": "reference",
    "reference_audio": "reference",
}
KIND_LABELS = {"image": "图片", "video": "视频", "audio": "音频"}
SNAPSHOT_FIELDS = {
    "schema_version", "canvas_id", "node_id", "run_id",
    "canvas_revision", "model", "prompt", "parameters", "save_name",
    "assets",
}
SNAPSHOT_ASSET_FIELDS = {
    "field_id", "asset_id", "kind", "role", "sha256", "name", "label",
}


class CanvasServiceError(ValueError):
    """A stable, API-ready canvas domain error."""

    def __init__(self, code, message, status=400, latest=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.latest = copy.deepcopy(latest)


def _new_id():
    return uuid.uuid4().hex


def canonical_snapshot(snapshot):
    return json.dumps(
        snapshot,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


class ConfirmationStore:
    """In-memory, session-bound, single-use confirmation capabilities."""

    def __init__(self, session_secret, clock=time.time, ttl=300):
        if isinstance(session_secret, str):
            session_secret = session_secret.encode("utf-8")
        if not isinstance(session_secret, bytes) or len(session_secret) < 16:
            raise ValueError("session_secret 必须至少包含 16 字节")
        if type(ttl) is not int or ttl <= 0:
            raise ValueError("ttl 必须是正整数")
        self._secret = session_secret
        self.clock = clock
        self.ttl = ttl
        self._items = {}
        self._lock = threading.Lock()

    def _digest(self, value):
        return hmac.new(self._secret, value, hashlib.sha256).digest()

    def _session_digest(self, session_id):
        if not isinstance(session_id, str) or not session_id:
            return self._digest(b"")
        return self._digest(session_id.encode("utf-8"))

    def issue(self, snapshot, session_id):
        try:
            snapshot_digest = self._digest(canonical_snapshot(snapshot))
        except (TypeError, ValueError, UnicodeError) as error:
            raise CanvasServiceError(
                "invalid_snapshot", "运行快照无效") from error
        token = secrets.token_urlsafe(32)
        expires_at = int(self.clock()) + self.ttl
        record = {
            "digest": snapshot_digest,
            "session_digest": self._session_digest(session_id),
            "expires_at": expires_at,
        }
        with self._lock:
            self._items[token] = record
        return token, expires_at

    def consume(self, token, snapshot, session_id):
        if not isinstance(token, str):
            token = ""
        with self._lock:
            record = self._items.pop(token, None)
        if record is None:
            raise CanvasServiceError(
                "confirmation_invalid", "确认已失效，请重新预检", 409)
        try:
            snapshot_digest = self._digest(canonical_snapshot(snapshot))
        except (TypeError, ValueError, UnicodeError) as error:
            raise CanvasServiceError(
                "confirmation_invalid", "确认内容已改变，请重新预检", 409
            ) from error
        valid = (
            self.clock() <= record["expires_at"] and
            hmac.compare_digest(record["digest"], snapshot_digest) and
            hmac.compare_digest(
                record["session_digest"], self._session_digest(session_id))
        )
        if not valid:
            raise CanvasServiceError(
                "confirmation_invalid", "确认已失效或内容已改变，请重新预检", 409)


class CanvasRunService:
    """Validate a graph into a frozen request without submitting a task."""

    def __init__(self, canvas_store, asset_store, registry=DEFAULT_REGISTRY,
                 validator=None, confirmations=None, clock=time.time,
                 id_factory=_new_id):
        self.canvas_store = canvas_store
        self.asset_store = asset_store
        self.registry = registry
        self.validator = validator
        self.clock = clock
        self.id_factory = id_factory
        self.confirmations = confirmations or ConfirmationStore(
            secrets.token_bytes(32), clock=clock)

    @staticmethod
    def _id(value, label, maximum=128):
        if (not isinstance(value, str) or len(value) > maximum or
                ID_RE.fullmatch(value) is None):
            raise CanvasServiceError("invalid_graph", f"{label} 无效")
        return value

    def _validate_request(self, payload):
        validator = self.validator
        if validator is None:
            # Imported lazily so vidfast_webui can later own this service
            # without creating an import cycle.
            from vidfast_webui import validate_job_request
            validator = validate_job_request
        try:
            return validator(payload, registry=self.registry)
        except CanvasServiceError:
            raise
        except Exception as error:
            message = str(error) or "生成参数无效"
            status = getattr(error, "status", 400)
            raise CanvasServiceError(
                "invalid_run", message, status if status < 500 else 400
            ) from error

    @staticmethod
    def _file_digest(path):
        digest = hashlib.sha256()
        try:
            with path.open("rb") as source:
                while True:
                    block = source.read(1024 * 1024)
                    if not block:
                        break
                    digest.update(block)
        except OSError as error:
            raise CanvasServiceError(
                "asset_missing", "素材内容不存在或无法读取", 404) from error
        return digest.hexdigest()

    def _live_asset(self, asset_id, project_id):
        try:
            asset = self.asset_store.get(asset_id)
            path, _mime = self.asset_store.resolve_content(asset_id)
        except CanvasAssetError as error:
            raise CanvasServiceError(
                "asset_missing", f"素材不存在或不可用：{asset_id}",
                404 if error.status == 404 else 409,
            ) from error
        if asset["project_id"] != project_id:
            raise CanvasServiceError(
                "asset_project_mismatch", "素材不属于当前项目", 409)
        digest = self._file_digest(path)
        if not hmac.compare_digest(digest, asset["sha256"]):
            raise CanvasServiceError(
                "asset_changed", "素材内容哈希已改变，请重新导入", 409)
        return asset

    @staticmethod
    def _node_map(canvas):
        return {node["id"]: node for node in canvas["nodes"]}

    def _normalized_graph(self, canvas_id, node_id, run_id):
        try:
            canvas = self.canvas_store.get_canvas(canvas_id)
        except CanvasStoreError as error:
            raise CanvasServiceError(
                error.code, str(error), error.status, latest=error.latest) from error
        node_id = self._id(node_id, "生成节点 ID")
        nodes = self._node_map(canvas)
        generation = nodes.get(node_id)
        if generation is None or generation.get("type") != "video_generation":
            raise CanvasServiceError(
                "generation_node_not_found", "视频生成节点不存在", 404)
        data = generation.get("data")
        if not isinstance(data, dict):
            raise CanvasServiceError("invalid_graph", "生成节点数据无效")
        model_id = data.get("model_id")
        try:
            model = self.registry.get(model_id)
        except RegistryError as error:
            raise CanvasServiceError("invalid_run", str(error)) from error
        parameters = data.get("parameters", {})
        if not isinstance(parameters, dict):
            raise CanvasServiceError("invalid_run", "模型参数必须是对象")

        incoming = [
            edge for edge in canvas["edges"] if edge.get("target") == node_id
        ]
        incoming.sort(key=lambda edge: (
            str(edge.get("targetHandle") or ""), edge["id"]))
        prompt_texts = []
        handle_counts = {}
        assets = []
        media_reports = []
        kind_counts = {"image": 0, "video": 0, "audio": 0}
        for edge in incoming:
            source_handle = edge.get("sourceHandle")
            if source_handle not in (None, "output"):
                raise CanvasServiceError("invalid_graph", "连线起点端口无效")
            target_handle = edge.get("targetHandle")
            rule = TARGET_HANDLES.get(target_handle)
            if rule is None:
                raise CanvasServiceError("invalid_graph", "连线目标端口无效")
            source = nodes.get(edge["source"])
            if source is None:
                raise CanvasServiceError("invalid_graph", "连线引用了不存在的节点")
            if source.get("type") == "result":
                raise CanvasServiceError(
                    "invalid_graph", "结果节点不能作为付费生成输入")
            expected_type, expected_kind = rule
            if source.get("type") != expected_type:
                raise CanvasServiceError(
                    "invalid_graph", "连线类型与目标端口不匹配")
            handle_counts[target_handle] = handle_counts.get(target_handle, 0) + 1
            if target_handle == "prompt":
                text = source.get("data", {}).get("text")
                if not isinstance(text, str) or not text.strip():
                    raise CanvasServiceError("invalid_run", "提示词节点不能为空")
                prompt_texts.append(text.strip())
                continue
            asset_id = source.get("data", {}).get("asset_id")
            self._id(asset_id, "素材 ID")
            asset = self._live_asset(asset_id, canvas["project_id"])
            if asset["kind"] != expected_kind:
                raise CanvasServiceError(
                    "invalid_graph", "素材类型与连线端口不匹配")
            kind_counts[asset["kind"]] += 1
            number = kind_counts[asset["kind"]]
            assets.append({
                "field_id": f"canvas_asset_{len(assets) + 1}",
                "asset_id": asset["id"],
                "kind": asset["kind"],
                "role": ROLE_BY_HANDLE[target_handle],
                "sha256": asset["sha256"],
                "name": asset["display_name"],
                "label": f"{KIND_LABELS[asset['kind']]} {number}",
            })
            media_reports.append({
                "label": f"{KIND_LABELS[asset['kind']]} {number}",
                "name": asset["display_name"],
                "kind": asset["kind"],
                "mime_type": asset["mime_type"],
                "size": asset["size"],
            })
        if len(prompt_texts) != 1:
            raise CanvasServiceError(
                "invalid_graph", "每次运行必须且只能连接一个提示词节点")
        if handle_counts.get("first_frame", 0) > 1:
            raise CanvasServiceError("invalid_graph", "首帧最多连接一张")
        if handle_counts.get("last_frame", 0) > 1:
            raise CanvasServiceError("invalid_graph", "尾帧最多连接一张")

        request_payload = {
            "model": model_id,
            "prompt": prompt_texts[0],
            "assets": [{
                key: item[key]
                for key in ("field_id", "label", "kind", "role", "name")
            } for item in assets],
            "confirm_extra_image_cost": True,
            "save_name": data.get("save_name"),
            **copy.deepcopy(parameters),
        }
        normalized = self._validate_request(request_payload)
        normalized_parameters = {
            definition["name"]: copy.deepcopy(normalized[definition["name"]])
            for definition in model["parameters"]
        }
        snapshot = {
            "schema_version": 1,
            "canvas_id": canvas["id"],
            "node_id": node_id,
            "run_id": run_id,
            "canvas_revision": canvas["revision"],
            "model": normalized["model"],
            "prompt": normalized["prompt"],
            "parameters": normalized_parameters,
            "save_name": normalized["save_name"],
            "assets": assets,
        }
        return canvas, model, snapshot, normalized, media_reports

    def prepare_run(self, canvas_id, node_id, session_id):
        run_id = self._id(self.id_factory(), "运行 ID", maximum=100)
        _canvas, model, snapshot, request, media_reports = self._normalized_graph(
            canvas_id, node_id, run_id)
        warning_rules = model.get("warnings", {})
        billing_note = warning_rules.get("billing_note")
        image_count = sum(
            1 for item in snapshot["assets"] if item["kind"] == "image")
        cost_after = warning_rules.get("image_cost_after")
        cost_each = warning_rules.get("image_cost_each")
        estimated_extra_cost = 0
        if (type(cost_after) is int and
                type(cost_each) in {int, float} and image_count > cost_after):
            estimated_extra_cost = round(
                (image_count - cost_after) * cost_each, 8)
        warnings = [billing_note] if billing_note else []
        if estimated_extra_cost:
            warnings.append(
                f"超出 {cost_after} 张的图片预计额外计费 "
                f"{estimated_extra_cost:g}")
        token, expires_at = self.confirmations.issue(snapshot, session_id)
        return {
            "token": token,
            "expires_at": expires_at,
            "snapshot": copy.deepcopy(snapshot),
            "request": copy.deepcopy(request),
            "asset_ids": {
                item["field_id"]: item["asset_id"]
                for item in snapshot["assets"]
            },
            "summary": {
                "model": model["label"],
                "prompt": snapshot["prompt"],
                "parameters": copy.deepcopy(snapshot["parameters"]),
                "assets": [{
                    "label": item["label"], "name": item["name"],
                    "role": item["role"],
                } for item in snapshot["assets"]],
                "media_reports": media_reports,
                "warnings": warnings,
                "estimated_extra_image_cost": estimated_extra_cost,
                "billing_note": billing_note,
            },
        }

    def _request_from_snapshot(self, snapshot):
        if not isinstance(snapshot, dict) or set(snapshot) != SNAPSHOT_FIELDS:
            raise CanvasServiceError("invalid_snapshot", "运行快照结构无效")
        if snapshot.get("schema_version") != 1:
            raise CanvasServiceError("invalid_snapshot", "运行快照版本无效")
        canvas_id = self._id(snapshot.get("canvas_id"), "画布 ID")
        node_id = self._id(snapshot.get("node_id"), "生成节点 ID")
        run_id = self._id(snapshot.get("run_id"), "运行 ID", maximum=100)
        revision = snapshot.get("canvas_revision")
        if type(revision) is not int or revision < 0:
            raise CanvasServiceError("invalid_snapshot", "画布修订号无效")
        try:
            canvas = self.canvas_store.get_canvas(canvas_id)
            model = self.registry.get(snapshot.get("model"))
        except (CanvasStoreError, RegistryError) as error:
            raise CanvasServiceError(
                "invalid_snapshot", "运行快照引用的画布或模型不存在", 409
            ) from error
        prompt = snapshot.get("prompt")
        parameters = snapshot.get("parameters")
        assets = snapshot.get("assets")
        save_name = snapshot.get("save_name")
        if (not isinstance(prompt, str) or not prompt.strip() or
                not isinstance(parameters, dict) or not isinstance(assets, list) or
                not isinstance(save_name, str)):
            raise CanvasServiceError("invalid_snapshot", "运行快照内容无效")
        expected_parameters = {item["name"] for item in model["parameters"]}
        if set(parameters) != expected_parameters:
            raise CanvasServiceError("invalid_snapshot", "运行参数集合无效")

        request_assets = []
        asset_ids = {}
        kind_counts = {"image": 0, "video": 0, "audio": 0}
        for index, item in enumerate(assets, 1):
            if not isinstance(item, dict) or set(item) != SNAPSHOT_ASSET_FIELDS:
                raise CanvasServiceError("invalid_snapshot", "素材快照结构无效")
            asset_id = self._id(item.get("asset_id"), "素材 ID")
            field_id = f"canvas_asset_{index}"
            if item.get("field_id") != field_id:
                raise CanvasServiceError("invalid_snapshot", "素材字段顺序无效")
            asset = self._live_asset(asset_id, canvas["project_id"])
            if (item.get("kind") != asset["kind"] or
                    item.get("name") != asset["display_name"] or
                    not isinstance(item.get("sha256"), str) or
                    not hmac.compare_digest(item["sha256"], asset["sha256"])):
                raise CanvasServiceError(
                    "asset_changed", "素材元数据已改变，请重新预检", 409)
            if item.get("role") not in {"reference", "first_frame", "last_frame"}:
                raise CanvasServiceError("invalid_snapshot", "素材用途无效")
            kind_counts[asset["kind"]] += 1
            expected_label = f"{KIND_LABELS[asset['kind']]} {kind_counts[asset['kind']]}"
            if item.get("label") != expected_label:
                raise CanvasServiceError("invalid_snapshot", "素材编号无效")
            request_assets.append({
                "field_id": field_id,
                "label": expected_label,
                "kind": asset["kind"],
                "role": item["role"],
                "name": asset["display_name"],
            })
            asset_ids[field_id] = asset_id
        request = self._validate_request({
            "model": snapshot["model"],
            "prompt": prompt,
            "assets": request_assets,
            "save_name": save_name,
            "confirm_extra_image_cost": True,
            **copy.deepcopy(parameters),
        })
        provenance = {
            "source": "canvas", "canvas_id": canvas_id,
            "node_id": node_id, "run_id": run_id,
        }
        return request, asset_ids, provenance

    def consume_run(self, token, snapshot, session_id):
        self.confirmations.consume(token, snapshot, session_id)
        request, asset_ids, provenance = self._request_from_snapshot(snapshot)
        return {
            "request": request,
            "asset_ids": asset_ids,
            "provenance": provenance,
        }

    @staticmethod
    def _job_values(jobs):
        if isinstance(jobs, dict):
            return list(jobs.values())
        return list(jobs) if isinstance(jobs, (list, tuple)) else []

    def pending_results(self, canvas_id, jobs):
        canvas = self.canvas_store.get_canvas(canvas_id)
        existing = {
            node.get("data", {}).get("run_id")
            for node in canvas["nodes"] if node.get("type") == "result"
        }
        pending = []
        for job in self._job_values(jobs):
            if not isinstance(job, dict):
                continue
            job_id = job.get("id")
            run_id = job.get("run_id")
            node_id = job.get("node_id")
            if (job.get("status") != "succeeded" or
                    job.get("provider") in {"comfyui", "video"} or
                    job.get("source") != "canvas" or
                    job.get("canvas_id") != canvas_id or
                    run_id in existing or
                    not isinstance(job_id, str) or ID_RE.fullmatch(job_id) is None or
                    not isinstance(run_id, str) or ID_RE.fullmatch(run_id) is None or
                    not isinstance(node_id, str) or ID_RE.fullmatch(node_id) is None):
                continue
            updated_at = job.get("updated_at")
            if type(updated_at) is not int or updated_at < 0:
                updated_at = 0
            pending.append({
                "id": job_id,
                "run_id": run_id,
                "node_id": node_id,
                "task_id": job_id,
                "media_url": f"/media/{job_id}",
                "completed_at": updated_at,
            })
        pending.sort(key=lambda item: (item["completed_at"], item["id"]))
        return pending

    def mark_result_added(self, canvas_id, base_revision, run_id, jobs,
                          position=None):
        run_id = self._id(run_id, "运行 ID", maximum=100)
        canvas = self.canvas_store.get_canvas(canvas_id)
        for node in canvas["nodes"]:
            if (node.get("type") == "result" and
                    node.get("data", {}).get("run_id") == run_id):
                return {
                    "created": False,
                    "result": copy.deepcopy(node),
                    "canvas": canvas,
                }
        job = next(
            (item for item in self.pending_results(canvas_id, jobs)
             if item["run_id"] == run_id),
            None,
        )
        if job is None:
            raise CanvasServiceError(
                "result_not_ready", "没有可补建的成功任务结果", 409)
        generation = next(
            (node for node in canvas["nodes"]
             if node["id"] == job["node_id"] and
             node["type"] == "video_generation"),
            None,
        )
        if generation is None:
            raise CanvasServiceError(
                "generation_node_not_found", "原视频生成节点不存在", 409)
        result_id = self._id(f"result-{run_id}", "结果节点 ID")
        edge_id = self._id(f"edge-{run_id}", "结果连线 ID")
        if any(node["id"] == result_id for node in canvas["nodes"]):
            raise CanvasServiceError("result_id_conflict", "结果节点 ID 冲突", 409)
        if any(edge["id"] == edge_id for edge in canvas["edges"]):
            raise CanvasServiceError("result_id_conflict", "结果连线 ID 冲突", 409)
        if position is None:
            position = {
                "x": generation["position"]["x"] + 360,
                "y": generation["position"]["y"],
            }
        if (not isinstance(position, dict) or
                any(isinstance(position.get(key), bool) or
                    not isinstance(position.get(key), (int, float)) or
                    not math.isfinite(position[key]) for key in ("x", "y"))):
            raise CanvasServiceError("invalid_position", "结果节点位置无效")
        result = {
            "id": result_id,
            "type": "result",
            "position": {"x": position["x"], "y": position["y"]},
            "data": {
                "run_id": run_id,
                "task_id": job["task_id"],
                "media_url": job["media_url"],
                "completed_at": job["completed_at"],
            },
        }
        edge = {
            "id": edge_id,
            "source": generation["id"],
            "target": result_id,
            "sourceHandle": "video_result",
            "targetHandle": "video_result",
        }
        document = {
            "title": canvas["title"],
            "nodes": canvas["nodes"] + [result],
            "edges": canvas["edges"] + [edge],
            "viewport": canvas["viewport"],
        }
        try:
            saved = self.canvas_store.save_canvas(
                canvas_id, base_revision, document)
        except CanvasStoreError as error:
            raise CanvasServiceError(
                error.code, str(error), error.status, latest=error.latest) from error
        return {"created": True, "result": result, "canvas": saved}


__all__ = [
    "CanvasRunService", "CanvasServiceError", "ConfirmationStore",
    "canonical_snapshot", "TARGET_HANDLES", "ROLE_BY_HANDLE",
]
