# VidFast Codex 双画布 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 VidFast 建成以项目为入口、同时支持普通画布和智能画布，并通过本地任务邮箱与 MCP 安全协作 Codex、通过本地协议运行 ComfyUI 的完整创作工作台。

**Architecture:** Python 标准库 HTTP 服务继续作为数据与任务事实源；schema 2 画布仓库、结构化图补丁、Codex 邮箱和 ComfyUI 服务分别封装。React 前端拆成项目主页、普通画布、智能画布和共享素材/任务组件；Codex 只主动调用 VidFast MCP 或写入受管交付目录，VidFast 不调用或代理 Codex。

**Tech Stack:** Python 3 标准库、React 19、TypeScript 7、XYFlow 12、Vitest、Playwright、MCP JSON-RPC over stdio、ComfyUI HTTP/WebSocket-compatible polling API。

## Global Constraints

- 不反向代理、嵌入或启动 Codex；不读取 Codex 登录状态、内部任务 ID 或对话数据库。
- `画布/` 只作为功能参考，绝不导入其后端、配置、用户数据或 RunningHub 代码。
- 一个项目可包含 `classic` 与 `smart` 两种画布；创建项目后进入空项目主页，不自动创建画布。
- 每次 LLM、生图、视频或 ComfyUI 运行必须创建新的 `run_id` 和结果节点，禁止覆盖历史结果。
- 只有付费或外部生成提交需要明确确认；画布结构修改不需要确认。
- 大文件只通过受管目录传输，MCP 只传结构化命令、ID 和相对元数据。
- 本轮不实现重型图片编辑器，不接入 RunningHub。
- 每个任务按 TDD 完成并单独提交；只暂存计划列出的文件，始终保留未跟踪的 `画布/`。

---

## Phase A：项目与双画布基础

### Task 1: Schema 2 与画布类型迁移

**Files:**
- Modify: `vidfast_canvas_store.py`
- Modify: `test_vidfast_canvas_store.py`

**Interfaces:**
- Produces: `CanvasStore.create_canvas(project_id: str, title: str, kind: str = "classic") -> dict`
- Produces: schema 2 canvas fields `kind`, `codex_binding`, `composer`, `nodes`, `edges`, `viewport`
- Produces: schema 1 projects/canvases are atomically migrated to schema 2 on load

- [x] **Step 1: Write migration and kind tests**

```python
def test_schema_one_canvas_migrates_to_classic_without_losing_graph(self):
    # Seed schema_version=1 projects.json and canvas JSON, reopen the store.
    canvas = reopened.get_canvas("legacy")
    assert canvas["schema_version"] == 2
    assert canvas["kind"] == "classic"
    assert canvas["codex_binding"]["status"] == "unbound"
    assert canvas["nodes"] == legacy_nodes

def test_create_canvas_requires_classic_or_smart_kind(self):
    assert store.create_canvas("default", "普通", "classic")["kind"] == "classic"
    assert store.create_canvas("default", "智能", "smart")["kind"] == "smart"
    with pytest.raises(CanvasStoreError) as error:
        store.create_canvas("default", "错误", "other")
    assert error.value.code == "invalid_canvas_kind"
```

- [x] **Step 2: Run the focused test and verify failure**

Run: `python3 -m unittest test_vidfast_canvas_store.CanvasStoreTests.test_schema_one_canvas_migrates_to_classic_without_losing_graph test_vidfast_canvas_store.CanvasStoreTests.test_create_canvas_requires_classic_or_smart_kind -v`

Expected: FAIL because schema 1 is rejected and `create_canvas` has no `kind` parameter.

- [x] **Step 3: Implement atomic schema migration and closed kind validation**

```python
SCHEMA_VERSION = 2
CANVAS_KINDS = {"classic", "smart"}

def _migrate_canvas_v1(self, data):
    migrated = copy.deepcopy(data)
    migrated["schema_version"] = 2
    migrated["kind"] = "classic"
    migrated["codex_binding"] = {
        "status": "unbound", "prompt_version": 1, "last_handoff_at": None,
    }
    migrated["composer"] = None
    return migrated

def create_canvas(self, project_id, title, kind="classic"):
    if kind not in CANVAS_KINDS:
        raise CanvasStoreError("invalid_canvas_kind", "画布类型无效")
    # Preserve the existing atomic create path and initialize schema 2 fields.
```

- [x] **Step 4: Run store regression tests**

Run: `python3 -m unittest test_vidfast_canvas_store -v`

Expected: all store tests PASS and legacy fixtures are rewritten only after successful validation.

- [x] **Step 5: Commit**

```bash
git add vidfast_canvas_store.py test_vidfast_canvas_store.py
git commit -m "feat: migrate canvases to typed schema two"
```

### Task 2: Project home navigation and the original create-project defect

**Files:**
- Modify: `canvas_ui/src/types.ts`
- Modify: `canvas_ui/src/api.ts`
- Modify: `canvas_ui/src/App.tsx`
- Replace: `canvas_ui/src/components/ProjectBrowser.tsx`
- Create: `canvas_ui/src/components/ProjectHome.tsx`
- Create: `canvas_ui/src/components/CanvasLauncher.tsx`
- Create: `canvas_ui/src/components/ProjectHome.test.tsx`
- Modify: `canvas_ui/src/api.test.ts`
- Modify: `canvas_ui/src/styles.css`

**Interfaces:**
- Consumes: schema 2 `CanvasRecord.kind`
- Produces: app view state `{page: 'projects'|'project'|'canvas', projectId?, canvasId?}`
- Produces: `CanvasApi.createCanvas(projectId, title, kind)`

- [x] **Step 1: Write the failing project-flow tests**

