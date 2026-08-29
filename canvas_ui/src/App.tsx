import { useEffect, useMemo, useReducer, useRef, useState } from 'react';

import { CanvasApi, CanvasApiError } from './api';
import { ConflictDialog } from './components/ConflictDialog';
import { ProjectBrowser } from './components/ProjectBrowser';
import { CanvasWorkspace } from './editor/CanvasWorkspace';
import { createAutosaver, type Autosaver } from './state/autosave';
import { canvasReducer, initialCanvasState } from './state/canvasReducer';
import type {
  CanvasBootstrap,
  CanvasDocument,
  CanvasNode,
  CanvasRecord,
  ModelDefinition,
} from './types';

function documentOf(canvas: CanvasRecord): CanvasDocument {
  return {
    title: canvas.title,
    nodes: canvas.nodes,
    edges: canvas.edges,
    viewport: canvas.viewport,
  };
}

function sameGraph(left: CanvasRecord, right: CanvasRecord): boolean {
  return JSON.stringify(documentOf(left)) === JSON.stringify(documentOf(right));
}

interface ConflictState {
  latest: CanvasRecord;
  local: CanvasRecord;
}

export function App() {
  const [bootstrap, setBootstrap] = useState<CanvasBootstrap | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [tasksOpen, setTasksOpen] = useState(false);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [saveLabel, setSaveLabel] = useState('正在装载');
  const [conflict, setConflict] = useState<ConflictState | null>(null);
  const [canvasState, dispatch] = useReducer(canvasReducer, initialCanvasState);
  const apiRef = useRef<CanvasApi | null>(null);
  const autosaverRef = useRef<Autosaver<CanvasRecord, CanvasRecord> | null>(null);
  const latestDraftRef = useRef<CanvasRecord | null>(null);
  const revisionRef = useRef(0);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const publicBootstrap = await CanvasApi.bootstrap();
        const api = new CanvasApi(publicBootstrap.session_token);
        const privateBootstrap = await api.bootstrapPrivate();
        if (!active) return;
        apiRef.current = api;
        setBootstrap(privateBootstrap);
        const first = privateBootstrap.canvases?.[0];
        if (first) {
          const canvas = await api.getCanvas(first.id);
          if (!active) return;
          revisionRef.current = canvas.revision;
          latestDraftRef.current = canvas;
          dispatch({ type: 'load', canvas });
          setSaveLabel('已保存');
        } else {
          setSaveLabel('没有画布');
        }
      } catch (error) {
        if (!active) return;
        setLoadError(error instanceof Error ? error.message : '无法读取本地画布数据');
        setSaveLabel('装载失败');
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    const api = apiRef.current;
    const currentId = canvasState.present?.id;
    if (!api || !currentId) return undefined;
    autosaverRef.current?.cancel();
    const autosaver = createAutosaver<CanvasRecord, CanvasRecord>(async (draft) => {
      setSaveLabel('正在保存');
      try {
        const saved = await api.saveCanvas(
          draft.id,
          revisionRef.current,
          documentOf(draft),
        );
        revisionRef.current = saved.revision;
        const latest = latestDraftRef.current;
        const clean = latest !== null && sameGraph(latest, draft);
        dispatch({ type: 'acknowledge-save', canvas: saved, clean });
        setBootstrap((value) => value ? {
          ...value,
          canvases: (value.canvases ?? []).map((item) =>
            item.id === saved.id ? { ...item, ...saved } : item),
        } : value);
        setSaveLabel(clean ? '已保存' : '有未保存更改');
        return saved;
      } catch (error) {
        setSaveLabel('保存失败');
        if (error instanceof CanvasApiError &&
            error.code === 'canvas_conflict' && error.latest) {
          setConflict({ latest: error.latest, local: latestDraftRef.current ?? draft });
        }
        throw error;
      }
    }, 500);
    autosaverRef.current = autosaver;
    return () => autosaver.cancel();
  }, [canvasState.present?.id]);

  useEffect(() => {
    latestDraftRef.current = canvasState.present;
    if (canvasState.dirty && canvasState.present) {
      setSaveLabel('有未保存更改');
      autosaverRef.current?.schedule(canvasState.present);
    }
  }, [canvasState.present, canvasState.dirty]);

  useEffect(() => {
    if (!canvasState.dirty) return undefined;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [canvasState.dirty]);

  const counts = useMemo(() => ({
    projects: bootstrap?.projects?.length ?? 0,
    canvases: bootstrap?.canvases?.length ?? 0,
    jobs: bootstrap?.jobs?.length ?? 0,
  }), [bootstrap]);

  async function selectCanvas(canvasId: string) {
    const api = apiRef.current;
    if (!api || canvasState.present?.id === canvasId) return;
    try {
      await autosaverRef.current?.flush();
    } catch {
      return;
    }
    setBusy(true);
    try {
      const canvas = await api.getCanvas(canvasId);
      revisionRef.current = canvas.revision;
      latestDraftRef.current = canvas;
      dispatch({ type: 'load', canvas });
      setSelectedNodeId(null);
      setSaveLabel('已保存');
    } finally {
      setBusy(false);
    }
  }

  function updateBootstrapCanvas(canvas: CanvasRecord, mode: 'add' | 'remove' = 'add') {
    setBootstrap((value) => {
      if (!value) return value;
      const existing = value.canvases ?? [];
      return {
        ...value,
        canvases: mode === 'remove'
          ? existing.filter((item) => item.id !== canvas.id)
          : [canvas, ...existing.filter((item) => item.id !== canvas.id)],
      };
    });
  }

  async function createProject(name: string) {
    const api = apiRef.current;
    if (!api) return;
    setBusy(true);
    try {
      const project = await api.createProject(name);
      setBootstrap((value) => value ? {
        ...value, projects: [...(value.projects ?? []), project],
      } : value);
    } finally {
      setBusy(false);
    }
  }

  async function renameProject(projectId: string, name: string) {
    const api = apiRef.current;
    if (!api) return;
    const project = await api.renameProject(projectId, name);
    setBootstrap((value) => value ? {
      ...value,
      projects: (value.projects ?? []).map((item) =>
        item.id === project.id ? project : item),
    } : value);
  }

  async function createCanvas(projectId: string, title: string) {
    const api = apiRef.current;
    if (!api) return;
    setBusy(true);
    try {
      const canvas = await api.createCanvas(projectId, title);
      updateBootstrapCanvas(canvas);
      revisionRef.current = canvas.revision;
      latestDraftRef.current = canvas;
      dispatch({ type: 'load', canvas });
      setSaveLabel('已保存');
    } finally {
      setBusy(false);
    }
  }

  async function duplicateCanvas(canvasId: string) {
    const api = apiRef.current;
    if (!api) return;
    const canvas = await api.duplicateCanvas(canvasId);
    updateBootstrapCanvas(canvas);
  }

  async function trashCanvas(canvasId: string) {
    const api = apiRef.current;
    const canvas = bootstrap?.canvases?.find((item) => item.id === canvasId);
    if (!api || !canvas) return;
    if (canvasState.present?.id === canvasId) {
      try {
        await autosaverRef.current?.flush();
      } catch {
        return;
      }
    }
    await api.trashCanvas(canvasId);
    updateBootstrapCanvas(canvas, 'remove');
    if (canvasState.present?.id === canvasId) {
      const next = bootstrap?.canvases?.find((item) => item.id !== canvasId);
      if (next) {
        await selectCanvas(next.id);
      } else {
        autosaverRef.current?.cancel();
        latestDraftRef.current = null;
        revisionRef.current = 0;
        dispatch({ type: 'clear' });
        setSelectedNodeId(null);
        setSaveLabel('没有画布');
      }
    }
  }

  function addPrompt() {
    if (!canvasState.present) return;
    dispatch({
      type: 'add-node',
      node: {
        id: `prompt-${crypto.randomUUID()}`,
        type: 'prompt',
        position: { x: 100, y: 120 },
        data: { text: '' },
      },
    });
  }

  function addGeneration() {
    if (!canvasState.present) return;
    const model = bootstrap?.models[0];
    if (!model) return;
    dispatch({
      type: 'add-node',
      node: {
        id: `generation-${crypto.randomUUID()}`,
        type: 'video_generation',
        position: { x: 460, y: 120 },
        data: {
          model_id: model.id,
          parameters: Object.fromEntries(
            model.parameters.map((parameter) => [parameter.name, parameter.default])),
        },
      },
    });
  }

  const selectedNode = canvasState.present?.nodes.find(
    (node) => node.id === selectedNodeId) ?? null;

  async function saveConflictCopy() {
    const api = apiRef.current;
    if (!api || !conflict) return;
    setBusy(true);
    try {
      const duplicated = await api.duplicateCanvas(
        conflict.latest.id, `${conflict.local.title}（冲突副本）`);
      const saved = await api.saveCanvas(
        duplicated.id, 0, {
          ...documentOf(conflict.local),
          title: duplicated.title,
        });
      updateBootstrapCanvas(saved);
      revisionRef.current = saved.revision;
      latestDraftRef.current = saved;
      dispatch({ type: 'load', canvas: saved });
      setConflict(null);
      setSaveLabel('已保存');
    } finally {
      setBusy(false);
    }
  }

  function refreshConflict() {
    if (!conflict) return;
    if (!window.confirm('刷新后会放弃当前本地草稿，继续吗？')) return;
    revisionRef.current = conflict.latest.revision;
    latestDraftRef.current = conflict.latest;
    dispatch({ type: 'load', canvas: conflict.latest });
    setConflict(null);
    setSaveLabel('已保存');
  }

  return (
    <div className="canvas-app">
      <header className="canvas-header">
        <a className="brand" href="/" aria-label="VidFast 快速生成">
          <span className="brand-mark" aria-hidden="true">VF</span>
          <span>视频工作台</span>
        </a>
        <nav className="workspace-tabs" aria-label="工作区">
          <a href="/">快速生成</a>
          <a href="/canvas/" aria-current="page">画布</a>
        </nav>
        <span className={`save-indicator ${canvasState.dirty ? 'dirty' : ''}`} role="status">
          <i aria-hidden="true" /> {saveLabel}
        </span>
        <button className="task-drawer-button" type="button" aria-expanded={tasksOpen} onClick={() => setTasksOpen((open) => !open)}>
          任务 <strong>{counts.jobs}</strong>
        </button>
      </header>

      {loadError ? (
        <main className="fatal-canvas-message" role="alert">
          <strong>画布无法打开</strong><p>{loadError}</p>
          <button type="button" onClick={() => window.location.reload()}>重新载入</button>
        </main>
      ) : (
        <main className="canvas-shell">
          <ProjectBrowser
            projects={bootstrap?.projects ?? []}
            canvases={bootstrap?.canvases ?? []}
            selectedCanvasId={canvasState.present?.id ?? null}
            busy={busy}
            onCreateProject={createProject}
            onRenameProject={renameProject}
            onCreateCanvas={createCanvas}
            onSelectCanvas={selectCanvas}
            onDuplicateCanvas={duplicateCanvas}
            onTrashCanvas={trashCanvas}
          />

          <section className="canvas-stage" aria-label="节点画布">
            {canvasState.present ? (
              <CanvasWorkspace
                canvas={canvasState.present}
                onChange={(canvas, options) => {
                  latestDraftRef.current = canvas;
                  dispatch({ type: 'replace-graph', canvas, ...options });
                }}
                onSelectNode={setSelectedNodeId}
                onUndo={() => dispatch({ type: 'undo' })}
                onRedo={() => dispatch({ type: 'redo' })}
                canUndo={canvasState.past.length > 0}
                canRedo={canvasState.future.length > 0}
                onAddPrompt={addPrompt}
                onAddGeneration={addGeneration}
              />
            ) : (
              <div className="canvas-surface">
                <div className="canvas-message empty">
                  <span className="splice-sample" aria-hidden="true" />
                  <strong>{bootstrap ? '创建第一张画布' : '正在装载画布'}</strong>
                  <p>画布中的连线只表达输入关系，不会自动产生付费任务。</p>
                </div>
              </div>
            )}
          </section>

          <aside className="inspector-rail" aria-label="节点检查器">
            <span className="inspector-kicker">检查器</span>
            {selectedNode ? (
              <NodeSummary
                node={selectedNode}
                models={bootstrap?.models ?? []}
                onUpdate={(data) => dispatch({
                  type: 'update-node-data', nodeId: selectedNode.id, data,
                })}
                onCopy={() => dispatch({
                  type: 'copy-node', nodeId: selectedNode.id,
                  newNodeId: `${selectedNode.type}-${crypto.randomUUID()}`,
                })}
                onDelete={() => {
                  dispatch({ type: 'delete-node', nodeId: selectedNode.id });
                  setSelectedNodeId(null);
                }}
              />
            ) : (
              <><h2>尚未选择节点</h2><p>选中节点后，在这里编辑内容或查看运行状态。</p></>
            )}
          </aside>
        </main>
      )}

      <aside className={`task-drawer ${tasksOpen ? 'open' : ''}`} aria-hidden={!tasksOpen}>
        <div><strong>全局任务</strong><span>{counts.jobs} 条本地记录</span></div>
        <button type="button" onClick={() => setTasksOpen(false)}>关闭</button>
      </aside>
      {conflict && (
        <ConflictDialog
          latest={conflict.latest}
          busy={busy}
          onRefreshRemote={refreshConflict}
          onSaveCopy={() => void saveConflictCopy()}
        />
      )}
    </div>
  );
}

