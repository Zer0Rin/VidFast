# VidFast Native Canvas Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a VidFast-native project canvas where users connect persistent media and prompt nodes to Seedance/H3 generation nodes, explicitly confirm each paid run, and receive recoverable result nodes backed by the existing global task system.

**Architecture:** Keep the current loopback-only Python HTTP service, model registry, media safety, adapters, task store, and quick-generation page. Add focused Python canvas storage/service modules and a separately built React + React Flow application served at `/canvas/`; both workspaces share `/api/jobs` and the same persisted task records.

**Tech Stack:** Python 3 standard library and existing VidFast modules; React 19.2.8; React DOM 19.2.8; `@xyflow/react` 12.11.5; Vite 8.2.2; `@vitejs/plugin-react` 6.1.1; TypeScript 7.0.2; Vitest 4.1.11; jsdom 30.0.1; Testing Library React 16.3.3; Testing Library DOM 10.4.1; jest-dom 7.0.1; Playwright Test 1.62.1. Vite 8 requires Node `^20.19.0 || >=22.12.0`; use Node 22.12 or newer for development.

## Global Constraints

- Keep the existing quick-generation workspace as the default route `/`; add `/canvas/` as a top-level sibling workspace.
- Phase one has exactly four persisted node types: `asset`, `prompt`, `video_generation`, and `result`.
- Connections never execute work. Only an explicit click on a generation node may begin a paid flow.
- Every canvas paid run requires server preflight plus a short-lived, single-use confirmation token bound to the exact normalized snapshot.
- Every successful rerun creates one new result node; it never overwrites an earlier result node.
- Canvas tasks use the existing `PersistentTaskStore`, recovery polling, download behavior, sanitization, and global task list.
- Persist no API key, authorization header, provider raw response, signed input URL, confirmation token, or original absolute input path in canvas or public task JSON.
- Keep the WebUI loopback-only and continue requiring `X-VidFast-Session` for every state-changing request.
- Store imported assets as managed copies; never move, rewrite, or delete the user's original file.
- Do not import runtime code, provider settings, tasks, or saved data from the untracked `画布/` directory.
- All automated tests are offline and must intercept every remote provider request.
- Commit `canvas_ui/package-lock.json` and the production `webui/canvas/` build so end users do not need Node.js.
- Preserve unrelated user changes and never stage the untracked `画布/` directory.

---

## File Structure

### Python runtime

- Create `vidfast_canvas_store.py`: versioned project/canvas persistence, revision locking, trash, atomic JSON writes, and schema validation.
- Create `vidfast_canvas_assets.py`: managed asset import, MIME verification, content hashing, references, trash, restore, and safe content resolution.
- Create `vidfast_canvas_service.py`: typed graph validation, normalized run snapshots, confirmation tokens, task provenance, and result reconciliation.
- Modify `vidfast_webui.py`: dependency injection, managed-path media preparation, Canvas API routing, safe static serving, and `/canvas/` entry.
- Modify `vidfast_task_store.py`: closed serializers for `source`, `canvas_id`, `node_id`, and `run_id`.

### Python tests

- Create `test_vidfast_canvas_store.py`.
- Create `test_vidfast_canvas_assets.py`.
- Create `test_vidfast_canvas_service.py`.
- Modify `test_vidfast_task_store.py`.
- Modify `test_vidfast_webui.py`.

### Canvas frontend source

- Create `canvas_ui/package.json`, `canvas_ui/package-lock.json`, `canvas_ui/tsconfig.json`, `canvas_ui/vite.config.ts`, and `canvas_ui/playwright.config.ts`.
- Create `canvas_ui/index.html` and `canvas_ui/src/main.tsx`.
- Create `canvas_ui/src/types.ts`: all API, node, edge, snapshot, and task types.
- Create `canvas_ui/src/api.ts`: session-aware Canvas and task API client.
- Create `canvas_ui/src/App.tsx`: header, project browser, task drawer, editor, and inspector composition.
- Create `canvas_ui/src/editor/CanvasWorkspace.tsx` and `canvas_ui/src/editor/connectionRules.ts`.
- Create `canvas_ui/src/nodes/AssetNode.tsx`, `PromptNode.tsx`, `VideoGenerationNode.tsx`, and `ResultNode.tsx`.
- Create `canvas_ui/src/components/ProjectBrowser.tsx`, `NodeInspector.tsx`, `TaskDrawer.tsx`, `ConfirmRunDialog.tsx`, and `ConflictDialog.tsx`.
- Create `canvas_ui/src/state/canvasReducer.ts`, `canvas_ui/src/state/autosave.ts`, and their Vitest files.
- Create `canvas_ui/src/test/setup.ts`, `canvas_ui/src/styles.css`, `canvas_ui/e2e/server.py`, and `canvas_ui/e2e/canvas.spec.ts`.

### Existing frontend and distribution

- Modify `webui/index.html`: add top-level Quick Generate and Canvas links.
- Modify `webui/style.css`: style the shared workspace tabs without changing the composer layout.
- Generate and commit `webui/canvas/index.html` and `webui/canvas/assets/*` with `npm run build`.
- Modify `README.md`: document the Canvas entry, Node development requirement, build command, storage layout, and no-automatic-paid-run rule.

---

### Task 1: Versioned Project and Canvas Store

**Files:**
- Create: `test_vidfast_canvas_store.py`
- Create: `vidfast_canvas_store.py`

