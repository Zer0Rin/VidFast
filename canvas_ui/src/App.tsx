import {
  useEffect, useMemo, useReducer, useRef, useState, type ComponentType,
} from 'react';

import { CanvasApi, CanvasApiError } from './api';
import { ConfirmRunDialog } from './components/ConfirmRunDialog';
import { CodexHandoff } from './components/CodexHandoff';
import { ConflictDialog } from './components/ConflictDialog';
import { NodeInspector } from './components/NodeInspector';
import { NativeLLMPanel } from './components/NativeLLMPanel';
import { ProjectBrowser } from './components/ProjectBrowser';
import { ProjectHome } from './components/ProjectHome';
import { RecycleBin } from './components/RecycleBin';
import { TaskDrawer } from './components/TaskDrawer';
import {
  CanvasWorkspace, type CanvasWorkspaceProps,
} from './editor/CanvasWorkspace';
import { SmartCanvas } from './editor/SmartCanvas';
import { createAutosaver, type Autosaver } from './state/autosave';
import { canvasReducer, initialCanvasState } from './state/canvasReducer';
import {
  CanvasRunController,
  RunControllerError,
  type RunConfirmation,
} from './state/runController';
import type {
  CanvasBootstrap,
  CanvasDocument,
  CanvasKind,
  CanvasRecord,
  AssetRecord,
  CodexRequest,
  CodexRequestMode,
  Project,
  PublicJob,
  Point,
  NodeType,
  NativeLLMProvider,
} from './types';

const EMPTY_LLM_PROVIDER: NativeLLMProvider = {
  name: '原生 LLM', base_url: '', models: [], default_model: '', configured: false,
};