```tsx
it('enters the new empty project and offers both canvas types', async () => {
  render(<ProjectHomeHarness />);
  await user.click(screen.getByRole('button', { name: '创建项目' }));
  expect(await screen.findByRole('heading', { name: '镜头项目' })).toBeVisible();
  expect(screen.getByRole('button', { name: '新建普通画布' })).toBeVisible();
  expect(screen.getByRole('button', { name: '新建智能画布' })).toBeVisible();
  expect(screen.queryByText('尚未选择项目')).not.toBeInTheDocument();
});
```

- [x] **Step 2: Run tests and verify the stale local project state fails**

Run: `cd canvas_ui && npm test -- ProjectHome.test.tsx api.test.ts`

Expected: FAIL because project creation only appends to bootstrap and never changes the active view.

- [x] **Step 3: Implement explicit page navigation and canvas launcher**

```tsx
const [location, setLocation] = useState<AppLocation>({ page: 'projects' });

async function createProject(name: string) {
  const project = await api.createProject(name);
  setBootstrap(value => value && ({ ...value, projects: [...(value.projects ?? []), project] }));
  setLocation({ page: 'project', projectId: project.id });
  localStorage.setItem('vidfast:last-project', project.id);
}

async function createCanvas(kind: CanvasKind, title: string) {
  const canvas = await api.createCanvas(activeProject.id, title, kind);
  await openCanvas(canvas.id);
  localStorage.setItem('vidfast:last-canvas', canvas.id);
}
```

On bootstrap, restore `vidfast:last-canvas` only when it still belongs to a live project; otherwise restore `vidfast:last-project`, otherwise show the project index. Project cards show both canvas counts and unfinished job/request counts computed from private bootstrap data.

- [x] **Step 4: Verify project and canvas navigation**

Run: `cd canvas_ui && npm test -- ProjectHome.test.tsx api.test.ts && npm run typecheck`

Expected: PASS; a new project renders its own empty page and each launcher sends the selected kind.

- [x] **Step 5: Commit**

```bash
git add canvas_ui/src/types.ts canvas_ui/src/api.ts canvas_ui/src/App.tsx canvas_ui/src/components/ProjectBrowser.tsx canvas_ui/src/components/ProjectHome.tsx canvas_ui/src/components/CanvasLauncher.tsx canvas_ui/src/components/ProjectHome.test.tsx canvas_ui/src/api.test.ts canvas_ui/src/styles.css
git commit -m "fix: make project creation enter a usable project home"
```

### Task 3: Project, canvas, and asset lifecycle UI

**Files:**
- Modify: `canvas_ui/src/api.ts`
- Modify: `canvas_ui/src/components/ProjectHome.tsx`
- Create: `canvas_ui/src/components/RecycleBin.tsx`
- Create: `canvas_ui/src/components/AssetLibrary.tsx`
- Create: `canvas_ui/src/components/AssetLibrary.test.tsx`
- Modify: `canvas_ui/src/App.tsx`
- Modify: `canvas_ui/src/styles.css`
- Modify: `canvas_ui/e2e/canvas.spec.ts`
- Modify: `vidfast_canvas_store.py`
- Modify: `vidfast_canvas_assets.py`
- Modify: `vidfast_webui.py`
- Modify: `test_vidfast_canvas_store.py`
- Modify: `test_vidfast_canvas_assets.py`
- Modify: `test_vidfast_webui.py`

**Interfaces:**
- Produces: `CanvasStore.move_canvas(canvas_id, project_id)`, `CanvasAssetStore.rename(asset_id, name)` and `CanvasAssetStore.move(asset_id, project_id)`
- Produces: rename, duplicate, move, trash, restore and purge UI around typed APIs
- Produces: searchable project asset list with drag payload `application/x-vidfast-asset-id`

- [x] **Step 1: Add lifecycle and asset-library tests**

```tsx
it('filters assets and exposes a managed drag id', async () => {
  render(<AssetLibrary projectId="p1" assets={fixtures} />);
  await user.type(screen.getByRole('searchbox'), '角色');
  expect(screen.getByText('角色参考.png')).toBeVisible();
  expect(screen.queryByText('环境.mp4')).not.toBeInTheDocument();
  fireEvent.dragStart(screen.getByText('角色参考.png'));
  expect(dataTransfer.getData('application/x-vidfast-asset-id')).toBe('a1');
});
```

- [x] **Step 2: Run and verify failure**

Run: `cd canvas_ui && npm test -- AssetLibrary.test.tsx`

Expected: FAIL because no persistent asset library or lifecycle surface exists.

- [x] **Step 3: Implement lifecycle actions and shared asset library**

```ts
export interface CanvasListFilters { project_id?: string; deleted?: boolean }
export interface AssetListFilters { project_id?: string; deleted?: boolean }

async moveCanvas(id: string, projectId: string, baseRevision: number) {
  return this.post<CanvasRecord>(`/api/canvas/canvases/${id}/move`, { project_id: projectId, base_revision: baseRevision });
}
```

Backend lifecycle methods validate that the destination project is live, update project ownership atomically, reject moving a referenced asset away from a canvas in its original project, and update timestamps. Implement visible menus with confirmation only for permanent deletion, block deletion of the default project, and refresh lists from returned server records rather than optimistic guessed records.

- [x] **Step 4: Run component, API and browser lifecycle tests**

Run: `python3 -m unittest test_vidfast_canvas_store test_vidfast_canvas_assets test_vidfast_webui.CanvasWebUITests -v && cd canvas_ui && npm test && npm run typecheck`

Expected: PASS; rename/duplicate/trash/restore/purge call the exact routes and assets remain managed IDs.

- [x] **Step 5: Commit**