**Interfaces:**
- Consumes: a root `pathlib.Path`, an injectable `clock: Callable[[], float]`, and `id_factory: Callable[[], str]`.
- Produces: `CanvasStore(root, clock=time.time, id_factory=...)`, `CanvasStoreError(code, message, status)`, and methods `list_projects()`, `create_project(name)`, `rename_project(project_id, name)`, `trash_project(project_id)`, `restore_project(project_id)`, `purge_project(project_id)`, `list_canvases(project_id=None, deleted=False)`, `create_canvas(project_id, title)`, `get_canvas(canvas_id, deleted=False)`, `save_canvas(canvas_id, base_revision, document)`, `duplicate_canvas(canvas_id, title=None)`, `trash_canvas(canvas_id)`, `restore_canvas(canvas_id)`, and `purge_canvas(canvas_id)`.

- [ ] **Step 1: Write failing store tests**

Create tests that lock the schema, default project, revisions, atomic writes, and trash rules:

```python
class CanvasStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 1000
        ids = iter(("p2", "c1", "c2", "copy1"))
        self.store = CanvasStore(
            Path(self.tmp.name), clock=lambda: self.now,
            id_factory=lambda: next(ids))

    def test_default_project_and_canvas_revision_round_trip(self):
        self.assertEqual(self.store.list_projects()[0]["name"], "默认项目")
        canvas = self.store.create_canvas("default", "镜头方案")
        saved = self.store.save_canvas(canvas["id"], 0, {
            "title": "镜头方案", "nodes": [], "edges": [],
            "viewport": {"x": 10, "y": 20, "zoom": 1.25},
        })
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(self.store.get_canvas(canvas["id"]), saved)

    def test_stale_revision_returns_latest_without_overwrite(self):
        canvas = self.store.create_canvas("default", "A")
        self.store.save_canvas(canvas["id"], 0, {
            "title": "remote", "nodes": [], "edges": [],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        })
        with self.assertRaises(CanvasStoreError) as caught:
            self.store.save_canvas(canvas["id"], 0, {
                "title": "stale", "nodes": [], "edges": [],
                "viewport": {"x": 0, "y": 0, "zoom": 1},
            })
        self.assertEqual(caught.exception.code, "canvas_conflict")
        self.assertEqual(caught.exception.latest["title"], "remote")
        self.assertEqual(self.store.get_canvas(canvas["id"])["title"], "remote")

    def test_nonempty_project_cannot_be_purged(self):
        project = self.store.create_project("P")
        self.store.create_canvas(project["id"], "C")
        with self.assertRaisesRegex(CanvasStoreError, "仍包含画布"):
            self.store.purge_project(project["id"])
```

- [ ] **Step 2: Run the focused tests and verify import failure**

Run: `python3 -m unittest -v test_vidfast_canvas_store.py`

Expected: `ERROR` with `ModuleNotFoundError: No module named 'vidfast_canvas_store'`.

- [ ] **Step 3: Implement the closed schemas and atomic persistence**

Implement these constants and error shape first:

```python
SCHEMA_VERSION = 1
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
NODE_TYPES = {"asset", "prompt", "video_generation", "result"}

class CanvasStoreError(ValueError):
    def __init__(self, code, message, status=400, latest=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.latest = copy.deepcopy(latest)
```

Use one `threading.RLock`. Write every JSON file through `_atomic_json(path, payload)`: create `path + ".tmp"` with mode `0o600`, `json.dump(..., allow_nan=False)`, flush, `os.fsync`, then `os.replace`; delete only that exact temporary file in `finally`. Validate every ID with `ID_RE`, cap project names at 60 characters and canvas titles at 80, require finite numeric positions/viewports, reject unknown node types, require unique node/edge IDs, and reject a stored `schema_version` other than `1` without rewriting the file.

Persist:

```text
<root>/projects.json
<root>/canvases/<canvas-id>.json
<root>/trash/canvases/<canvas-id>.json
```

`create_canvas()` returns revision `0`. `save_canvas()` increments by one. Trash uses `os.replace` between live and trash roots and adds/removes `deleted_at`. `duplicate_canvas()` generates new node and edge IDs only when necessary to avoid collisions inside the copy; it clears every result node and every run/task status from generation nodes so duplication cannot imply a paid task exists.

- [ ] **Step 4: Add corrupt-file and unknown-schema tests**

Add assertions that invalid JSON is moved to `*.corrupt-<timestamp>.json`, is never replaced with an empty document, and causes `CanvasStoreError("canvas_corrupt", ..., 500)`. Assert a schema version of `2` raises `unsupported_canvas_schema` and leaves bytes unchanged.

- [ ] **Step 5: Run tests and commit**

Run: `python3 -m unittest -v test_vidfast_canvas_store.py`

Expected: all `CanvasStoreTests` pass.

```bash
git add vidfast_canvas_store.py test_vidfast_canvas_store.py
git commit -m "feat: add versioned canvas store"
```

---

### Task 2: Managed Asset Store and Safe Asset Content

**Files:**
- Create: `test_vidfast_canvas_assets.py`
- Create: `vidfast_canvas_assets.py`

**Interfaces:**
- Consumes: `CanvasStore.list_canvases()` and `CanvasStore.get_canvas()` for reference checks; an injected `mime_probe(path) -> str` for tests.
- Produces: `CanvasAssetStore(root, canvas_store, clock=time.time, id_factory=..., mime_probe=...)`, methods `import_bytes(project_id, filename, content_type, data)`, `get(asset_id, deleted=False)`, `list(project_id=None, deleted=False)`, `resolve_content(asset_id) -> (Path, str)`, `trash(asset_id)`, `restore(asset_id)`, and `purge(asset_id)`.

- [ ] **Step 1: Write failing asset security tests**

