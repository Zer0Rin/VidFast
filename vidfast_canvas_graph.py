#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Revision-safe structured graph patches for browser and MCP callers."""

import copy
import hashlib
import json
import threading

from vidfast_canvas_store import CanvasStoreError, ID_RE


OPERATION_FIELDS = {
    "add_nodes": {"op", "nodes"},
    "update_nodes": {"op", "updates"},
    "move_nodes": {"op", "positions"},
    "connect_nodes": {"op", "edges"},
    "delete_nodes": {"op", "ids"},
    "set_project": {"op", "project_id"},
    "set_codex_binding": {"op", "binding"},
}


class CanvasGraphService:
    """Apply a closed batch to a canvas and persist exactly one revision."""

    def __init__(self, canvas_store, asset_store=None, replay_limit=500):
        self.canvas_store = canvas_store
        self.asset_store = asset_store
        self.replay_limit = replay_limit
        self._replays = {}
        self._lock = threading.RLock()

    @staticmethod
    def _invalid(message):
        raise CanvasStoreError("invalid_patch", message)

    @staticmethod
    def _canonical_digest(operations):
        try:
            payload = json.dumps(
                operations, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeError) as error:
            raise CanvasStoreError(
                "invalid_patch", "画布补丁不是有效 JSON") from error
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def _id(value, label):
        if not isinstance(value, str) or ID_RE.fullmatch(value) is None:
            raise CanvasStoreError("invalid_patch", f"{label}无效")
        return value

    def _replay(self, canvas_id, key, digest):
        record = self._replays.get((canvas_id, key))
        if record is None:
            return None
        if record["digest"] != digest:
            raise CanvasStoreError(
                "idempotency_mismatch", "同一幂等键不能用于不同补丁", 409)
        return copy.deepcopy(record["canvas"])

    def _remember(self, canvas_id, key, digest, canvas):
        self._replays[(canvas_id, key)] = {
            "digest": digest, "canvas": copy.deepcopy(canvas),
        }
        while len(self._replays) > self.replay_limit:
            self._replays.pop(next(iter(self._replays)))

    def apply(self, canvas_id, base_revision, operations, idempotency_key):
        canvas_id = self._id(canvas_id, "画布 ID")
        idempotency_key = self._id(idempotency_key, "幂等键")
        if not isinstance(operations, list) or not operations or len(operations) > 200:
            self._invalid("画布补丁必须包含 1–200 个操作")
        digest = self._canonical_digest(operations)
        with self._lock:
            replay = self._replay(canvas_id, idempotency_key, digest)
            if replay is not None:
                return replay
            current = self.canvas_store.get_canvas(canvas_id)
            document = {
                "title": current["title"],
                "composer": copy.deepcopy(current["composer"]),
                "nodes": copy.deepcopy(current["nodes"]),
                "edges": copy.deepcopy(current["edges"]),
                "viewport": copy.deepcopy(current["viewport"]),
            }
            project_id = current["project_id"]
            binding = copy.deepcopy(current["codex_binding"])
            for operation in operations:
                project_id, binding = self._apply_operation(
                    document, project_id, binding, operation)
            if project_id != current["project_id"]:
                self._validate_asset_project(document, project_id)
            saved = self.canvas_store.save_canvas_patch(
                canvas_id, base_revision, document,
                project_id=project_id,
                codex_binding=binding,
            )
            self._remember(canvas_id, idempotency_key, digest, saved)
            return copy.deepcopy(saved)

    def _apply_operation(self, document, project_id, binding, operation):
        if not isinstance(operation, dict):
            self._invalid("画布补丁操作必须是对象")
        name = operation.get("op")
        if name not in OPERATION_FIELDS or set(operation) != OPERATION_FIELDS[name]:
            self._invalid("画布补丁操作或字段无效")
        node_ids = {node.get("id") for node in document["nodes"]}
        edge_ids = {edge.get("id") for edge in document["edges"]}
        if name == "add_nodes":
            nodes = operation["nodes"]
            if not isinstance(nodes, list):
                self._invalid("新增节点必须是数组")
            for node in nodes:
                if not isinstance(node, dict):
                    self._invalid("新增节点必须是对象")
                node_id = self._id(node.get("id"), "节点 ID")
                if node_id in node_ids:
                    self._invalid("节点 ID 已存在")
                node_ids.add(node_id)
                document["nodes"].append(copy.deepcopy(node))
        elif name == "update_nodes":
            updates = operation["updates"]
            if not isinstance(updates, list):
                self._invalid("节点更新必须是数组")
            by_id = {node["id"]: node for node in document["nodes"]}
            for update in updates:
                if not isinstance(update, dict) or set(update) != {"id", "data"}:
                    self._invalid("节点更新字段无效")
                node = by_id.get(self._id(update["id"], "节点 ID"))
                if node is None or not isinstance(update["data"], dict):
                    self._invalid("要更新的节点不存在或数据无效")
                node["data"].update(copy.deepcopy(update["data"]))
        elif name == "move_nodes":
            positions = operation["positions"]
            if not isinstance(positions, dict):
                self._invalid("节点位置必须是对象")
            by_id = {node["id"]: node for node in document["nodes"]}
            for node_id, position in positions.items():
                node = by_id.get(self._id(node_id, "节点 ID"))
                if node is None or not isinstance(position, dict) or set(position) != {"x", "y"}:
                    self._invalid("要移动的节点不存在或位置无效")
                node["position"] = copy.deepcopy(position)
        elif name == "connect_nodes":
            edges = operation["edges"]
            if not isinstance(edges, list):
                self._invalid("新增连线必须是数组")
            for edge in edges:
                if not isinstance(edge, dict):
                    self._invalid("新增连线必须是对象")
                edge_id = self._id(edge.get("id"), "连线 ID")
                if edge_id in edge_ids:
                    self._invalid("连线 ID 已存在")
                edge_ids.add(edge_id)
                document["edges"].append(copy.deepcopy(edge))
        elif name == "delete_nodes":
            ids = operation["ids"]
            if not isinstance(ids, list):
                self._invalid("删除节点 ID 必须是数组")
            removed = {self._id(item, "节点 ID") for item in ids}
            if not removed.issubset(node_ids):
                self._invalid("要删除的节点不存在")
            document["nodes"] = [
                node for node in document["nodes"] if node["id"] not in removed]
            document["edges"] = [
                edge for edge in document["edges"]
                if edge["source"] not in removed and edge["target"] not in removed]
        elif name == "set_project":
            project_id = self._id(operation["project_id"], "项目 ID")
        else:
            if not isinstance(operation["binding"], dict):
                self._invalid("Codex 绑定状态必须是对象")
            binding = copy.deepcopy(operation["binding"])
        return project_id, binding

    def _validate_asset_project(self, document, project_id):
        if self.asset_store is None:
            return
        for node in document["nodes"]:
            if node.get("type") != "asset":
                continue
            asset_id = node.get("data", {}).get("asset_id")
            if asset_id is None:
                continue
            asset = self.asset_store.get(asset_id)
            if asset["project_id"] != project_id:
                raise CanvasStoreError(
                    "asset_project_mismatch",
                    "画布引用的素材不属于目标项目", 409)


__all__ = ["CanvasGraphService", "OPERATION_FIELDS"]
