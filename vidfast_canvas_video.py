#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Reusable durable video execution for VidFast MCP canvas tools."""

import copy
import json
import mimetypes
import os
import secrets
import tempfile
import time
from pathlib import Path

from vidfast_canvas_store import CanvasStoreError, ID_RE
from vidfast_registry import DEFAULT_REGISTRY
from vidfast_settings import LocalSettingsStore
from vidfast_safety import sanitize_text
from vidfast_video import (
    API_KEY_ENV, DEFAULT_BASE_URL, VidFastVideoClient, load_keychain_api_key,
)


class CanvasVideoError(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def _atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = Path(str(path) + ".tmp")
    descriptor = None
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = None
            json.dump(value, handle, ensure_ascii=False, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


class CanvasVideoExecutor:
    def __init__(self, output_root, run_service, canvas_store, asset_store,
                 task_store, client_factory=None, registry=DEFAULT_REGISTRY,
                 clock=time.time, id_factory=lambda: secrets.token_urlsafe(12),
                 poll_interval=5, poll_limit=240):
        self.output_root = Path(output_root)
        self.root = self.output_root / "canvas" / "video"
        self.runs_root = self.root / "runs"
        self.tmp_root = self.root / "tmp"
        self.runs_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.tmp_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.run_service = run_service
        self.canvas_store = canvas_store
        self.asset_store = asset_store
        self.task_store = task_store
        self.registry = registry
        self.clock = clock
        self.id_factory = id_factory
        self.poll_interval = poll_interval
        self.poll_limit = poll_limit
        if client_factory is None:
            settings = LocalSettingsStore(
                self.output_root / "settings.json", DEFAULT_BASE_URL)

            def default_factory():
                api_key = os.environ.get(API_KEY_ENV) or load_keychain_api_key()
                if not api_key:
                    raise CanvasVideoError(
                        "api_key_missing", "尚未配置 VidFast API Key", 409)
                return VidFastVideoClient(
                    api_key=api_key, base_url=settings.get_base_url(),
                    registry=self.registry)

            client_factory = default_factory
        self.client_factory = client_factory

    @staticmethod
    def _id(value, label):
        if not isinstance(value, str) or ID_RE.fullmatch(value) is None:
            raise CanvasVideoError("invalid_id", f"{label}无效")
        return value

    def _state_path(self, job_id):
        return self.runs_root / f"{self._id(job_id, '任务 ID')}.json"

    def has_run(self, job_id):
        try:
            return self._state_path(job_id).is_file()
        except CanvasVideoError:
            return False

    def _load_state(self, job_id):
        try:
            state = json.loads(self._state_path(job_id).read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise CanvasVideoError("job_not_found", "视频任务不存在", 404) from error
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise CanvasVideoError("job_corrupt", "视频任务状态损坏", 500) from error
        if not isinstance(state, dict) or state.get("schema_version") != 1:
            raise CanvasVideoError("job_corrupt", "视频任务状态无效", 500)
        return state

    def _save_state(self, state, **changes):
        state.update(copy.deepcopy(changes))
        state["updated_at"] = int(self.clock())
        _atomic_json(self._state_path(state["job_id"]), state)
        return state

    def prepare_run(self, canvas_id, node_id, session_id):
        return self.run_service.prepare_run(canvas_id, node_id, session_id)

    def submit_run(self, token, snapshot, session_id):
        consumed = self.run_service.consume_run(token, snapshot, session_id)
        job_id = self._id(self.id_factory(), "任务 ID")
        state = {
            "schema_version": 1, "job_id": job_id, "status": "queued",
            "task_id": None, "request": consumed["request"],
            "asset_ids": consumed["asset_ids"],
            "provenance": consumed["provenance"],
            "created_at": int(self.clock()), "updated_at": int(self.clock()),
        }
        _atomic_json(self._state_path(job_id), state)
        request = consumed["request"]
        provenance = consumed["provenance"]
        self.task_store.put(job_id, {
            "status": "queued", "provider": "video",
            "model": request["model"], "prompt": request["prompt"],
            "task_id": None, "source": "canvas", **provenance,
        })
        return {
            "job_id": job_id, "run_id": provenance["run_id"],
            "status": "queued",
        }

    def _paths(self, state):
        return {
            field_id: str(self.asset_store.resolve_content(asset_id)[0])
            for field_id, asset_id in state["asset_ids"].items()
        }

    @staticmethod
    def _group_paths(request, paths, name):
        return [paths[field_id] for field_id in request["groups"].get(name, [])]

    def _submit(self, state, client):
        request = state["request"]
        paths = self._paths(state)
        model = self.registry.get(request["model"])
        parameters = {
            item["name"]: copy.deepcopy(request[item["name"]])
            for item in model["parameters"]
        }
        first = self._group_paths(request, paths, "first_frame")
        last = self._group_paths(request, paths, "last_frame")

        def on_task(task_id):
            self._save_state(state, status="running", task_id=task_id)
            self.task_store.update(
                state["job_id"], status="running", task_id=task_id, error=None)

        return client.generate(
            model=request["model"], prompt=request["prompt"],
            first_frame=first[0] if first else None,
            last_frame=last[0] if last else None,
            reference_images=self._group_paths(request, paths, "reference_images"),
            reference_videos=self._group_paths(request, paths, "reference_videos"),
            reference_audios=self._group_paths(request, paths, "reference_audios"),
            parameters=parameters, on_task=on_task,
            on_status=lambda status: self.task_store.update(
                state["job_id"], provider_status=status),
        )

    def _recover(self, state, client):
        query = None
        for _attempt in range(self.poll_limit):
            query = client.query_task(state["request"]["model"], state["task_id"])
            if client._is_terminal(state["request"]["model"], query):
                return client._finalize(
                    state["request"]["model"], state["task_id"], query)
            self.task_store.update(
                state["job_id"], status="running",
                provider_status=client._status_of(state["request"]["model"], query))
            if self.poll_interval:
                time.sleep(self.poll_interval)
        raise CanvasVideoError("video_timeout", "视频任务查询超时", 504)

    def _append_result(self, state, asset_id):
        provenance = state["provenance"]
        for _attempt in range(5):
            canvas = self.canvas_store.get_canvas(provenance["canvas_id"])
            source = next((node for node in canvas["nodes"]
                           if node["id"] == provenance["node_id"]), None)
            if source is None:
                return False
            result_id = f"result-{provenance['run_id']}"
            if any(node["id"] == result_id for node in canvas["nodes"]):
                return True
            result = {
                "id": result_id, "type": "result",
                "position": {
                    "x": source["position"]["x"] + 320,
                    "y": source["position"]["y"],
                },
                "data": {
                    "run_id": provenance["run_id"], "task_id": state.get("task_id"),
                    "source": "video", "output_kind": "video",
                    "asset_ids": [asset_id], "summary": "视频生成完成",
                    "status": "completed", "completed_at": int(self.clock()),
                },
            }
            document = {
                "title": canvas["title"], "composer": canvas.get("composer"),
                "nodes": canvas["nodes"] + [result],
                "edges": canvas["edges"] + [{
                    "id": f"edge-{provenance['run_id']}",
                    "source": source["id"], "target": result_id,
                }],
                "viewport": canvas["viewport"],
            }
            try:
                self.canvas_store.save_canvas(canvas["id"], canvas["revision"], document)
                return True
            except CanvasStoreError as error:
                if error.code != "canvas_conflict":
                    raise
        raise CanvasVideoError("canvas_conflict", "视频结果暂时无法挂接到画布", 409)

    def _finish(self, state, client, result):
        if result.get("success") is not True or not result.get("video_url"):
            raise CanvasVideoError(
                "video_failed", result.get("error") or "视频任务未返回成功结果", 502)
        task_id = result.get("task_id") or state.get("task_id")
        if task_id and not state.get("task_id"):
            self._save_state(state, status="downloading", task_id=task_id)
        self.task_store.update(
            state["job_id"], status="downloading", task_id=task_id,
            provider_status=result.get("status"), usage=result.get("usage"),
            source_url=result.get("video_url"), error=None)
        existing = state.get("result_asset_id")
        if existing:
            asset_id = existing
        else:
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f"{state['job_id']}-", suffix=".mp4", dir=self.tmp_root)
            os.close(descriptor)
            temporary = Path(temporary_name)
            try:
                saved = Path(client.download_video(result["video_url"], str(temporary)))
                data = saved.read_bytes()
                project_id = self.canvas_store.get_canvas(
                    state["provenance"]["canvas_id"])["project_id"]
                display_stem = Path(
                    state["request"].get("save_name") or "video-result").stem
                asset = self.asset_store.import_bytes(
                    project_id, f"{display_stem or 'video-result'}.mp4",
                    mimetypes.guess_type(saved.name)[0] or "video/mp4", data)
                asset_id = asset["id"]
                self._save_state(state, status="importing", result_asset_id=asset_id)
            finally:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
        attached = self._append_result(state, asset_id)
        self._save_state(state, status="succeeded", attached=attached)
        return self.task_store.update(
            state["job_id"], status="succeeded", task_id=task_id,
            error=None, result_asset_ids=[asset_id], attached=attached)

    def execute(self, job_id):
        try:
            state = self._load_state(job_id)
            client = self.client_factory()
            result = (self._recover(state, client) if state.get("task_id")
                      else self._submit(state, client))
            return self._finish(state, client, result)
        except Exception as error:
            message = sanitize_text(str(error) or "视频任务执行失败", 512)
            try:
                state = self._load_state(job_id)
                self._save_state(state, status="failed", error=message)
            except CanvasVideoError:
                pass
            return self.task_store.update(job_id, status="failed", error=message)


__all__ = ["CanvasVideoError", "CanvasVideoExecutor"]