```python
def test_import_uses_managed_id_and_never_persists_original_path(self):
    item = self.assets.import_bytes(
        "default", "/Users/alice/secret/face.png", "image/png", PNG_BYTES)
    self.assertEqual(item["display_name"], "face.png")
    self.assertNotIn("/Users/alice", json.dumps(item))
    path, mime = self.assets.resolve_content(item["id"])
    self.assertTrue(path.is_file())
    self.assertEqual(mime, "image/png")
    self.assertEqual(path.stat().st_mode & 0o777, 0o600)

def test_mismatched_real_mime_is_rejected(self):
    with self.assertRaisesRegex(CanvasAssetError, "真实类型"):
        self.assets.import_bytes(
            "default", "fake.png", "image/png", b"not-an-image")

def test_referenced_asset_cannot_be_purged(self):
    item = self.assets.import_bytes(
        "default", "face.png", "image/png", PNG_BYTES)
    self._save_canvas_with_asset(item["id"])
    self.assets.trash(item["id"])
    with self.assertRaisesRegex(CanvasAssetError, "仍被画布引用"):
        self.assets.purge(item["id"])
```

- [ ] **Step 2: Run the test and verify it fails because the module is absent**

Run: `python3 -m unittest -v test_vidfast_canvas_assets.py`

Expected: `ModuleNotFoundError` for `vidfast_canvas_assets`.

- [ ] **Step 3: Implement import validation and storage**

Use these exact allowlists:

```python
EXTENSIONS = {
    "image": {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"},
    "video": {".mp4", ".mov", ".mkv", ".webm", ".avi"},
    "audio": {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"},
}
MIME_PREFIX = {"image": "image/", "video": "video/", "audio": "audio/"}
MAX_IMPORT_BYTES = 200 * 1024 * 1024
```

The default MIME probe runs `/usr/bin/file --brief --mime-type <path>` with `subprocess.run(..., check=False, timeout=10)`. Import into a mode-`0o700` staging directory, fsync the file, verify that extension kind, declared MIME prefix, and probed MIME prefix agree, compute SHA-256, then atomically move to:

```text
<root>/assets/<project-id>/<asset-id><extension>
<root>/assets.json
<root>/trash/assets/<project-id>/<asset-id><extension>
```

Store only `id`, `project_id`, `kind`, `display_name`, `stored_name`, `sha256`, `size`, `mime_type`, `created_at`, and `deleted_at`. `resolve_content()` resolves the registered path, rejects symlinks, and verifies `Path.relative_to(<root>/assets)` before returning it.

- [ ] **Step 4: Add traversal, symlink, hashing, trash, and restore tests**

Test filenames `../../secret.png`, an unknown asset ID, a metadata `stored_name` containing `../`, a symlink replacing a registered file, duplicate bytes in the same project, trash/restore round trips, and purge after the final canvas reference is removed. Assert metadata files use mode `0o600` and asset directories use `0o700`.

- [ ] **Step 5: Run tests and commit**

Run: `python3 -m unittest -v test_vidfast_canvas_assets.py test_vidfast_canvas_store.py`

Expected: all asset and store tests pass.

```bash
git add vidfast_canvas_assets.py test_vidfast_canvas_assets.py
git commit -m "feat: add managed canvas assets"
```

---

### Task 3: Typed Graph Validation and Run Snapshots

**Files:**
- Create: `test_vidfast_canvas_service.py`
- Create: `vidfast_canvas_service.py`

**Interfaces:**
- Consumes: `CanvasStore`, `CanvasAssetStore`, `ModelRegistry`, and existing `validate_job_request(payload, registry)`.
- Produces: `CanvasRunService.prepare_run(canvas_id, node_id, session_id)`, `CanvasRunService.consume_run(token, snapshot, session_id) -> {request, asset_ids, provenance}`, `CanvasRunService.pending_results(canvas_id, jobs)`, and `CanvasRunService.mark_result_added(canvas_id, base_revision, run_id, jobs, position=None)`.

- [ ] **Step 1: Write failing graph and snapshot tests**

Use a saved graph containing one prompt, image, video generation node, and typed edges. Assert:

```python
prepared = service.prepare_run("c1", "gen1", "session-a")
self.assertEqual(prepared["snapshot"]["canvas_id"], "c1")
self.assertEqual(prepared["snapshot"]["node_id"], "gen1")
self.assertEqual(prepared["request"]["model"], "seedance-2.0")
self.assertEqual(prepared["request"]["assets"][0]["role"], "reference")
self.assertNotIn("path", json.dumps(prepared))
self.assertNotIn("api_key", json.dumps(prepared).lower())
```

Add separate failures for prompt-to-image handle, audio on a model combination that requires a visual, duplicate `first_frame` inputs, missing assets, result nodes used as paid inputs, and a second incoming prompt edge.

- [ ] **Step 2: Run and verify the missing module failure**

Run: `python3 -m unittest -v test_vidfast_canvas_service.py`

Expected: `ModuleNotFoundError` for `vidfast_canvas_service`.

- [ ] **Step 3: Implement graph normalization**

Define handle rules as a closed mapping:

```python
TARGET_HANDLES = {
    "prompt": ("prompt", "prompt"),
    "reference_image": ("asset", "image"),
    "first_frame": ("asset", "image"),
    "last_frame": ("asset", "image"),
    "reference_video": ("asset", "video"),
    "reference_audio": ("asset", "audio"),
}
ROLE_BY_HANDLE = {
    "reference_image": "reference", "first_frame": "first_frame",
    "last_frame": "last_frame", "reference_video": "reference",
    "reference_audio": "reference",
}
```