interface NodeSummaryProps {
  node: CanvasNode;
  models: ModelDefinition[];
  onUpdate: (data: Record<string, unknown>) => void;
  onCopy: () => void;
  onDelete: () => void;
}

function NodeSummary({ node, models, onUpdate, onCopy, onDelete }: NodeSummaryProps) {
  const label = node.type === 'video_generation'
    ? '视频生成'
    : node.type === 'prompt' ? '提示词' : node.type === 'asset' ? '素材' : '结果';
  return (
    <div className="node-summary">
      <h2>{label}</h2>
      <code>{node.id}</code>
      {node.type === 'prompt' && (
        <label>镜头描述<textarea value={node.data.text} onChange={(event) => onUpdate({ text: event.target.value })} rows={8} /></label>
      )}
      {node.type === 'video_generation' && (
        <label>模型<select value={node.data.model_id} onChange={(event) => onUpdate({ model_id: event.target.value })}>
          {models.map((model) => <option key={model.id} value={model.id}>{model.label}</option>)}
        </select></label>
      )}
      {node.type === 'asset' && <p>{node.data.display_name ?? node.data.asset_id}</p>}
      {node.type === 'result' && <p>运行 {node.data.run_id}<br />任务 {node.data.task_id}</p>}
      <div className="inspector-actions">
        {node.type !== 'result' && <button type="button" onClick={onCopy}>创建副本</button>}
        <button className="danger" type="button" onClick={onDelete}>删除节点</button>
      </div>
    </div>
  );
}