```bash
git add canvas_ui/src/api.ts canvas_ui/src/components/ProjectHome.tsx canvas_ui/src/components/RecycleBin.tsx canvas_ui/src/components/AssetLibrary.tsx canvas_ui/src/components/AssetLibrary.test.tsx canvas_ui/src/App.tsx canvas_ui/src/styles.css canvas_ui/e2e/canvas.spec.ts vidfast_canvas_store.py vidfast_canvas_assets.py vidfast_webui.py test_vidfast_canvas_store.py test_vidfast_canvas_assets.py test_vidfast_webui.py
git commit -m "feat: add project lifecycle and shared asset library"
```

### Task 4: Structured graph patches and revision-safe APIs

**Files:**
- Create: `vidfast_canvas_graph.py`
- Create: `test_vidfast_canvas_graph.py`
- Modify: `vidfast_canvas_store.py`
- Modify: `vidfast_webui.py`
- Modify: `test_vidfast_webui.py`
- Modify: `canvas_ui/src/api.ts`

**Interfaces:**
- Produces: `CanvasGraphService.apply(canvas_id, base_revision, operations, idempotency_key) -> CanvasRecord`
- Operation union: `add_nodes`, `update_nodes`, `move_nodes`, `connect_nodes`, `delete_nodes`, `set_project`, `set_codex_binding`

- [x] **Step 1: Write patch contract tests**

```python
def test_patch_is_atomic_revision_checked_and_idempotent(self):
    first = graph.apply("c1", 1, [{"op": "add_nodes", "nodes": [node]}], "key-1")
    replay = graph.apply("c1", 1, [{"op": "add_nodes", "nodes": [node]}], "key-1")
    self.assertEqual(first, replay)
    with self.assertRaisesRegex(CanvasStoreError, "版本"):
        graph.apply("c1", 1, [{"op": "move_nodes", "positions": {"n1": {"x": 2, "y": 3}}}], "key-2")
```

- [x] **Step 2: Run and verify missing service failure**

Run: `python3 -m unittest test_vidfast_canvas_graph -v`

Expected: FAIL importing `vidfast_canvas_graph`.

- [x] **Step 3: Implement closed operations and POST patch route**

```python
def apply(self, canvas_id, base_revision, operations, idempotency_key):
    cached = self._replays.get((canvas_id, idempotency_key))
    if cached is not None:
        return copy.deepcopy(cached)
    current = self.store.get_canvas(canvas_id)
    if current["revision"] != base_revision:
        raise CanvasStoreError("canvas_conflict", "画布版本已变化", 409, latest=current)
    document = self._apply_operations(current, operations)
    saved = self.store.save_canvas(canvas_id, base_revision, document)
    self._remember(canvas_id, idempotency_key, saved)
    return saved
```

- [x] **Step 4: Run graph and HTTP contract regressions**

Run: `python3 -m unittest test_vidfast_canvas_graph test_vidfast_webui.CanvasWebUITests -v`

Expected: PASS; unknown operations and unknown fields return stable 400 errors, stale revisions return 409 with `latest`.

- [x] **Step 5: Commit**

```bash
git add vidfast_canvas_graph.py test_vidfast_canvas_graph.py vidfast_canvas_store.py vidfast_webui.py test_vidfast_webui.py canvas_ui/src/api.ts
git commit -m "feat: add revision-safe canvas graph patches"
```

## Phase B：Codex 邮箱与 MCP

### Task 5: Durable Codex request mailbox

**Files:**
- Create: `vidfast_codex_mailbox.py`
- Create: `test_vidfast_codex_mailbox.py`
- Modify: `vidfast_webui.py`
- Modify: `test_vidfast_webui.py`

**Interfaces:**
- Produces: `CodexMailbox.create_request(canvas_id, node_ids, mode, base_revision, composer=None) -> dict`
- Produces: `claim_request`, `cancel_request`, `fail_request`, `list_requests`, `get_request`
- Writes: `canvas/codex/<canvas-id>/context.md` and `requests/<run-id>.json`

- [x] **Step 1: Write state-machine and frozen-snapshot tests**

```python
def test_request_freezes_revision_graph_and_assets(self):
    request = mailbox.create_request("c1", ["n1"], "codex_image", 4)
    self.assertEqual(request["status"], "waiting_codex")
    self.assertEqual(request["canvas_revision"], 4)
    self.assertEqual(json.loads(request_path.read_text()), request)

def test_claim_cancel_and_retry_are_durable(self):
    claimed = mailbox.claim_request("c1", run_id)
    self.assertEqual(claimed["status"], "claimed")
    reopened = CodexMailbox(root, canvas_store, asset_store)
    self.assertEqual(reopened.get_request("c1", run_id)["status"], "claimed")
```

- [x] **Step 2: Run and verify import failure**

Run: `python3 -m unittest test_vidfast_codex_mailbox -v`

Expected: FAIL because the mailbox module does not exist.

- [x] **Step 3: Implement atomic request files and context generation**

```python
REQUEST_STATES = {"waiting_codex", "claimed", "delivered", "validating", "imported", "failed", "cancelled", "quarantined"}

def create_request(self, canvas_id, node_ids, mode, base_revision, composer=None):
    canvas = self.canvas_store.get_canvas(canvas_id)
    if canvas["revision"] != base_revision:
        raise CanvasStoreError("canvas_conflict", "画布版本已变化", 409, latest=canvas)
    run_id = self.id_factory()
    snapshot = self._freeze_canvas_selection(canvas, node_ids, mode, composer)
    record = self._validated_request(canvas_id, node_ids, mode, snapshot, run_id)
    self._atomic_json(self._request_path(canvas_id, run_id), record)
    self._write_context(canvas_id)
    return self._public(record)
```

- [x] **Step 4: Run mailbox and web route tests**

Run: `python3 -m unittest test_vidfast_codex_mailbox test_vidfast_webui.CanvasWebUITests -v`

Expected: PASS; reload retains requests and no request contains an original absolute asset path.