Only edges targeting the selected `video_generation` node contribute to a run. Sort contributing edges by `(target_handle, edge_id)` so snapshot hashes are stable. Convert connected assets into `validate_job_request` metadata with field IDs `canvas_asset_1`, `canvas_asset_2`, and stable Chinese labels by kind. Set `confirm_extra_image_cost=True` only inside the server-produced normalized request because no remote call occurs before the later token consumption. Generate `run_id` once during prepare and include `canvas_revision`, `model`, normalized parameters, asset IDs/roles/hashes, and prompt text in the snapshot.

Canonicalize with:

```python
def canonical_snapshot(snapshot):
    return json.dumps(
        snapshot, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")
```

- [ ] **Step 4: Implement a single-use confirmation store**

`ConfirmationStore(session_secret, clock=time.time, ttl=300)` keeps only an in-memory dictionary of token to `{digest, session_digest, expires_at}`. `prepare_run()` returns a 32-byte URL-safe random token and summary, but never writes the token to disk. `consume_run()` atomically removes the token under a lock before comparing `hmac.compare_digest` on both snapshot and session digests, then rebuilds the normalized request and `{field_id: asset_id}` mapping from the validated snapshot. Expired, repeated, wrong-session, or changed-snapshot attempts raise `CanvasServiceError("confirmation_invalid", ..., 409)`.

Add tests for expiry at 301 seconds, replay, session mismatch, changed prompt, changed asset hash, and concurrent double consumption where exactly one thread succeeds.

- [ ] **Step 5: Implement result reconciliation**

`pending_results()` returns succeeded canvas jobs whose `run_id` does not exist in any result node. `mark_result_added()` finds the matching safe job in its `jobs` argument, then appends exactly one `result` node and one `video_result` edge, using deterministic IDs `result-<run_id>` and `edge-<run_id>` after validating them through a safe normalization helper. A repeated call returns the existing result without incrementing revision. It stores only `run_id`, `task_id`, `/media/<job-id>`, and completion time.

- [ ] **Step 6: Run tests and commit**

Run: `python3 -m unittest -v test_vidfast_canvas_service.py test_vidfast_canvas_assets.py test_vidfast_canvas_store.py`

Expected: all canvas domain tests pass.

```bash
git add vidfast_canvas_service.py test_vidfast_canvas_service.py
git commit -m "feat: validate canvas runs and confirmations"
```

---

### Task 4: Task Provenance and Managed-Path Job Submission

**Files:**
- Modify: `vidfast_task_store.py`
- Modify: `vidfast_webui.py`
- Modify: `test_vidfast_task_store.py`
- Modify: `test_vidfast_webui.py`

**Interfaces:**
- Consumes: normalized request metadata and managed asset paths produced by Tasks 2–3.
- Produces: `WebUIApp.start_canvas_job(request_data, asset_paths, provenance) -> job_id`; public jobs optionally expose `source`, `canvas_id`, `node_id`, and `run_id`.

- [ ] **Step 1: Add failing closed-serializer tests**

Add to `test_vidfast_task_store.py`:

```python
def test_canvas_provenance_is_closed_and_sanitized(self):
    record = self.store.put("j1", {
        "status": "running", "source": "canvas", "canvas_id": "c1",
        "node_id": "n1", "run_id": "r1", "confirmation_token": "secret",
    })
    self.assertEqual({key: record[key] for key in (
        "source", "canvas_id", "node_id", "run_id")}, {
        "source": "canvas", "canvas_id": "c1", "node_id": "n1", "run_id": "r1"})
    self.assertNotIn("confirmation_token", self.path.read_text(encoding="utf-8"))
```

Reject invalid provenance values by serializing them to `None`; `source` only accepts `quick` or `canvas`, and IDs must match `^[A-Za-z0-9_-]{1,128}$`.

- [ ] **Step 2: Run focused task-store tests and confirm failure**

Run: `python3 -m unittest -v test_vidfast_task_store.PersistentTaskStoreTests.test_canvas_provenance_is_closed_and_sanitized`

Expected: FAIL because provenance fields are absent.

- [ ] **Step 3: Add the four fields to the defensive serializer**

Extend `PUBLIC_FIELDS` and add a field-specific branch before the generic text branch. Do not add confirmation data, input hashes, or filesystem paths. Run the focused test and the whole task-store file.

- [ ] **Step 4: Refactor media preparation around existing paths**

Write a failing `WebUIApp` test that injects managed files and asserts the existing `prepare_media_assets` function receives task-owned copies, while the project asset remains unchanged after cleanup.

Extract:

```python
def _prepare_media_paths(self, normalized, source_paths, upload_dir, task_base_url):
    # Validate exact field IDs, copy each registered source into upload_dir,
    # build descriptors, then call prepare_media_assets with existing rules.
```

Make `_prepare_uploaded_media()` write upload bytes then delegate to this method. Implement:

```python
def start_canvas_job(self, request_data, asset_paths, provenance):
    normalized = validate_job_request(request_data, registry=self.registry)
    upload_dir = Path(tempfile.mkdtemp(prefix="vidfast-canvas-job-"))
    prepared, reports = self._prepare_media_paths(
        normalized, asset_paths, upload_dir, self.current_base_url())
    return self.start_job(
        normalized, prepared, upload_dir, media_reports=reports,
        base_url=self.current_base_url(), provenance=provenance)
```

Extend `start_job(..., provenance=None)` so quick jobs write `source="quick"`; canvas jobs copy only the four allowed provenance keys. Preserve early task ID persistence and all cleanup behavior.

- [ ] **Step 5: Add restart-recovery regression tests**

Persist a running canvas job with a platform task ID, rebuild `WebUIApp`, call `resume_jobs()`, and assert the fake client only receives `query_task`; its `generate` method must raise if called. Assert provenance survives recovery and no confirmation token reaches `tasks.json`.

