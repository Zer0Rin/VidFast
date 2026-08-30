#!/usr/bin/env python3
"""Isolated VidFast browser-test server with a deterministic fake provider."""

import signal
import sys
import tempfile
import threading
import base64
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from vidfast_webui import WebUIApp, create_server  # noqa: E402
from vidfast_native_llm import NativeLLMService  # noqa: E402


class FakeComfyHandler(BaseHTTPRequestHandler):
    png = base64.b64decode((
        ROOT / "canvas_ui" / "e2e" / "fixtures" / "reference.png.b64"
    ).read_text(encoding="utf-8").strip())

    def log_message(self, *_args):
        return

    def _send(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        if self.path == "/upload/image":
            self.server.upload_seen = bool(body)  # type: ignore[attr-defined]
            payload = json.dumps({"name": "vidfast/reference.png"}).encode()
            self._send(200, payload, "application/json")
            return
        if self.path == "/prompt":
            self.server.prompt_payload = json.loads(body)  # type: ignore[attr-defined]
            payload = json.dumps({"prompt_id": "comfy-e2e-1"}).encode()
            self._send(200, payload, "application/json")
            return
        if self.path == "/v1/chat/completions":
            payload = json.loads(body)
            calls = getattr(self.server, "llm_payloads", [])  # type: ignore[attr-defined]
            calls.append(payload)
            self.server.llm_payloads = calls  # type: ignore[attr-defined]
            user = payload.get("messages", [{}])[-1].get("content", "")
            if isinstance(user, list):
                prompt = next((part.get("text", "") for part in user
                               if isinstance(part, dict) and part.get("type") == "text"), "")
                image_count = sum(1 for part in user
                                  if isinstance(part, dict) and part.get("type") == "image_url")
            else:
                prompt = str(user)
                image_count = 0
            response = json.dumps({
                "choices": [{"message": {
                    "content": f"原生 LLM 回复：{prompt}（图片 {image_count} 张）",
                }}],
                "usage": {"total_tokens": 16},
            }, ensure_ascii=False).encode()
            self._send(200, response, "application/json")
            return
        self._send(404, b"{}", "application/json")

    def do_GET(self):
        if self.path == "/state":
            payload = json.dumps({
                "upload_seen": getattr(self.server, "upload_seen", False),
                "prompt_payload": getattr(self.server, "prompt_payload", None),
                "llm_payloads": getattr(self.server, "llm_payloads", []),
            }).encode()
            self._send(200, payload, "application/json")
            return
        if self.path == "/history/comfy-e2e-1":
            payload = json.dumps({"comfy-e2e-1": {"outputs": {
                "9": {"images": [{
                    "filename": "comfy-result.png", "subfolder": "", "type": "output",
                }]},
            }}}).encode()
            self._send(200, payload, "application/json")
            return
        if self.path.startswith("/view?"):
            self._send(200, self.png, "image/png")
            return
        self._send(404, b"{}", "application/json")


class ProviderGate:
    def __init__(self):
        self.condition = threading.Condition()
        self.queued = set()
        self.running = set()
        self.queued_released = set()
        self.running_released = set()
        self.calls = 0
        self.workers = 0

    def next_call(self):
        with self.condition:
            self.calls += 1
            return self.calls

    def next_worker(self):
        with self.condition:
            self.workers += 1
            return self.workers

    def observe(self, jobs):
        with self.condition:
            for job in jobs:
                if job.get("status") == "queued":
                    self.queued.add(job.get("id"))
                if job.get("status") == "running":
                    self.running.add(job.get("id"))
            self.condition.notify_all()

    def release(self, job):
        with self.condition:
            if job.get("status") == "queued":
                self.queued_released.add(job.get("id"))
            if job.get("status") == "running":
                self.running_released.add(job.get("id"))
            self.condition.notify_all()

    def wait_for(self, collection, count, label):
        with self.condition:
            if not self.condition.wait_for(
                    lambda: len(collection) >= count, timeout=30):
                raise AssertionError(f"browser never observed fake {label} state")


class FakeClient:
    def __init__(self, gate):
        self.gate = gate

    def generate(self, **kwargs):
        call = self.gate.next_call()
        kwargs["on_task"]("platform-e2e-1")
        self.gate.wait_for(self.gate.running_released, call, "running")
        return {
            "success": True,
            "model": kwargs["model"],
            "task_id": "platform-e2e-1",
            "status": "succeeded",
            "video_url": f"https://fake.invalid/result-{call}.mp4",
            "usage": {"fake": True},
            "error": None,
        }

    def download_video(self, _url, destination):
        path = Path(destination)
        path.write_bytes(b"vidfast-e2e-video")
        return str(path)

    def query_task(self, *_args, **_kwargs):
        raise AssertionError("browser test must never query the network")


class GatedThread:
    def __init__(self, gate, target, daemon=True):
        self.gate = gate
        self.target = target
        self.daemon = daemon
        self.thread = None

    def start(self):
        worker = self.gate.next_worker()

        def run():
            self.gate.wait_for(self.gate.queued_released, worker, "queued")
            self.target()

        self.thread = threading.Thread(target=run, daemon=self.daemon)
        self.thread.start()


class E2EApp(WebUIApp):
    def __init__(self, gate, **kwargs):
        self.gate = gate
        super().__init__(**kwargs)

    def list_jobs(self):
        jobs = super().list_jobs()
        self.gate.observe(jobs)
        return jobs

    def public_job(self, job_id):
        job = super().public_job(job_id)
        self.gate.release(job)
        return job


def main():
    temporary = tempfile.TemporaryDirectory(prefix="vidfast-canvas-e2e-")
    comfy_server = ThreadingHTTPServer(("127.0.0.1", 18766), FakeComfyHandler)
    comfy_thread = threading.Thread(target=comfy_server.serve_forever, daemon=True)
    comfy_thread.start()
    gate = ProviderGate()
    app = E2EApp(
        gate,
        web_root=ROOT / "webui",
        output_root=Path(temporary.name) / "output",
        key_loader=lambda: "configured-for-fake-provider",
        client_factory=lambda **_kwargs: FakeClient(gate),
        thread_factory=lambda target, daemon=True: GatedThread(
            gate, target, daemon),
    )
    llm_secret = {"value": ""}
    app.native_llm_service = NativeLLMService(
        Path(temporary.name) / "output" / "canvas" / "llm",
        app.canvas_store, app.canvas_asset_store,
        key_loader=lambda: llm_secret["value"],
        key_saver=lambda value: llm_secret.update(value=value),
    )
    app.comfyui_service.configure(["http://127.0.0.1:18766"])
    server = create_server("127.0.0.1", 18765, app)

    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        comfy_server.shutdown()
        comfy_server.server_close()
        temporary.cleanup()


if __name__ == "__main__":
    main()