- [x] **Step 5: Commit**

```bash
git add vidfast_codex_mailbox.py test_vidfast_codex_mailbox.py vidfast_webui.py test_vidfast_webui.py
git commit -m "feat: add durable Codex canvas requests"
```

### Task 6: Delivery validation, import, and result attachment

**Files:**
- Modify: `vidfast_codex_mailbox.py`
- Modify: `test_vidfast_codex_mailbox.py`
- Modify: `vidfast_canvas_assets.py`
- Modify: `vidfast_canvas_graph.py`
- Modify: `vidfast_webui.py`

**Interfaces:**
- Produces: `CodexMailbox.publish_delivery(canvas_id, run_id) -> DeliveryResult`
- Produces: `CodexMailbox.recover_ready_deliveries() -> list[DeliveryResult]`
- Delivery idempotency key is exactly `run_id`

- [x] **Step 1: Write actual-directory delivery tests**

```python
def test_ready_text_and_png_import_once_and_append_result(self):
    write_delivery(run_id, manifest={"outputs": ["result.md", "files/result.png"]}, ready=True)
    first = mailbox.publish_delivery("c1", run_id)
    second = mailbox.publish_delivery("c1", run_id)
    self.assertTrue(first["created"])
    self.assertFalse(second["created"])
    canvas = store.get_canvas("c1")
    self.assertEqual([n["data"]["run_id"] for n in canvas["nodes"] if n["type"] == "result"], [run_id])

def test_deleted_source_becomes_unattached_and_symlink_is_quarantined(self):
    store.save_canvas("c1", 1, empty_document())
    write_delivery(run_id, manifest=valid_manifest(), ready=True)
    imported = mailbox.publish_delivery("c1", run_id)
    self.assertFalse(imported["attached"])
    self.assertEqual(mailbox.list_unattached("c1")[0]["run_id"], run_id)
    other = create_claimed_request()
    write_delivery(other["run_id"], manifest=valid_manifest(), ready=False)
    (delivery_files(other) / "result.png").symlink_to(outside_png)
    touch_ready(other)
    with self.assertRaises(CodexMailboxError):
        mailbox.publish_delivery("c1", other["run_id"])
    self.assertEqual(mailbox.get_request("c1", other["run_id"])["status"], "quarantined")
```

- [x] **Step 2: Run and verify failures**

Run: `python3 -m unittest test_vidfast_codex_mailbox.CodexDeliveryTests -v`

Expected: FAIL because delivery publication and READY recovery are absent.

- [x] **Step 3: Implement one validation/import path**

```python
def publish_delivery(self, canvas_id, run_id):
    request = self.get_request(canvas_id, run_id)
    if request["status"] == "imported":
        return {"created": False, **request["delivery_result"]}
    delivery = self._validate_ready_tree(canvas_id, run_id)
    assets = [self.asset_store.import_bytes(request["project_id"], f.name, f.mime, f.data) for f in delivery.files]
    attached = self._attach_result_or_record_orphan(request, delivery.text, assets)
    return self._mark_imported(request, attached)
```

Validation rejects absolute paths, `..`, symlinks, non-regular files, mismatched IDs/MIME, invalid UTF-8 and configured size overflow before importing any file.

- [x] **Step 4: Run delivery, asset and store regressions**

Run: `python3 -m unittest test_vidfast_codex_mailbox test_vidfast_canvas_assets test_vidfast_canvas_store -v`

Expected: PASS; duplicate publication returns the first imported IDs and startup recovery imports every valid READY delivery exactly once.

- [x] **Step 5: Commit**

```bash
git add vidfast_codex_mailbox.py test_vidfast_codex_mailbox.py vidfast_canvas_assets.py vidfast_canvas_graph.py vidfast_webui.py
git commit -m "feat: import Codex deliveries as immutable results"
```

### Task 7: VidFast stdio MCP server

**Files:**
- Create: `vidfast_mcp_server.py`
- Create: `test_vidfast_mcp_server.py`
- Modify: `README.md`

**Interfaces:**
- Produces: MCP protocol methods `initialize`, `tools/list`, `tools/call`
- Tool names exactly match design section 8; tools delegate to stores/services rather than HTTP loopback
- Produces CLI: `python3 vidfast_mcp_server.py --output-dir <path>`

- [x] **Step 1: Write JSON-RPC and tool contract tests**

```python
def test_initialize_and_tools_list_are_valid_mcp_messages(self):
    response = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": initialize_params})
    self.assertEqual(response["result"]["protocolVersion"], SUPPORTED_PROTOCOL_VERSION)
    names = {tool["name"] for tool in rpc(tools_list)["result"]["tools"]}
    self.assertTrue({"open_canvas", "add_nodes", "create_codex_request", "publish_delivery"} <= names)

def test_tools_call_modifies_the_real_canvas_store(self):
    rpc(call_tool("add_nodes", {"canvas_id": "c1", "base_revision": 1, "idempotency_key": "k", "nodes": [node]}))
    self.assertEqual(store.get_canvas("c1")["nodes"][0]["id"], "n1")
```

- [x] **Step 2: Run and verify missing server failure**

Run: `python3 -m unittest test_vidfast_mcp_server -v`

Expected: FAIL importing the MCP server.

- [x] **Step 3: Implement newline-delimited stdio MCP transport and closed tool schemas**

```python
def dispatch(message, services):
    method = message.get("method")
    if method == "initialize":
        return result(message, initialize_result())
    if method == "tools/list":
        return result(message, {"tools": TOOL_SCHEMAS})
    if method == "tools/call":
        return result(message, call_tool(services, message["params"]))
    return error(message, -32601, "Method not found")
```

The server writes protocol frames only to stdout, diagnostics only to stderr, and never starts the VidFast web server or a Codex process.