- [ ] **Step 6: Run tests and commit**

Run: `python3 -m unittest -v test_vidfast_task_store.py test_vidfast_webui.py`

Expected: both files pass with no network access.

```bash
git add vidfast_task_store.py vidfast_webui.py test_vidfast_task_store.py test_vidfast_webui.py
git commit -m "feat: link canvas runs to task history"
```

---

### Task 5: Canvas HTTP API and Safe Static Serving

**Files:**
- Modify: `vidfast_webui.py`
- Modify: `test_vidfast_webui.py`

**Interfaces:**
- Consumes: `CanvasStore`, `CanvasAssetStore`, `CanvasRunService`, and `WebUIApp.start_canvas_job()`.
- Produces: session-protected Canvas routes, `/canvas/` static assets, and `/api/canvas/assets/<id>/content` safe media responses.

- [ ] **Step 1: Add failing HTTP contract tests**

Using the existing real local test server helper, test these routes:

```text
GET    /api/canvas/bootstrap
POST   /api/canvas/projects
PUT    /api/canvas/projects/<id>
POST   /api/canvas/projects/<id>/trash
POST   /api/canvas/projects/<id>/restore
DELETE /api/canvas/projects/<id>
POST   /api/canvas/canvases
GET    /api/canvas/canvases/<id>
PUT    /api/canvas/canvases/<id>
POST   /api/canvas/canvases/<id>/duplicate
POST   /api/canvas/assets                 multipart single file + project_id
GET    /api/canvas/assets
GET    /api/canvas/assets/<id>/content
POST   /api/canvas/assets/<id>/trash
POST   /api/canvas/assets/<id>/restore
DELETE /api/canvas/assets/<id>
POST   /api/canvas/runs/prepare
POST   /api/canvas/runs/submit
GET    /api/canvas/canvases/<id>/pending-results
POST   /api/canvas/canvases/<id>/results
POST   /api/canvas/canvases/<id>/trash
POST   /api/canvas/canvases/<id>/restore
DELETE /api/canvas/canvases/<id>
```

Assert every write without `X-VidFast-Session` returns 403, invalid Host returns 403, an upload larger than 200 MiB returns 413 before persistence, a stale save returns 409 with `error.code="canvas_conflict"` and a safe `latest` document, and arbitrary paths under `/canvas/../../` return 404.

- [ ] **Step 2: Run focused HTTP tests and verify 404 failures**

Run: `python3 -m unittest -v test_vidfast_webui.CanvasHTTPTests`

Expected: route assertions fail with HTTP 404.

- [ ] **Step 3: Wire stores into `WebUIApp`**

Add optional constructor parameters `canvas_store=None`, `canvas_asset_store=None`, and `canvas_service=None`. Defaults live under `self.output_root / "canvas"`. Initialize them after acquiring the instance lock. Add safe methods that translate `CanvasStoreError`, `CanvasAssetError`, and `CanvasServiceError` into `WebUIError` while preserving code/status and only safe structured fields.

- [ ] **Step 4: Add `do_PUT` and Canvas route dispatchers**

Keep the handler readable by extracting `_handle_canvas_get(path, parsed)`, `_handle_canvas_post(path)`, `_handle_canvas_put(path)`, and `_handle_canvas_delete(path)`. Each returns `True` when it handled a route. `do_POST`, `do_PUT`, and `do_DELETE` require host plus session before calling them. `GET /api/canvas/bootstrap` may omit the session only if it returns the same session token already exposed by `/api/bootstrap`; all asset metadata and canvas documents require session to minimize browser-readable state.

`runs/submit` consumes the confirmation token first, resolves asset paths from `CanvasAssetStore`, calls `start_canvas_job`, and returns 202 with `job_id`, `run_id`, and `status="queued"`.

- [ ] **Step 5: Implement safe built-asset and managed-media serving**

Serve `/canvas/` from `webui/canvas/index.html` and descendants from `webui/canvas/` only after `resolve()` plus `relative_to()` validation. Add `.js`, `.css`, `.svg`, `.png`, `.woff2`, and `.map` MIME mappings; production source maps remain disabled.

For asset content, use only `CanvasAssetStore.resolve_content(asset_id)`. Reuse the existing single-range response rules for videos/audio and add `Cache-Control: private, max-age=60`. The content route is Host-checked but does not require a custom header so native `<img>`, `<video>`, and `<audio>` elements can load it; the unguessable registered asset ID is the only accepted locator. Never accept a filesystem path in a URL or query string.

React Flow uses inline style attributes for node transforms and viewport positioning. Keep the existing strict CSP unchanged for `/` and APIs, but allow `style-src 'self' 'unsafe-inline'` only on `/canvas/` static responses; continue `script-src 'self'` with no inline scripts or CDN. Add an HTTP test proving `/` omits `unsafe-inline` while `/canvas/` includes it only in `style-src`.

- [ ] **Step 6: Run HTTP and full Python tests, then commit**

Run:

```bash
python3 -m unittest -v test_vidfast_webui.CanvasHTTPTests
python3 -m unittest discover -v
```

Expected: Canvas HTTP tests pass and the full offline suite reports `OK`.

```bash
git add vidfast_webui.py test_vidfast_webui.py
git commit -m "feat: expose secure canvas api"
```

---

### Task 6: React/Vite Canvas Shell and Typed API Client