function documentOf(canvas: CanvasRecord): CanvasDocument {
  return {
    title: canvas.title,
    composer: canvas.composer,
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

interface RecycleData {
  projects: Project[];
  canvases: CanvasRecord[];
  assets: AssetRecord[];
}

type AppLocation =
  | { page: 'projects' }
  | { page: 'project'; projectId: string }
  | { page: 'canvas'; projectId: string; canvasId: string };

export function App() {
  const [bootstrap, setBootstrap] = useState<CanvasBootstrap | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [tasksOpen, setTasksOpen] = useState(false);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedCanvasNodeIds, setSelectedCanvasNodeIds] = useState<string[]>([]);
  const [saveLabel, setSaveLabel] = useState('正在装载');
  const [conflict, setConflict] = useState<ConflictState | null>(null);
  const [runConfirmation, setRunConfirmation] = useState<RunConfirmation | null>(null);
  const [runSubmitting, setRunSubmitting] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [nativeLLMRunning, setNativeLLMRunning] = useState<string | null>(null);
  const [focusNodeId, setFocusNodeId] = useState<string | null>(null);
  const [location, setLocation] = useState<AppLocation>({ page: 'projects' });
  const [recycleOpen, setRecycleOpen] = useState(false);
  const [recycleData, setRecycleData] = useState<RecycleData>({
    projects: [], canvases: [], assets: [],
  });
  const [canvasState, dispatch] = useReducer(canvasReducer, initialCanvasState);
  const apiRef = useRef<CanvasApi | null>(null);
  const runControllerRef = useRef<CanvasRunController | null>(null);
  const autosaverRef = useRef<Autosaver<CanvasRecord, CanvasRecord> | null>(null);
  const latestDraftRef = useRef<CanvasRecord | null>(null);
  const revisionRef = useRef(0);
  const dirtyRef = useRef(false);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const publicBootstrap = await CanvasApi.bootstrap();
        const api = new CanvasApi(publicBootstrap.session_token);
        const privateBootstrap = await api.bootstrapPrivate();
        if (!active) return;
        apiRef.current = api;
        runControllerRef.current = new CanvasRunController(api, () => {
          const draft = latestDraftRef.current;
          return draft ? JSON.stringify(documentOf(draft)) : '';
        });
        setBootstrap(privateBootstrap);
        const canvases = privateBootstrap.canvases ?? [];
        const projects = privateBootstrap.projects ?? [];
        const rememberedCanvasId = localStorage.getItem('vidfast:last-canvas');
        const rememberedCanvas = canvases.find(
          (canvas) => canvas.id === rememberedCanvasId);
        const rememberedProjectId = localStorage.getItem('vidfast:last-project');
        const rememberedProject = projects.find(
          (project) => project.id === rememberedProjectId);
        if (rememberedCanvas) {
          const canvas = await api.getCanvas(rememberedCanvas.id);
          if (!active) return;
          revisionRef.current = canvas.revision;
          latestDraftRef.current = canvas;
          dispatch({ type: 'load', canvas });
          setLocation({
            page: 'canvas', projectId: canvas.project_id, canvasId: canvas.id,
          });
          setSaveLabel('已保存');
        } else if (rememberedProject) {
          setLocation({ page: 'project', projectId: rememberedProject.id });
          setSaveLabel('项目主页');
        } else {
          setLocation({ page: 'projects' });
          setSaveLabel('项目');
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
    dirtyRef.current = canvasState.dirty;
    if (canvasState.dirty && canvasState.present) {
      setSaveLabel('有未保存更改');
      autosaverRef.current?.schedule(canvasState.present);
    }
  }, [canvasState.present, canvasState.dirty]);

  const hasActiveJobs = (bootstrap?.jobs ?? []).some((job) =>
    ['queued', 'submitting', 'running', 'downloading'].includes(job.status ?? '')) ||
    (bootstrap?.codex_requests ?? []).some((request) =>
      ['waiting_codex', 'claimed'].includes(request.status));

  useEffect(() => {
    if (!bootstrap?.session_token) return undefined;
    let cancelled = false;
    let timer: number | undefined;
    async function poll() {
      const api = apiRef.current;
      if (!api) return;
      let delay = 15_000;
      try {
        const [jobs, requests, unattached] = await Promise.all([
          api.listJobs(), api.listCodexRequests(), api.listUnattachedResults(),
        ]);
        if (cancelled) return;
        setBootstrap((value) => value ? {
          ...value, jobs, codex_requests: requests, codex_unattached: unattached,
        } : value);
        if (jobs.some((job) => ['queued', 'submitting', 'running', 'downloading'].includes(
          job.status ?? '')) || requests.some((request) =>
          ['waiting_codex', 'claimed'].includes(request.status))) {
          delay = 2_500;
        }
        const canvasId = latestDraftRef.current?.id;
        if (canvasId && !dirtyRef.current) {
          await reconcileResults(canvasId);
          const fresh = await api.getCanvas(canvasId);
          if (fresh.revision > revisionRef.current && !dirtyRef.current) {
            revisionRef.current = fresh.revision;
            latestDraftRef.current = fresh;
            dispatch({ type: 'load', canvas: fresh });
            updateBootstrapCanvas(fresh);
            setSaveLabel('已保存');
          }
        }
      } catch (error) {
        if (!cancelled) {
          setRunError(error instanceof Error ? error.message : '任务状态读取失败');
        }
      } finally {
        if (!cancelled) timer = window.setTimeout(() => void poll(), delay);
      }
    }
    void poll();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [bootstrap?.session_token, hasActiveJobs]);

  useEffect(() => {
    if (!canvasState.dirty) return undefined;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [canvasState.dirty]);

  const counts = useMemo(() => ({
    projects: bootstrap?.projects?.length ?? 0,
    canvases: bootstrap?.canvases?.length ?? 0,
    jobs: (bootstrap?.jobs?.length ?? 0) + (bootstrap?.codex_requests?.length ?? 0),
  }), [bootstrap]);

  const runStatusByNode = useMemo(() => {
    const statuses: Record<string, string> = {};
    const canvasId = canvasState.present?.id;
    for (const job of bootstrap?.jobs ?? []) {
      if (job.source === 'canvas' && job.canvas_id === canvasId && job.node_id &&
          statuses[job.node_id] === undefined) {
        statuses[job.node_id] = job.status ?? 'unknown';
      }
    }
    if (nativeLLMRunning && nativeLLMRunning !== 'composer') {
      statuses[nativeLLMRunning] = 'running';
    }
    return statuses;
  }, [bootstrap?.jobs, canvasState.present?.id, nativeLLMRunning]);

  async function refreshJobs() {
    const api = apiRef.current;
    if (!api) return [];
    const jobs = await api.listJobs();
    setBootstrap((value) => value ? { ...value, jobs } : value);
    return jobs;
  }

  async function createCodexRequest(
    mode: CodexRequestMode,
    nodeIds: string[],
  ) {
    const api = apiRef.current;
    const canvas = latestDraftRef.current;
    if (!api || !canvas) throw new Error('画布服务尚未就绪');
    await autosaverRef.current?.flush();
    const request = await api.createCodexRequest({
      canvas_id: canvas.id,
      node_ids: nodeIds,
      mode,
      base_revision: revisionRef.current,
    });
    setBootstrap((value) => value ? {
      ...value,
      codex_requests: [request, ...(value.codex_requests ?? []).filter(
        (item) => item.run_id !== request.run_id)],
    } : value);
    return request;
  }

  async function cancelCodexRequest(request: CodexRequest) {
    const api = apiRef.current;
    if (!api) return;
    const cancelled = await api.cancelCodexRequest(
      request.canvas_id, request.run_id);
    setBootstrap((value) => value ? {
      ...value,
      codex_requests: (value.codex_requests ?? []).map((item) =>
        item.run_id === cancelled.run_id ? cancelled : item),
    } : value);
  }

  async function reconcileResults(canvasId: string) {
    const controller = runControllerRef.current;
    if (!controller || latestDraftRef.current?.id !== canvasId) return;
    try {
      const saved = await controller.reconcile(canvasId, revisionRef.current);
      if (!saved || latestDraftRef.current?.id !== canvasId) return;
      if (dirtyRef.current) {
        const local = latestDraftRef.current;
        if (local) setConflict({ latest: saved, local });
        return;
      }
      revisionRef.current = saved.revision;
      latestDraftRef.current = saved;
      dispatch({ type: 'load', canvas: saved });
      updateBootstrapCanvas(saved);
      setSaveLabel('已保存');
    } catch (error) {
      if (error instanceof CanvasApiError &&
          error.code === 'canvas_conflict' && error.latest) {
        const local = latestDraftRef.current;
        if (local) setConflict({ latest: error.latest, local });
        return;
      }
      throw error;
    }
  }

  async function startRun(nodeId: string) {
    const controller = runControllerRef.current;
    const canvas = latestDraftRef.current;
    if (!controller || !canvas) return;
    setRunError(null);
    try {
      await autosaverRef.current?.flush();
      const confirmation = await controller.prepare(canvas.id, nodeId);
      setRunConfirmation(confirmation);
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '运行预检失败');
    }
  }

  async function runNativeLLM(nodeId?: string) {
    const api = apiRef.current;
    const canvas = latestDraftRef.current;
    if (!api || !canvas) throw new Error('画布服务尚未就绪');
    const runningKey = nodeId ?? 'composer';
    if (nativeLLMRunning) throw new Error('已有原生 LLM 正在运行');
    setNativeLLMRunning(runningKey);
    setRunError(null);
    try {
      await autosaverRef.current?.flush();
      const current = latestDraftRef.current;
      if (!current) throw new Error('画布服务尚未就绪');
      const result = await api.runNativeLLM(current.id, nodeId);
      revisionRef.current = result.canvas.revision;
      latestDraftRef.current = result.canvas;
      dispatch({ type: 'load', canvas: result.canvas });
      updateBootstrapCanvas(result.canvas);
      setSaveLabel('已保存');
    } catch (error) {
      const message = error instanceof Error ? error.message : '原生 LLM 运行失败';
      setRunError(message);
      throw error;
    } finally {
      setNativeLLMRunning(null);
    }
  }

  async function confirmRun() {
    const controller = runControllerRef.current;
    const confirmation = runConfirmation;
    if (!controller || !confirmation || runSubmitting) return;
    setRunSubmitting(true);
    setRunError(null);
    try {
      await controller.confirm(confirmation);
      setRunConfirmation(null);
      await refreshJobs();
    } catch (error) {
      setRunConfirmation(null);
      if (error instanceof RunControllerError &&
          error.code === 'confirmation_expired') {
        await startRun(confirmation.prepared.snapshot.node_id);
      } else {
        setRunError(error instanceof Error ? error.message : '付费任务提交失败');
      }
    } finally {
      setRunSubmitting(false);
    }
  }

  function cancelRun() {
    if (runConfirmation) runControllerRef.current?.cancel(runConfirmation);
    setRunConfirmation(null);
    setRunError(null);
  }

  async function refreshTask(jobId: string) {
    const api = apiRef.current;
    if (!api) return;
    try {
      await api.refreshJob(jobId);
      await refreshJobs();
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '任务刷新失败');
    }
  }

  async function deleteTask(jobId: string) {
    const api = apiRef.current;
    if (!api || !window.confirm('删除这条本地任务记录？已下载的视频文件不会被删除。')) return;
    try {
      await api.deleteJob(jobId);
      await refreshJobs();
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '任务记录删除失败');
    }
  }

  async function goToCanvasTask(job: PublicJob) {
    if (!job.canvas_id || !job.node_id) return;
    await selectCanvas(job.canvas_id);
    setSelectedNodeId(job.node_id);
    setSelectedCanvasNodeIds([job.node_id]);
    setFocusNodeId(job.node_id);
    setTasksOpen(false);
  }

  async function flushDraft(): Promise<boolean> {
    try {
      await autosaverRef.current?.flush();
      return true;
    } catch {
      return false;
    }
  }

  async function showProjects() {
    if (!await flushDraft()) return;
    setLocation({ page: 'projects' });
    setSelectedNodeId(null);
    setSelectedCanvasNodeIds([]);
    setSaveLabel('项目');
  }

  async function openProject(projectId: string) {
    if (!await flushDraft()) return;
    const project = bootstrap?.projects?.find((item) => item.id === projectId);
    if (!project) return;
    localStorage.setItem('vidfast:last-project', projectId);
    localStorage.removeItem('vidfast:last-canvas');
    setLocation({ page: 'project', projectId });
    setSelectedNodeId(null);
    setSelectedCanvasNodeIds([]);
    setSaveLabel('项目主页');
  }

  async function selectCanvas(canvasId: string) {
    const api = apiRef.current;
    if (!api) return;
    if (canvasState.present?.id === canvasId) {
      const canvas = canvasState.present;
      localStorage.setItem('vidfast:last-project', canvas.project_id);
      localStorage.setItem('vidfast:last-canvas', canvas.id);
      setLocation({
        page: 'canvas', projectId: canvas.project_id, canvasId: canvas.id,
      });
      return;
    }
    if (!await flushDraft()) return;
    setBusy(true);
    try {
      const canvas = await api.getCanvas(canvasId);
      revisionRef.current = canvas.revision;
      latestDraftRef.current = canvas;
      dispatch({ type: 'load', canvas });
      setSelectedNodeId(null);
      setSelectedCanvasNodeIds([]);
      localStorage.setItem('vidfast:last-project', canvas.project_id);
      localStorage.setItem('vidfast:last-canvas', canvas.id);
      setLocation({
        page: 'canvas', projectId: canvas.project_id, canvasId: canvas.id,
      });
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
      localStorage.setItem('vidfast:last-project', project.id);
      localStorage.removeItem('vidfast:last-canvas');
      setLocation({ page: 'project', projectId: project.id });
      setSaveLabel('项目主页');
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

  async function trashProject(projectId: string) {
    const api = apiRef.current;
    if (!api || !window.confirm('把这个空项目移入回收站？')) return;
    try {
      await api.trashProject(projectId);
      setBootstrap((value) => value ? {
        ...value,
        projects: (value.projects ?? []).filter((item) => item.id !== projectId),
      } : value);
      localStorage.removeItem('vidfast:last-project');
      localStorage.removeItem('vidfast:last-canvas');
      setLocation({ page: 'projects' });
      setSaveLabel('项目');
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '项目无法移入回收站');
    }
  }

  async function createCanvas(
    projectId: string,
    kind: CanvasKind,
    title: string,
  ) {
    const api = apiRef.current;
    if (!api) return;
    setBusy(true);
    try {
      const canvas = await api.createCanvas(projectId, title, kind);
      updateBootstrapCanvas(canvas);
      revisionRef.current = canvas.revision;
      latestDraftRef.current = canvas;
      dispatch({ type: 'load', canvas });
      localStorage.setItem('vidfast:last-project', canvas.project_id);
      localStorage.setItem('vidfast:last-canvas', canvas.id);
      setLocation({
        page: 'canvas', projectId: canvas.project_id, canvasId: canvas.id,
      });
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

  async function renameCanvas(canvasId: string, title: string) {
    const api = apiRef.current;
    const canvas = bootstrap?.canvases?.find((item) => item.id === canvasId);
    if (!api || !canvas) return;
    try {
      updateBootstrapCanvas(await api.renameCanvas(canvasId, canvas.revision, title));
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '画布重命名失败');
    }
  }

  async function moveCanvas(canvasId: string, projectId: string) {
    const api = apiRef.current;
    const canvas = bootstrap?.canvases?.find((item) => item.id === canvasId);
    if (!api || !canvas) return;
    try {
      updateBootstrapCanvas(await api.moveCanvas(
        canvasId, canvas.revision, projectId));
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '画布移动失败');
    }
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
      autosaverRef.current?.cancel();
      latestDraftRef.current = null;
      revisionRef.current = 0;
      dispatch({ type: 'clear' });
      setSelectedNodeId(null);
      setSelectedCanvasNodeIds([]);
      localStorage.removeItem('vidfast:last-canvas');
      setLocation({ page: 'project', projectId: canvas.project_id });
      setSaveLabel('项目主页');
    }
  }

  function updateBootstrapAsset(asset: AssetRecord, mode: 'add' | 'remove' = 'add') {
    setBootstrap((value) => {
      if (!value) return value;
      const existing = value.assets ?? [];
      return {
        ...value,
        assets: mode === 'remove'
          ? existing.filter((item) => item.id !== asset.id)
          : [asset, ...existing.filter((item) => item.id !== asset.id)],
      };
    });
  }

  async function uploadProjectAsset(projectId: string, file: File) {
    const api = apiRef.current;
    if (!api) return;
    setBusy(true);
    try {
      updateBootstrapAsset(await api.uploadAsset(projectId, file));
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '素材导入失败');
    } finally {
      setBusy(false);
    }
  }

  async function renameAsset(assetId: string, name: string) {
    const api = apiRef.current;
    if (!api) return;
    try {
      updateBootstrapAsset(await api.renameAsset(assetId, name));
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '素材重命名失败');
    }
  }

  async function moveAsset(assetId: string, projectId: string) {
    const api = apiRef.current;
    if (!api) return;
    try {
      updateBootstrapAsset(await api.moveAsset(assetId, projectId));
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '素材移动失败');
    }
  }

  async function trashAsset(assetId: string) {
    const api = apiRef.current;
    const asset = bootstrap?.assets?.find((item) => item.id === assetId);
    if (!api || !asset) return;
    try {
      await api.trashAsset(assetId);
      updateBootstrapAsset(asset, 'remove');
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '素材无法移入回收站');
    }
  }

  async function openRecycleBin() {
    const api = apiRef.current;
    if (!api) return;
    try {
      const [projects, canvases, assets] = await Promise.all([
        api.listProjects(true), api.listCanvases(undefined, true),
        api.listAssets(undefined, true),
      ]);
      setRecycleData({ projects, canvases, assets });
      setRecycleOpen(true);
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '回收站读取失败');
    }
  }

  async function restoreProject(projectId: string) {
    const api = apiRef.current;
    if (!api) return;
    try {
      const project = await api.restoreProject(projectId);
      setBootstrap((value) => value ? {
        ...value,
        projects: [...(value.projects ?? []), project],
      } : value);
      setRecycleData((value) => ({
        ...value, projects: value.projects.filter((item) => item.id !== projectId),
      }));
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '项目恢复失败');
    }
  }

  async function restoreCanvas(canvasId: string) {
    const api = apiRef.current;
    if (!api) return;
    try {
      const canvas = await api.restoreCanvas(canvasId);
      updateBootstrapCanvas(canvas);
      setRecycleData((value) => ({
        ...value, canvases: value.canvases.filter((item) => item.id !== canvasId),
      }));
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '画布恢复失败');
    }
  }

  async function restoreAsset(assetId: string) {
    const api = apiRef.current;
    if (!api) return;
    try {
      const asset = await api.restoreAsset(assetId);
      updateBootstrapAsset(asset);
      setRecycleData((value) => ({
        ...value, assets: value.assets.filter((item) => item.id !== assetId),
      }));
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '素材恢复失败');
    }
  }

  async function purgeProject(projectId: string) {
    const api = apiRef.current;
    if (!api) return;
    try {
      await api.purgeProject(projectId);
      setRecycleData((value) => ({
        ...value, projects: value.projects.filter((item) => item.id !== projectId),
      }));
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '项目永久删除失败');
    }
  }

  async function purgeCanvas(canvasId: string) {
    const api = apiRef.current;
    if (!api) return;
    try {
      await api.purgeCanvas(canvasId);
      setRecycleData((value) => ({
        ...value, canvases: value.canvases.filter((item) => item.id !== canvasId),
      }));
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '画布永久删除失败');
    }
  }

  async function purgeAsset(assetId: string) {
    const api = apiRef.current;
    if (!api) return;
    try {
      await api.purgeAsset(assetId);
      setRecycleData((value) => ({
        ...value, assets: value.assets.filter((item) => item.id !== assetId),
      }));
    } catch (error) {
      setRunError(error instanceof Error ? error.message : '素材永久删除失败');
    }
  }

  function addNode(type: NodeType, position: Point) {
    if (!canvasState.present) return;
    const model = bootstrap?.models[0];
    if (type === 'video_generation' && !model) return;
    const data = type === 'prompt' ? { text: '' }
      : type === 'llm' ? { prompt: '', parameters: {} }
        : type === 'image_generation' ? { prompt: '', parameters: {} }
          : type === 'video_generation' ? {
            model_id: model!.id,
            parameters: Object.fromEntries(
              model!.parameters.map((parameter) => [parameter.name, parameter.default])),
          }
            : type === 'comfyui' ? { parameters: {} }
              : type === 'group' ? { label: '新分组', color: 'blue' }
                : type === 'loop' ? { iterations: 2, label: '有限循环' }
                  : null;
    if (data === null || type === 'asset' || type === 'result') return;
    dispatch({
      type: 'add-node',
      node: {
        id: `${type}-${crypto.randomUUID()}`,
        type,
        position,
        data,
      } as never,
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

  const selectedProjectId = location.page === 'projects'
    ? null
    : location.projectId;
  const activeProject = selectedProjectId === null
    ? null
    : (bootstrap?.projects ?? []).find(
      (project) => project.id === selectedProjectId) ?? null;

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
        <main className={location.page === 'canvas' ? 'canvas-shell' : 'project-shell'}>
          <ProjectBrowser
            projects={bootstrap?.projects ?? []}
            canvases={bootstrap?.canvases ?? []}
            selectedProjectId={selectedProjectId}
            busy={busy}
            onShowProjects={showProjects}
            onSelectProject={openProject}
            onCreateProject={createProject}
          />

          {location.page === 'canvas' ? <>
          <section className="canvas-stage" aria-label="节点画布">
            {canvasState.present ? (
              (() => {
                const Workspace = (canvasState.present.kind === 'smart'
                  ? SmartCanvas
                  : CanvasWorkspace) as ComponentType<
                    CanvasWorkspaceProps & { assets?: AssetRecord[] }>;
                return <Workspace
                canvas={canvasState.present}
                assets={bootstrap?.assets ?? []}
                onChange={(canvas, options) => {
                  latestDraftRef.current = canvas;
                  dispatch({ type: 'replace-graph', canvas, ...options });
                }}
                onSelectNode={(nodeId) => {
                  setSelectedNodeId(nodeId);
                  setFocusNodeId(null);
                }}
                onSelectNodes={(next) => setSelectedCanvasNodeIds((current) =>
                  current.length === next.length && current.every(
                    (id, index) => id === next[index]) ? current : next)}
                onUndo={() => dispatch({ type: 'undo' })}
                onRedo={() => dispatch({ type: 'redo' })}
                canUndo={canvasState.past.length > 0}
                canRedo={canvasState.future.length > 0}
                onDeleteSelection={(nodeIds, edgeIds) => {
                  dispatch({ type: 'delete-selection', nodeIds, edgeIds });
                  if (selectedNodeId && nodeIds.includes(selectedNodeId)) {
                    setSelectedNodeId(null);
                  }
                  setSelectedCanvasNodeIds((current) => current.filter(
                    (id) => !nodeIds.includes(id)));
                }}
                onAddNode={addNode}
                onDuplicateSelection={(ids, keepIncoming) => dispatch({
                  type: 'duplicate-selection', ids, keepIncoming,
                  offset: { x: 32, y: 32 },
                })}
                onAppendWorkflow={(document, offset) => dispatch({
                  type: 'append-workflow', document, offset,
                })}
                onAutoLayout={() => dispatch({ type: 'auto-layout' })}
                onImportAsset={async (projectId, file) => {
                  const api = apiRef.current;
                  if (!api) throw new Error('画布服务尚未就绪');
                  const asset = await api.uploadAsset(projectId, file);
                  setBootstrap((value) => value ? {
                    ...value,
                    assets: [asset, ...(value.assets ?? []).filter(
                      (item) => item.id !== asset.id)],
                  } : value);
                  return asset;
                }}
                onExportWorkflowPackage={(projectId, workflow) => {
                  const api = apiRef.current;
                  if (!api) return Promise.reject(new Error('画布服务尚未就绪'));
                  return api.exportWorkflowPackage(projectId, workflow);
                }}
                onImportWorkflowPackage={async (projectId, file) => {
                  const api = apiRef.current;
                  if (!api) throw new Error('画布服务尚未就绪');
                  return api.importWorkflowPackage(projectId, file);
                }}
                llmProvider={bootstrap?.llm_provider ?? EMPTY_LLM_PROVIDER}
                onRunSmartLLM={() => runNativeLLM()}
                onRunGeneration={(nodeId) => {
                  const node = latestDraftRef.current?.nodes.find(
                    (item) => item.id === nodeId);
                  if (node?.type === 'llm') {
                    void runNativeLLM(nodeId).catch(() => undefined);
                  } else {
                    void startRun(nodeId);
                  }
                }}
                runStatusByNode={runStatusByNode}
                focusNodeId={focusNodeId}
              />;
              })()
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
            <NativeLLMPanel
              provider={bootstrap?.llm_provider ?? EMPTY_LLM_PROVIDER}
              onSave={async (config) => {
                const api = apiRef.current;
                if (!api) throw new Error('画布服务尚未就绪');
                const provider = await api.configureNativeLLM(config);
                setBootstrap((value) => value ? {
                  ...value, llm_provider: provider,
                } : value);
                return provider;
              }}
            />
            {canvasState.present && (
              <CodexHandoff
                canvas={canvasState.present}
                selectedNodeIds={selectedCanvasNodeIds}
                requests={(bootstrap?.codex_requests ?? []).filter(
                  (request) => request.canvas_id === canvasState.present?.id)}
                onCreate={createCodexRequest}
                onCancel={async (runId) => {
                  const request = (bootstrap?.codex_requests ?? []).find(
                    (item) => item.run_id === runId);
                  if (request) await cancelCodexRequest(request);
                }}
              />
            )}
            {selectedNode ? (
              <NodeInspector
                node={selectedNode}
                models={bootstrap?.models ?? []}
                comfyWorkflows={bootstrap?.comfyui_workflows ?? []}
                comfyBaseUrls={bootstrap?.comfyui_config?.base_urls ?? [
                  'http://127.0.0.1:8188',
                ]}
                llmProvider={bootstrap?.llm_provider ?? EMPTY_LLM_PROVIDER}
                onImportComfyWorkflow={async (file) => {
                  const api = apiRef.current;
                  if (!api) throw new Error('画布服务尚未就绪');
                  const workflow = await api.importComfyWorkflow(file);
                  setBootstrap((value) => value ? {
                    ...value,
                    comfyui_workflows: [workflow, ...(value.comfyui_workflows ?? [])
                      .filter((item) => item.id !== workflow.id)],
                  } : value);
                  return workflow;
                }}
                onConfigureComfyUI={async (baseUrls) => {
                  const api = apiRef.current;
                  if (!api) throw new Error('画布服务尚未就绪');
                  const config = await api.configureComfyUI(baseUrls);
                  setBootstrap((value) => value ? {
                    ...value, comfyui_config: config,
                  } : value);
                  return config.base_urls;
                }}
                onUpdateNodeData={(nodeId, data) => dispatch({
                  type: 'update-node-data', nodeId, data,
                })}
                onCopy={() => dispatch({
                  type: 'copy-node', nodeId: selectedNode.id,
                  newNodeId: `${selectedNode.type}-${crypto.randomUUID()}`,
                })}
                onDelete={() => {
                  dispatch({ type: 'delete-node', nodeId: selectedNode.id });
                  setSelectedNodeId(null);
                  setSelectedCanvasNodeIds((current) => current.filter(
                    (id) => id !== selectedNode.id));
                }}
              />
            ) : (
              <><h2>尚未选择节点</h2><p>选中节点后，在这里编辑内容或查看运行状态。</p></>
            )}
          </aside>
          </> : (
            <ProjectHome
              project={activeProject}
              projects={bootstrap?.projects ?? []}
              canvases={bootstrap?.canvases ?? []}
              jobs={bootstrap?.jobs ?? []}
              assets={bootstrap?.assets ?? []}
              busy={busy}
              onOpenProject={openProject}
              onCreateCanvas={async (kind, title) => {
                if (!activeProject) return;
                await createCanvas(activeProject.id, kind, title);
              }}
              onOpenCanvas={selectCanvas}
              onRenameProject={renameProject}
              onTrashProject={trashProject}
              onRenameCanvas={renameCanvas}
              onMoveCanvas={moveCanvas}
              onDuplicateCanvas={duplicateCanvas}
              onTrashCanvas={trashCanvas}
              onUploadAsset={async (file) => {
                if (!activeProject) return;
                await uploadProjectAsset(activeProject.id, file);
              }}
              onRenameAsset={renameAsset}
              onMoveAsset={moveAsset}
              onTrashAsset={trashAsset}
              onOpenRecycleBin={openRecycleBin}
            />
          )}
        </main>
      )}

      {runError && !runConfirmation && (
        <p className="run-error-toast" role="alert">
          {runError}<button type="button" onClick={() => setRunError(null)}>关闭</button>
        </p>
      )}
      <TaskDrawer
        open={tasksOpen}
        jobs={bootstrap?.jobs ?? []}
        codexRequests={bootstrap?.codex_requests ?? []}
        unattachedResults={bootstrap?.codex_unattached ?? []}
        onClose={() => setTasksOpen(false)}
        onRefresh={(jobId) => void refreshTask(jobId)}
        onDelete={(jobId) => void deleteTask(jobId)}
        onGoToCanvas={(job) => void goToCanvasTask(job)}
        onGoToCodexCanvas={(request) => {
          void selectCanvas(request.canvas_id);
          setTasksOpen(false);
        }}
        onCancelCodex={(request) => void cancelCodexRequest(request)}
      />
      <RecycleBin
        open={recycleOpen}
        projects={recycleData.projects}
        canvases={recycleData.canvases}
        assets={recycleData.assets}
        onClose={() => setRecycleOpen(false)}
        onRestoreProject={(id) => void restoreProject(id)}
        onPurgeProject={(id) => void purgeProject(id)}
        onRestoreCanvas={(id) => void restoreCanvas(id)}
        onPurgeCanvas={(id) => void purgeCanvas(id)}
        onRestoreAsset={(id) => void restoreAsset(id)}
        onPurgeAsset={(id) => void purgeAsset(id)}
      />
      {runConfirmation && (
        <ConfirmRunDialog
          confirmation={runConfirmation}
          submitting={runSubmitting}
          error={runError}
          onConfirm={() => void confirmRun()}
          onCancel={cancelRun}
        />
      )}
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