- [x] **Step 4: Run protocol tests and a real subprocess smoke test**

Run: `python3 -m unittest test_vidfast_mcp_server -v && printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"1"}}}' | python3 vidfast_mcp_server.py --output-dir /tmp/vidfast-mcp-smoke`

Expected: tests PASS and stdout contains one valid JSON-RPC result with server name `vidfast`.

- [x] **Step 5: Commit**

```bash
git add vidfast_mcp_server.py test_vidfast_mcp_server.py README.md
git commit -m "feat: expose canvas workflows through local MCP"
```

### Task 8: Codex handoff UI and delivery status

**Files:**
- Create: `canvas_ui/src/components/CodexHandoff.tsx`
- Create: `canvas_ui/src/components/CodexHandoff.test.tsx`
- Create: `canvas_ui/src/components/RecoveryInbox.tsx`
- Modify: `canvas_ui/src/components/TaskDrawer.tsx`
- Modify: `canvas_ui/src/api.ts`
- Modify: `canvas_ui/src/types.ts`
- Modify: `canvas_ui/src/App.tsx`
- Modify: `canvas_ui/src/styles.css`

**Interfaces:**
- Consumes: request endpoints and mailbox states from Tasks 5–6
- Produces: “交给 Codex” creates only a local request; “复制绑定提示” never invokes Codex

- [x] **Step 1: Write UI behavior tests**

```tsx
it('creates a local request and explains the manual Codex continuation', async () => {
  render(<CodexHandoff canvas={canvas} api={api} />);
  await user.click(screen.getByRole('button', { name: '交给 Codex' }));
  expect(api.createCodexRequest).toHaveBeenCalledWith(expect.objectContaining({ canvas_id: 'c1' }));
  expect(await screen.findByText('待 Codex 处理')).toBeVisible();
  expect(screen.getByText('回到绑定的 Codex 任务并输入“处理待办”')).toBeVisible();
});
```

- [x] **Step 2: Run and verify missing UI failure**

Run: `cd canvas_ui && npm test -- CodexHandoff.test.tsx`

Expected: FAIL because no handoff component exists.

- [x] **Step 3: Implement request, binding prompt, status, cancel and recovery UI**

```tsx
const request = await api.createCodexRequest({
  canvas_id: canvas.id,
  node_ids: selectedNodeIds,
  mode,
  base_revision: canvas.revision,
});
setNotice({ tone: 'success', text: `待办 ${request.run_id} 已写入本地；请回到绑定的 Codex 任务处理待办。` });
```

- [x] **Step 4: Run frontend tests and typecheck**

Run: `cd canvas_ui && npm test && npm run typecheck`

Expected: PASS; no component contains Codex URL, token, App Server or automatic wake-up logic.

- [x] **Step 5: Commit**

```bash
git add canvas_ui/src/components/CodexHandoff.tsx canvas_ui/src/components/CodexHandoff.test.tsx canvas_ui/src/components/RecoveryInbox.tsx canvas_ui/src/components/TaskDrawer.tsx canvas_ui/src/api.ts canvas_ui/src/types.ts canvas_ui/src/App.tsx canvas_ui/src/styles.css
git commit -m "feat: add manual Codex canvas handoff"
```

## Phase C：普通画布、智能画布与 ComfyUI

### Task 9: Shared editor interactions and workflow transfer

**Files:**
- Modify: `canvas_ui/src/state/canvasReducer.ts`
- Modify: `canvas_ui/src/state/canvasReducer.test.ts`
- Modify: `canvas_ui/src/editor/CanvasWorkspace.tsx`
- Create: `canvas_ui/src/editor/CreateMenu.tsx`
- Create: `canvas_ui/src/editor/WorkflowTransfer.tsx`
- Create: `canvas_ui/src/editor/WorkflowTransfer.test.tsx`
- Modify: `canvas_ui/src/editor/connectionRules.ts`
- Modify: `canvas_ui/src/styles.css`
- Modify: `vidfast_webui.py`
- Modify: `test_vidfast_webui.py`

**Interfaces:**
- Produces: multi-select, rectangle selection, delete, copy/paste, Alt duplicate, Alt+Shift duplicate with incoming edges, undo/redo, fit view, minimap, auto-layout
- Produces: versioned workflow JSON import/export that appends remapped IDs
- Produces: ZIP export with `workflow.json` and referenced managed assets; ZIP import validates and registers assets before appending nodes

- [x] **Step 1: Write reducer and workflow transfer tests**

```ts
it('duplicates selection and remaps internal edges without mutating originals', () => {
  const next = canvasReducer(state, { type: 'duplicate-selection', ids: ['a', 'b'], keepIncoming: false, offset: { x: 32, y: 32 } });
  expect(next.present?.nodes).toHaveLength(4);
  expect(new Set(next.present?.nodes.map(node => node.id)).size).toBe(4);
  expect(next.present?.edges.filter(edge => edge.source !== 'a' && edge.target !== 'b')).toHaveLength(1);
});

it('imports a workflow by remapping every node and edge id', () => {
  const appended = importWorkflow(document, exportedSelection);
  expect(appended.nodes.every(node => !existingIds.has(node.id))).toBe(true);
});
```

- [x] **Step 2: Run and verify missing actions fail**

Run: `cd canvas_ui && npm test -- canvasReducer.test.ts WorkflowTransfer.test.tsx`

Expected: FAIL for unknown actions and missing workflow module.

- [x] **Step 3: Implement shared interaction layer**