**Files:**
- Create: `canvas_ui/package.json`, `canvas_ui/package-lock.json`, `canvas_ui/tsconfig.json`, `canvas_ui/vite.config.ts`, `canvas_ui/index.html`
- Create: `canvas_ui/src/main.tsx`, `canvas_ui/src/types.ts`, `canvas_ui/src/api.ts`, `canvas_ui/src/App.tsx`, `canvas_ui/src/test/setup.ts`, `canvas_ui/src/styles.css`
- Create: `canvas_ui/src/api.test.ts`
- Modify: `webui/index.html`, `webui/style.css`

**Interfaces:**
- Consumes: `/api/bootstrap`, Canvas routes from Task 5, and existing `/api/jobs`.
- Produces: `CanvasApi` methods with typed return values, top-level Quick Generate/Canvas tabs, and a production Vite build at `webui/canvas/`.

- [ ] **Step 1: Create the pinned package manifest and install lockfile**

Use exact versions, with no caret or tilde:

```json
{
  "private": true,
  "type": "module",
  "scripts": {
    "dev": "vite",
    "typecheck": "tsc --noEmit",
    "test": "vitest run",
    "build": "npm run typecheck && vite build",
    "e2e": "playwright test"
  },
  "dependencies": {
    "@xyflow/react": "12.11.5",
    "react": "19.2.8",
    "react-dom": "19.2.8"
  },
  "devDependencies": {
    "@playwright/test": "1.62.1",
    "@testing-library/dom": "10.4.1",
    "@testing-library/jest-dom": "7.0.1",
    "@testing-library/react": "16.3.3",
    "@types/react": "19.2.18",
    "@types/react-dom": "19.2.5",
    "@vitejs/plugin-react": "6.1.1",
    "jsdom": "30.0.1",
    "typescript": "7.0.2",
    "vite": "8.2.2",
    "vitest": "4.1.11"
  }
}
```

Run: `cd canvas_ui && npm install --ignore-scripts`

Expected: `package-lock.json` is created and `npm audit --omit=dev` reports no production dependency vulnerability. Record any dev-only advisory in the implementation handoff; do not silently change package versions outside the pinned list.

- [ ] **Step 2: Configure Vite and Vitest**

`vite.config.ts` must use `react()`, `base: "/canvas/"`, `build.outDir: "../webui/canvas"`, `emptyOutDir: true`, `sourcemap: false`, and Vitest `environment: "jsdom"`, `setupFiles: ["./src/test/setup.ts"]`. Import `@testing-library/jest-dom/vitest` in setup. Configure strict TypeScript with `noUncheckedIndexedAccess`, `exactOptionalPropertyTypes`, and DOM libraries.

- [ ] **Step 3: Write a failing API-client test**

Mock `fetch`, construct `new CanvasApi("session-1")`, call `createProject("P")`, and assert the request is `POST /api/canvas/projects` with `Content-Type: application/json`, `X-VidFast-Session: session-1`, and body `{"name":"P"}`. Add a 409 test asserting `CanvasApiError.code === "canvas_conflict"` and `latest` is preserved.

- [ ] **Step 4: Implement `types.ts` and `api.ts`**

Define discriminated node unions for the four node types, `CanvasDocument`, `CanvasEdge`, `Project`, `AssetRecord`, `PublicJob`, `PreparedRun`, and `PendingResult`. `CanvasApi` centralizes JSON parsing and state-changing headers; no component may call `fetch` directly. Multipart asset upload sends the session header and `FormData` with fields `project_id` and `file`.

- [ ] **Step 5: Add the shell and workspace links**

`App.tsx` initially renders a header with links `快速生成` → `/` and active `画布` → `/canvas/`, a loading state, project sidebar placeholder, canvas region, inspector region, and task drawer button. Modify existing `webui/index.html` header to show the same two links while leaving current IDs and JavaScript behavior intact.

- [ ] **Step 6: Run unit, type, and build checks; commit**

Run:

```bash
cd canvas_ui
npm test
npm run build
cd ..
node --check webui/app.js
```

Expected: Vitest passes, TypeScript and Vite build pass, `webui/canvas/index.html` exists, and the existing JavaScript syntax check passes.

```bash
git add canvas_ui webui/index.html webui/style.css webui/canvas
git commit -m "feat: add canvas frontend shell"
```

---

### Task 7: React Flow Editor, Four Nodes, and Autosave Conflicts

**Files:**
- Create: `canvas_ui/src/editor/CanvasWorkspace.tsx`, `canvas_ui/src/editor/connectionRules.ts`
- Create: `canvas_ui/src/nodes/AssetNode.tsx`, `PromptNode.tsx`, `VideoGenerationNode.tsx`, `ResultNode.tsx`
- Create: `canvas_ui/src/state/canvasReducer.ts`, `canvas_ui/src/state/autosave.ts`
- Create: `canvas_ui/src/editor/connectionRules.test.ts`, `canvas_ui/src/state/canvasReducer.test.ts`, `canvas_ui/src/state/autosave.test.ts`
- Create: `canvas_ui/src/components/ProjectBrowser.tsx`, `canvas_ui/src/components/ConflictDialog.tsx`
- Modify: `canvas_ui/src/App.tsx`, `canvas_ui/src/styles.css`

**Interfaces:**
- Consumes: typed API client and project/canvas documents from Task 6.
- Produces: controlled React Flow state, strong connection validation, project/canvas CRUD UI, 500ms autosave, and 409 conflict actions.

- [ ] **Step 1: Write failing connection-rule tests**

Test `validateConnection(connection, nodes, edges)` with these exact outcomes:

```typescript
expect(validateConnection(promptToPromptHandle, nodes, [])).toEqual({ ok: true });
expect(validateConnection(imageToReferenceImage, nodes, [])).toEqual({ ok: true });
expect(validateConnection(imageToReferenceAudio, nodes, [])).toEqual({
  ok: false, message: "图片素材不能连接到参考音频端口",
});
expect(validateConnection(secondPrompt, nodes, [firstPromptEdge]).ok).toBe(false);
expect(validateConnection(resultToGeneration, nodes, []).ok).toBe(false);
```

The backend remains authoritative; these rules provide immediate UI feedback only.

- [ ] **Step 2: Implement custom nodes and controlled React Flow**

Use `ReactFlowProvider`, `useNodesState`, `useEdgesState`, `addEdge`, `Background`, and `Controls` from `@xyflow/react`. Define `nodeTypes` outside render. Each custom node uses typed `NodeProps` and `Handle` IDs matching the backend handles. `VideoGenerationNode` exposes target handles for prompt, reference image, first frame, last frame, reference video, and reference audio, plus a `video_result` source handle. `ResultNode` has only a `video_result` target and a safe `/media/<job-id>` video source.

- [ ] **Step 3: Implement reducer and current-session undo/redo**

`canvasReducer` stores `{present, past, future, dirty}`. Coalesce continuous position changes into one history item on drag end. Do not persist history. Copy creates new IDs and strips task/run state from copied generation nodes; copied result nodes are rejected. Delete a node and its incident edges in one reducer action.

- [ ] **Step 4: Implement projects, canvas loading, and autosave**

`createAutosaver(save, delay=500)` returns `schedule(document)`, `flush()`, and `cancel()`. A successful save replaces revision and shows `已保存`; a failure preserves dirty state. On `canvas_conflict`, store the local draft in memory and open `ConflictDialog` with two explicit actions:

- `刷新远端版本`: discard the local draft after confirmation and load `latest`.
- `另存为新画布`: call the duplicate/create endpoint, then save the local draft at revision 0.

Add `beforeunload` only while dirty; its text is browser-controlled. Flush autosave before switching canvas when possible, but never block task polling.

- [ ] **Step 5: Run tests, rebuild, and commit**

Run: `cd canvas_ui && npm test && npm run build`

Expected: connection, reducer, API, and autosave tests pass; production build succeeds.

```bash
git add canvas_ui webui/canvas
git commit -m "feat: edit and persist canvas graphs"
```

---

### Task 8: Asset Import and Registry-Driven Inspector

**Files:**
- Create: `canvas_ui/src/components/NodeInspector.tsx`
- Create: `canvas_ui/src/components/NodeInspector.test.tsx`
- Create: `canvas_ui/src/components/AssetImporter.tsx`
- Create: `canvas_ui/src/components/AssetImporter.test.tsx`
- Modify: `canvas_ui/src/App.tsx`, `canvas_ui/src/editor/CanvasWorkspace.tsx`, `canvas_ui/src/styles.css`

**Interfaces:**
- Consumes: bootstrap models, Canvas asset API, selected node, and reducer actions.
- Produces: drag/drop managed asset nodes and registry-rendered generation parameters.

- [ ] **Step 1: Write failing inspector tests**

Render a generation node with the real public Seedance model definition. Assert integer, select, boolean, text, and textarea registry parameter types render the corresponding controls; changing a value dispatches `updateNodeData` with the stable parameter name. Assert switching to H3 replaces unsupported parameters rather than carrying them forward.

- [ ] **Step 2: Implement registry-driven controls**

Render only fields present in `bootstrap.models[].parameters`. Apply defaults when a generation node is created. Do not encode literal duration, resolution, aspect ratio, watermark, audio, or enhancement options in React components. Display asset input limits from the selected model, but rely on the prepare endpoint for final enforcement.

- [ ] **Step 3: Write failing importer tests**

Drop one image and one video. Mock two successful uploads and assert two asset nodes are created with server asset IDs and safe content URLs, while `File.path`, local absolute paths, and file bytes are absent from reducer state. Mock MIME mismatch/413 and assert no node is created and the server message appears.

- [ ] **Step 4: Implement import and previews**

Support file input plus drag/drop. Upload sequentially to keep error attribution clear. Position new nodes around the drop point using React Flow's `screenToFlowPosition`. Use only `/api/canvas/assets/<id>/content` for image/video/audio previews. Revoke all local object URLs immediately after upload; no object URL enters persistence.

- [ ] **Step 5: Run tests, rebuild, and commit**

Run: `cd canvas_ui && npm test && npm run build`

Expected: all Vitest tests and the Vite build pass.

```bash
git add canvas_ui webui/canvas
git commit -m "feat: import canvas assets and edit model parameters"
```

---

### Task 9: Paid Run Confirmation, Task Bridge, and Result Nodes

**Files:**
- Create: `canvas_ui/src/components/ConfirmRunDialog.tsx`, `canvas_ui/src/components/TaskDrawer.tsx`
- Create: `canvas_ui/src/state/runController.ts`
- Create: `canvas_ui/src/state/runController.test.ts`
- Modify: `canvas_ui/src/App.tsx`, `canvas_ui/src/editor/CanvasWorkspace.tsx`, `canvas_ui/src/nodes/VideoGenerationNode.tsx`, `canvas_ui/src/styles.css`

**Interfaces:**
- Consumes: prepare/submit/pending-result endpoints, `/api/jobs`, and canvas autosave.
- Produces: explicit two-stage paid submission, node/global task status synchronization, and idempotent result-node creation.

- [ ] **Step 1: Write failing run-controller tests**

Test this sequence with mocked `CanvasApi`:

```typescript
const prepared = await controller.prepare("c1", "gen1");
expect(api.submitRun).not.toHaveBeenCalled();
await controller.confirm(prepared);
expect(api.submitRun).toHaveBeenCalledWith({
  confirmation_token: prepared.confirmation_token,
  snapshot: prepared.snapshot,
});
```