```ts
type ExistingCanvasAction =
  | { type: 'load'; canvas: CanvasRecord }
  | { type: 'set-nodes'; nodes: CanvasNode[] }
  | { type: 'set-edges'; edges: CanvasEdge[] }
  | { type: 'set-viewport'; viewport: CanvasViewport }
  | { type: 'undo' }
  | { type: 'redo' };

export type CanvasAction =
  | { type: 'duplicate-selection'; ids: string[]; keepIncoming: boolean; offset: Point }
  | { type: 'append-workflow'; document: CanvasDocument; offset: Point }
  | { type: 'auto-layout' }
  | ExistingCanvasAction;
```

Use XYFlow built-in selection/minimap/fit-view events, keep all graph mutations in the reducer, and validate imported node data through the same closed frontend definitions before dispatch. The ZIP endpoint uses `zipfile.ZipFile`, rejects duplicate member names, absolute/traversal paths and symlinks, imports assets through `CanvasAssetStore`, remaps their managed IDs, then appends the validated workflow.

- [x] **Step 4: Run full frontend tests**

Run: `python3 -m unittest test_vidfast_webui.CanvasWebUITests -v && cd canvas_ui && npm test && npm run typecheck`

Expected: PASS; undo restores every graph mutation and imported workflows do not collide with existing IDs.

- [x] **Step 5: Commit**

```bash
git add canvas_ui/src/state/canvasReducer.ts canvas_ui/src/state/canvasReducer.test.ts canvas_ui/src/editor/CanvasWorkspace.tsx canvas_ui/src/editor/CreateMenu.tsx canvas_ui/src/editor/WorkflowTransfer.tsx canvas_ui/src/editor/WorkflowTransfer.test.tsx canvas_ui/src/editor/connectionRules.ts canvas_ui/src/styles.css vidfast_webui.py test_vidfast_webui.py
git commit -m "feat: complete shared canvas editing interactions"
```

### Task 10: Classic canvas nodes and closed connection rules

**Files:**
- Modify: `vidfast_canvas_store.py`
- Modify: `test_vidfast_canvas_store.py`
- Modify: `canvas_ui/src/types.ts`
- Create: `canvas_ui/src/nodes/LlmNode.tsx`
- Create: `canvas_ui/src/nodes/ImageGenerationNode.tsx`
- Create: `canvas_ui/src/nodes/ComfyUINode.tsx`
- Create: `canvas_ui/src/nodes/GroupNode.tsx`
- Create: `canvas_ui/src/nodes/LoopNode.tsx`
- Modify: `canvas_ui/src/nodes/ResultNode.tsx`
- Modify: `canvas_ui/src/components/NodeInspector.tsx`
- Modify: `canvas_ui/src/components/NodeInspector.test.tsx`
- Modify: `canvas_ui/src/editor/connectionRules.ts`
- Modify: `canvas_ui/src/editor/connectionRules.test.ts`

**Interfaces:**
- Produces all schema 2 node types and closed data fields
- LLM/image nodes create Codex requests; video uses existing prepare/confirm/submit; ComfyUI uses Task 12

- [x] **Step 1: Write backend schema and frontend port tests**

```python
def test_schema_two_accepts_declared_nodes_and_rejects_unknown_data(self):
    for node_type in ("llm", "image_generation", "comfyui", "group", "loop"):
        self.assertEqual(store.save_canvas("c1", revision, document_for(node_type))["nodes"][0]["type"], node_type)
    with self.assertRaises(CanvasStoreError):
        store.save_canvas("c1", revision, document_with_secret_field())
```

```ts
expect(isValidConnection(promptOutput, llmPrompt)).toBe(true);
expect(isValidConnection(videoOutput, llmPrompt)).toBe(false);
expect(isValidConnection(loopOutput, loopInput)).toBe(false);
```

- [x] **Step 2: Run and verify unsupported node failures**

Run: `python3 -m unittest test_vidfast_canvas_store -v && cd canvas_ui && npm test -- connectionRules.test.ts NodeInspector.test.tsx`

Expected: FAIL because only four node types exist.

- [x] **Step 3: Implement typed nodes, ports and inspector forms**

```ts
export type NodeType = 'asset' | 'prompt' | 'llm' | 'image_generation' | 'video_generation' | 'comfyui' | 'group' | 'loop' | 'result';

export interface LoopNodeData extends Record<string, unknown> {
  iterations: number; // server-validated 1..20
  label?: string;
}
```

Result nodes render text, image, video or audio based on managed output metadata; they never interpret arbitrary HTML from `result.md`.

- [x] **Step 4: Run backend and frontend node suites**

Run: `python3 -m unittest test_vidfast_canvas_store -v && cd canvas_ui && npm test && npm run typecheck`

Expected: PASS; every port accepts only documented source kinds and loop count 0 or 21 is rejected server-side.

- [x] **Step 5: Commit**

```bash
git add vidfast_canvas_store.py test_vidfast_canvas_store.py canvas_ui/src/types.ts canvas_ui/src/nodes/LlmNode.tsx canvas_ui/src/nodes/ImageGenerationNode.tsx canvas_ui/src/nodes/ComfyUINode.tsx canvas_ui/src/nodes/GroupNode.tsx canvas_ui/src/nodes/LoopNode.tsx canvas_ui/src/nodes/ResultNode.tsx canvas_ui/src/components/NodeInspector.tsx canvas_ui/src/components/NodeInspector.test.tsx canvas_ui/src/editor/connectionRules.ts canvas_ui/src/editor/connectionRules.test.ts
git commit -m "feat: add complete classic canvas node set"
```

### Task 11: Smart canvas composer and full-workflow freezing

**Files:**
- Create: `canvas_ui/src/editor/SmartCanvas.tsx`
- Create: `canvas_ui/src/editor/SmartComposer.tsx`
- Create: `canvas_ui/src/editor/SmartCanvas.test.tsx`
- Modify: `canvas_ui/src/App.tsx`
- Modify: `canvas_ui/src/types.ts`
- Modify: `canvas_ui/src/styles.css`
- Modify: `vidfast_codex_mailbox.py`
- Modify: `test_vidfast_codex_mailbox.py`