Add tests that editing the node after prepare invalidates the dialog, double-clicking confirm sends one submit, cancel sends none, 409 confirmation expiry returns to prepare state, and a succeeded job produces one result reconciliation call across repeated polls.

- [ ] **Step 2: Implement the confirmation dialog**

Display server-provided model label, prompt, asset labels/roles, normalized parameters, media reports, warnings, and estimated extra-image cost. The primary button text is `确认并生成`; cancel is `返回修改`. Disable confirm while submitting. Never reconstruct prices from client literals.

- [ ] **Step 3: Implement the task bridge**

Poll `/api/jobs` every 2.5 seconds while any job is active and every 15 seconds otherwise, matching the quick workspace. Match canvas jobs by `canvas_id`, `node_id`, and `run_id`. Keep the latest run status in ephemeral UI state; do not write transient provider status into the canvas document.

`TaskDrawer` shows quick and canvas tasks from the same list. Canvas task rows include a `回到画布` action that selects the project/canvas and centers the generation node. Existing refresh/delete semantics remain unchanged.

- [ ] **Step 4: Implement result reconciliation**

On canvas load and after a task becomes succeeded, call pending-results. For each item, call the result endpoint with the current revision; update local document from the returned authoritative canvas. A 409 triggers the existing conflict flow. Use deterministic backend result IDs, so retry after network loss cannot duplicate a result node.

- [ ] **Step 5: Run tests, rebuild, and commit**

Run: `cd canvas_ui && npm test && npm run build`

Expected: all run-controller and prior tests pass; build succeeds.

```bash
git add canvas_ui webui/canvas
git commit -m "feat: run paid canvas jobs safely"
```

---

### Task 10: Browser E2E, Documentation, and Full Verification

**Files:**
- Create: `canvas_ui/playwright.config.ts`, `canvas_ui/e2e/server.py`, `canvas_ui/e2e/canvas.spec.ts`
- Modify: `README.md`
- Modify: tests only if an uncovered acceptance defect requires a regression assertion

**Interfaces:**
- Consumes: the complete local app and production `webui/canvas/` build.
- Produces: a reproducible offline browser acceptance test and user/developer documentation.

- [ ] **Step 1: Create an isolated fake-provider test server**

`canvas_ui/e2e/server.py` adds the repository root to `sys.path` using `Path(__file__).resolve().parents[2]`, creates a temporary output directory, injects a fake client whose `generate()` calls `on_task("platform-e2e-1")` then returns a deterministic successful result, and whose `download_video()` writes fixed local bytes. Start `create_server("127.0.0.1", 18765, app)` and handle SIGTERM by closing the server and temporary directory. Any unexpected network method raises `AssertionError`.

- [ ] **Step 2: Configure Playwright**

Use:

```typescript
export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  use: { baseURL: "http://127.0.0.1:18765", browserName: "chromium" },
  webServer: {
    command: "python3 e2e/server.py",
    url: "http://127.0.0.1:18765/api/bootstrap",
    timeout: 120_000,
    reuseExistingServer: false,
  },
});
```

Do not use fixed sleeps; use Playwright locators and web-first assertions.

- [ ] **Step 3: Write the end-to-end acceptance flow**

The test must:

1. Open `/canvas/` and assert the Quick Generate link targets `/`.
2. Create a canvas in the default project.
3. Import a small PNG fixture.
4. Create prompt and Seedance generation nodes.
5. Connect prompt and image with typed handles.
6. Click Generate and assert no job exists before confirmation.
7. Confirm and observe queued/running/succeeded task states.
8. Observe one result node and a local `/media/<job-id>` URL.
9. Reload `/canvas/` and assert the same canvas and one result node restore.
10. Trigger a second run and assert there are two distinct result nodes.
11. Verify the global task drawer contains both canvas jobs.

- [ ] **Step 4: Document runtime and development workflows**

Update README with:

- Quick Generate remains the default; Canvas is a sibling workspace.
- Canvas assets live under `output/vidfast_webui/canvas/` and are managed copies.
- Connections never auto-run; each generation requires confirmation.
- End users run only `python3 vidfast_webui.py`.
- Developers use Node 22.12+, `cd canvas_ui && npm ci`, `npm test`, `npm run build`, and `npx playwright install chromium` before `npm run e2e`.
- `画布/` is not a runtime dependency or migration source.

- [ ] **Step 5: Run the full verification matrix**

Run:

```bash
python3 -m unittest discover -v
python3 -m py_compile vidfast_registry.py vidfast_adapters.py vidfast_media.py vidfast_capabilities.py vidfast_probe.py vidfast_video.py vidfast_webui.py vidfast_settings.py vidfast_task_store.py vidfast_safety.py vidfast_canvas_store.py vidfast_canvas_assets.py vidfast_canvas_service.py
node --check webui/app.js
cd canvas_ui
npm ci
npm test
npm run build
npx playwright install chromium
npm run e2e
cd ..
git diff --check
git status --short
```

Expected:

- The complete Python suite reports `OK` with no external request.
- Python compilation and existing JavaScript syntax checks exit 0.
- Vitest, TypeScript, Vite, and Playwright exit 0.
- `webui/canvas/` contains the fresh production build with no source maps or CDN URLs.
- `git diff --check` prints nothing.
- `git status --short` shows only intended canvas changes plus the pre-existing untracked `画布/` directory.

- [ ] **Step 6: Commit the verified feature**

```bash
git add README.md canvas_ui webui/canvas
git commit -m "test: verify native canvas workflow"
```

Do not stage `画布/`. The final handoff must list the exact test counts, note that Playwright used a fake provider, and state that no real paid task was created.