**Interfaces:**
- Consumes: shared reducer, AssetLibrary, WorkflowTransfer and CodexHandoff
- Produces: smart composer modes `codex_llm`, `codex_image`, `vidfast_video`, `comfyui`
- Produces finite dependency-ordered request snapshot including groups and loops

- [x] **Step 1: Write composer and snapshot tests**

```tsx
it('freezes the complete smart graph and composer parameters', async () => {
  render(<SmartCanvas canvas={smartCanvas} />);
  await user.selectOptions(screen.getByLabelText('执行模式'), 'codex_image');
  await user.type(screen.getByLabelText('中央提示词'), '雨夜街道');
  await user.click(screen.getByRole('button', { name: '交给 Codex' }));
  expect(api.createCodexRequest).toHaveBeenCalledWith(expect.objectContaining({
    mode: 'codex_image', base_revision: smartCanvas.revision,
    composer: expect.objectContaining({ prompt: '雨夜街道' }),
  }));
});
```

- [x] **Step 2: Run and verify missing smart editor failure**

Run: `cd canvas_ui && npm test -- SmartCanvas.test.tsx`

Expected: FAIL importing SmartCanvas.

- [x] **Step 3: Implement smart canvas and server-side finite workflow validation**

```ts
interface SmartComposerState {
  mode: 'codex_llm' | 'codex_image' | 'vidfast_video' | 'comfyui';
  prompt: string;
  parameters: Record<string, ParameterValue>;
  selectedAssetIds: string[];
}
```

Reject dependency cycles, missing managed assets and loops outside 1..20 when the mailbox freezes the request; display the exact validation message in the composer.

- [x] **Step 4: Run smart frontend and mailbox tests**

Run: `cd canvas_ui && npm test -- SmartCanvas.test.tsx && npm run typecheck && cd .. && python3 -m unittest test_vidfast_codex_mailbox -v`

Expected: PASS; smart state survives save/reload and request JSON contains a complete immutable workflow snapshot.

- [x] **Step 5: Commit**

```bash
git add canvas_ui/src/editor/SmartCanvas.tsx canvas_ui/src/editor/SmartComposer.tsx canvas_ui/src/editor/SmartCanvas.test.tsx canvas_ui/src/App.tsx canvas_ui/src/types.ts canvas_ui/src/styles.css vidfast_codex_mailbox.py test_vidfast_codex_mailbox.py
git commit -m "feat: add Codex-driven smart canvas composer"
```

### Task 12: Local ComfyUI adapter and durable jobs

**Files:**
- Create: `vidfast_comfyui.py`
- Create: `test_vidfast_comfyui.py`
- Modify: `vidfast_task_store.py`
- Modify: `vidfast_webui.py`
- Modify: `test_vidfast_webui.py`
- Modify: `vidfast_mcp_server.py`
- Modify: `test_vidfast_mcp_server.py`
- Modify: `canvas_ui/src/api.ts`
- Modify: `canvas_ui/src/components/NodeInspector.tsx`
- Modify: `canvas_ui/src/components/ConfirmRunDialog.tsx`

**Interfaces:**
- Produces: `ComfyUIService.prepare_run(canvas_id, node_id) -> summary`
- Produces: `ComfyUIService.submit_run(snapshot) -> PublicJob`
- Uses ComfyUI `/upload/image`, `/prompt`, `/history/{prompt_id}`, `/view`

- [x] **Step 1: Write fake-ComfyUI contract tests**

```python
def test_workflow_upload_prompt_poll_and_output_import(self):
    prepared = service.prepare_run("c1", "comfy1")
    job = service.submit_run(prepared["snapshot"])
    fake.run_until_complete(job["id"])
    completed = task_store.get(job["id"])
    self.assertEqual(completed["status"], "succeeded")
    self.assertEqual(fake.prompt_payload["prompt"]["3"]["inputs"]["image"], fake.uploaded_name)
    self.assertEqual(canvas_results(job["run_id"]), 1)
```

- [x] **Step 2: Run and verify missing adapter failure**

Run: `python3 -m unittest test_vidfast_comfyui -v`

Expected: FAIL importing `vidfast_comfyui`.

- [x] **Step 3: Implement configurable local adapter and recovery**

```python
class ComfyUIService:
    def prepare_run(self, canvas_id, node_id):
        workflow, bindings = self._validated_workflow(canvas_id, node_id)
        return {"snapshot": self._freeze(workflow, bindings), "summary": self._summary(workflow, bindings)}

    def submit_run(self, snapshot):
        job = self.jobs.create(provider="comfyui", status="queued", **self._provenance(snapshot))
        self.executor.submit(self._execute, job["id"], snapshot)
        return self.jobs.public(job)
```

Persist `prompt_id` before polling, resume submitted jobs after restart without posting `/prompt` again, import each output as a managed asset, and append one result node per output.

- [x] **Step 4: Run adapter, MCP and web regressions**

Run: `python3 -m unittest test_vidfast_comfyui test_vidfast_mcp_server test_vidfast_webui -v`

Expected: PASS; the fake server observes one `/prompt` submission and restart resumes from the stored `prompt_id`.

- [x] **Step 5: Commit**

```bash
git add vidfast_comfyui.py test_vidfast_comfyui.py vidfast_task_store.py vidfast_webui.py test_vidfast_webui.py vidfast_mcp_server.py test_vidfast_mcp_server.py canvas_ui/src/api.ts canvas_ui/src/components/NodeInspector.tsx canvas_ui/src/components/ConfirmRunDialog.tsx
git commit -m "feat: run local ComfyUI workflows from canvases"
```

## Phase D：构建、实际内容验收与修复循环

### Task 13: Browser E2E and disk/API acceptance harness

**Files:**
- Modify: `canvas_ui/e2e/server.py`
- Replace: `canvas_ui/e2e/canvas.spec.ts`
- Create: `canvas_ui/e2e/codex-delivery.spec.ts`
- Create: `canvas_ui/e2e/comfyui.spec.ts`
- Create: `scripts/verify_canvas_delivery.py`
- Create: `test_verify_canvas_delivery.py`
- Modify: `README.md`

**Interfaces:**
- Produces deterministic local fake video and ComfyUI providers
- Produces verifier that compares page-created IDs with projects.json, canvas JSON, request JSON, asset index and job records

- [x] **Step 1: Write failing end-to-end scenarios**

```ts
test('project, both canvases, Codex delivery and restart remain consistent', async ({ page }) => {
  await createProject(page, '实际验收项目');
  await createCanvas(page, 'classic', '普通制作');
  await createCanvas(page, 'smart', '智能制作');
  const request = await handoffToCodex(page, 'codex_image');
  await writeReadyDelivery(request, ['result.md', 'files/result.png']);
  await publishDelivery(page, request.run_id);
  await expect(page.locator('.react-flow__node-result')).toHaveCount(1);
  await restartServer();
  await expect(page.getByText('智能制作')).toBeVisible();
  await assertDiskApiConsistency(request.run_id);
});
```

- [x] **Step 2: Build and run E2E to expose remaining gaps**

Run: `cd canvas_ui && npm run build && npm run e2e`

Expected: FAIL at the first not-yet-integrated browser or disk behavior; preserve the trace as evidence for the repair.

- [x] **Step 3: Implement fixtures and an exact consistency verifier**

```python
def verify(root, canvas_id, run_id):
    canvas = load_canvas(root, canvas_id)
    request = load_request(root, canvas_id, run_id)
    assets = load_assets(root)
    results = [node for node in canvas["nodes"] if node["type"] == "result" and node["data"]["run_id"] == run_id]
    assert request["status"] == "imported"
    assert len(results) == 1
    for asset_id in results[0]["data"].get("asset_ids", []):
        assert asset_id in assets and managed_file(root, assets[asset_id]).is_file()
```

- [x] **Step 4: Run full automated acceptance**

Run: `python3 -m unittest discover -p 'test_*.py' -v && cd canvas_ui && npm test && npm run build && npm run e2e`

Expected: all Python, Vitest, typecheck/build and Playwright tests PASS.

- [x] **Step 5: Commit**

```bash
git add canvas_ui/e2e/server.py canvas_ui/e2e/canvas.spec.ts canvas_ui/e2e/codex-delivery.spec.ts canvas_ui/e2e/comfyui.spec.ts scripts/verify_canvas_delivery.py test_verify_canvas_delivery.py README.md webui/canvas
git commit -m "test: verify dual canvas workflows end to end"
```

### Task 14: Real-page self-review, documentation correction, and final regression

**Files:**
- Modify when evidence requires: `docs/superpowers/specs/2026-08-30-vidfast-codex-canvas-design.md`
- Create: `docs/acceptance/2026-08-30-codex-dual-canvas.md`
- Modify when evidence requires: implementation and tests from Tasks 1–13

**Interfaces:**
- Produces a user-readable acceptance report mapping each observed result to the function it proves
- Does not mark complete while any obvious functional break remains

- [x] **Step 1: Start the built application with an isolated real output directory**

Run: `tmpdir=$(mktemp -d /tmp/vidfast-acceptance.XXXXXX) && python3 vidfast_webui.py --output-dir "$tmpdir" --no-browser`

Expected: server starts on loopback and `/canvas/` serves the newly built bundle.

- [x] **Step 2: Execute the ten design acceptance scenarios in the actual browser**

Use the real page to create a project, both canvas types, nodes, connections, copies, undo/redo, workflow export/import, Codex request and READY text/image delivery; run fake video and fake ComfyUI; restart the server and reopen the same project.

Expected: visible page records, HTTP records and on-disk JSON/media agree for every stable ID and status.

- [x] **Step 3: Record evidence and meaning, not just pass/fail**

```markdown
| Observed result | Evidence | Function proven |
| --- | --- | --- |
| New project opens its empty home | screenshot + project API record | project navigation loop and create defect fixed |
| READY image creates one result after two publish calls | request JSON + canvas JSON + asset index | delivery validation, import and idempotency |
| restart shows the same pending/completed jobs | before/after API snapshots | durable recovery without duplicate submission |
```

- [x] **Step 4: For each discovered functional issue, repair in this order**

1. Add the observed failing scenario to the closest automated test.
2. If the accepted design assumption was wrong or incomplete, patch the design or acceptance document first.
3. Make the smallest implementation repair.
4. Re-run the focused test, then the browser scenario, then the complete regression command from Task 13.
5. Repeat until another complete real-page pass reveals no obvious functional issue.

- [x] **Step 5: Run final clean verification and inspect repository scope**

Run: `python3 -m unittest discover -p 'test_*.py' -v && cd canvas_ui && npm test && npm run build && npm run e2e && cd .. && git diff --check && git status --short`

Expected: every suite PASS, `git diff --check` is empty, only intentional files are modified, and `画布/` remains untouched and untracked.

- [x] **Step 6: Commit acceptance evidence and any final repairs**

```bash
git add docs/acceptance/2026-08-30-codex-dual-canvas.md docs/superpowers/specs/2026-08-30-vidfast-codex-canvas-design.md
git add -u
git commit -m "docs: record dual canvas acceptance evidence"
```

At this point pause for the user's hands-on acceptance. Do not claim that LLM/image generation was proxied through VidFast: the proven function is that Codex can read the pending request, use its own capabilities, write a local delivery, and VidFast imports and displays that delivery.
