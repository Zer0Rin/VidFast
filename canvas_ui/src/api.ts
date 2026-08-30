import type {
  AssetRecord,
  CanvasBootstrap,
  CanvasDocument,
  CanvasKind,
  CanvasPatchOperation,
  CanvasRecord,
  CodexDeliveryResult,
  CodexRequest,
  CodexRequestMode,
  ComfyWorkflowSummary,
  NativeLLMConfigInput,
  NativeLLMProvider,
  NativeLLMRunResult,
  PendingResult,
  PreparedRun,
  Project,
  PublicJob,
  ResultReconciliation,
  RunSnapshot,
  SubmitRunRequest,
} from './types';

interface ApiErrorPayload {
  error?: {
    code?: string;
    message?: string;
    latest?: CanvasRecord;
  };
}

export class CanvasApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly latest?: CanvasRecord;

  constructor(code: string, message: string, status: number, latest?: CanvasRecord) {
    super(message);
    this.name = 'CanvasApiError';
    this.code = code;
    this.status = status;
    if (latest !== undefined) {
      this.latest = latest;
    }
  }
}

async function parseResponse<T>(response: Response): Promise<T> {
  if (response.ok) {
    if (response.status === 204) {
      return undefined as T;
    }
    return await response.json() as T;
  }
  let payload: ApiErrorPayload = {};
  try {
    payload = await response.json() as ApiErrorPayload;
  } catch {
    // Keep the stable fallback below for malformed proxy responses.
  }
  throw new CanvasApiError(
    payload.error?.code ?? 'request_failed',
    payload.error?.message ?? `请求失败（${response.status}）`,
    response.status,
    payload.error?.latest,
  );
}

export class CanvasApi {
  readonly sessionToken: string;

  constructor(sessionToken: string) {
    this.sessionToken = sessionToken;
  }

  static async bootstrap(): Promise<CanvasBootstrap> {
    return parseResponse<CanvasBootstrap>(await fetch('/api/canvas/bootstrap'));
  }

  private async json<T>(
    path: string,
    method: 'GET' | 'POST' | 'PUT' | 'DELETE' = 'GET',
    body?: unknown,
  ): Promise<T> {
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      'X-VidFast-Session': this.sessionToken,
    };
    const init: RequestInit = { method, headers };
    if (body !== undefined) {
      init.body = JSON.stringify(body);
    }
    return parseResponse<T>(await fetch(path, init));
  }

  async bootstrapPrivate(): Promise<CanvasBootstrap> {
    return this.json<CanvasBootstrap>('/api/canvas/bootstrap');
  }

  async createProject(name: string): Promise<Project> {
    return this.json<Project>('/api/canvas/projects', 'POST', { name });
  }

  async listProjects(deleted = false): Promise<Project[]> {
    const query = deleted ? '?deleted=true' : '';
    const response = await this.json<{ projects: Project[] }>(
      `/api/canvas/projects${query}`);
    return response.projects;
  }

  async renameProject(projectId: string, name: string): Promise<Project> {
    return this.json<Project>(
      `/api/canvas/projects/${projectId}`, 'PUT', { name });
  }

  async trashProject(projectId: string): Promise<Project> {
    return this.json<Project>(`/api/canvas/projects/${projectId}/trash`, 'POST');
  }

  async restoreProject(projectId: string): Promise<Project> {
    return this.json<Project>(`/api/canvas/projects/${projectId}/restore`, 'POST');
  }

  async purgeProject(projectId: string): Promise<void> {
    return this.json<void>(`/api/canvas/projects/${projectId}`, 'DELETE');
  }

  async listCanvases(
    projectId?: string,
    deleted = false,
  ): Promise<CanvasRecord[]> {
    const parameters = new URLSearchParams();
    if (projectId) parameters.set('project_id', projectId);
    if (deleted) parameters.set('deleted', 'true');
    const query = parameters.size ? `?${parameters.toString()}` : '';
    const response = await this.json<{ canvases: CanvasRecord[] }>(
      `/api/canvas/canvases${query}`);
    return response.canvases;
  }

  async createCanvas(
    projectId: string,
    title: string,
    kind: CanvasKind = 'classic',
  ): Promise<CanvasRecord> {
    return this.json<CanvasRecord>('/api/canvas/canvases', 'POST', {
      project_id: projectId,
      title,
      kind,
    });
  }

  async getCanvas(canvasId: string): Promise<CanvasRecord> {
    return this.json<CanvasRecord>(`/api/canvas/canvases/${canvasId}`);
  }

  async renameCanvas(
    canvasId: string,
    baseRevision: number,
    title: string,
  ): Promise<CanvasRecord> {
    return this.json<CanvasRecord>(
      `/api/canvas/canvases/${canvasId}/rename`, 'POST',
      { base_revision: baseRevision, title },
    );
  }

  async moveCanvas(
    canvasId: string,
    baseRevision: number,
    projectId: string,
  ): Promise<CanvasRecord> {
    return this.json<CanvasRecord>(
      `/api/canvas/canvases/${canvasId}/move`, 'POST',
      { base_revision: baseRevision, project_id: projectId },
    );
  }

  async saveCanvas(
    canvasId: string,
    baseRevision: number,
    document: CanvasDocument,
  ): Promise<CanvasRecord> {
    return this.json<CanvasRecord>(
      `/api/canvas/canvases/${canvasId}`,
      'PUT',
      { base_revision: baseRevision, document },
    );
  }

  async patchCanvas(
    canvasId: string,
    baseRevision: number,
    operations: CanvasPatchOperation[],
    idempotencyKey: string,
  ): Promise<CanvasRecord> {
    return this.json<CanvasRecord>(
      `/api/canvas/canvases/${canvasId}/patch`, 'POST', {
        base_revision: baseRevision,
        operations,
        idempotency_key: idempotencyKey,
      });
  }

  async duplicateCanvas(canvasId: string, title?: string): Promise<CanvasRecord> {
    return this.json<CanvasRecord>(
      `/api/canvas/canvases/${canvasId}/duplicate`,
      'POST',
      title === undefined ? {} : { title },
    );
  }

  async trashCanvas(canvasId: string): Promise<CanvasRecord> {
    return this.json<CanvasRecord>(
      `/api/canvas/canvases/${canvasId}/trash`, 'POST');
  }

  async restoreCanvas(canvasId: string): Promise<CanvasRecord> {
    return this.json<CanvasRecord>(
      `/api/canvas/canvases/${canvasId}/restore`, 'POST');
  }

  async purgeCanvas(canvasId: string): Promise<void> {
    return this.json<void>(`/api/canvas/canvases/${canvasId}`, 'DELETE');
  }

  async listAssets(projectId?: string, deleted = false): Promise<AssetRecord[]> {
    const parameters = new URLSearchParams();
    if (projectId) parameters.set('project_id', projectId);
    if (deleted) parameters.set('deleted', 'true');
    const query = parameters.size ? `?${parameters.toString()}` : '';
    const response = await this.json<{ assets: AssetRecord[] }>(
      `/api/canvas/assets${query}`);
    return response.assets;
  }

  async uploadAsset(projectId: string, file: File): Promise<AssetRecord> {
    const form = new FormData();
    form.append('project_id', projectId);
    form.append('file', file);
    const response = await fetch('/api/canvas/assets', {
      method: 'POST',
      headers: { 'X-VidFast-Session': this.sessionToken },
      body: form,
    });
    return parseResponse<AssetRecord>(response);
  }

  assetContentUrl(assetId: string): string {
    return `/api/canvas/assets/${encodeURIComponent(assetId)}/content`;
  }

  async trashAsset(assetId: string): Promise<AssetRecord> {
    return this.json<AssetRecord>(`/api/canvas/assets/${assetId}/trash`, 'POST');
  }

  async renameAsset(assetId: string, displayName: string): Promise<AssetRecord> {
    return this.json<AssetRecord>(
      `/api/canvas/assets/${assetId}/rename`, 'POST',
      { display_name: displayName });
  }

  async moveAsset(assetId: string, projectId: string): Promise<AssetRecord> {
    return this.json<AssetRecord>(
      `/api/canvas/assets/${assetId}/move`, 'POST',
      { project_id: projectId });
  }

  async restoreAsset(assetId: string): Promise<AssetRecord> {
    return this.json<AssetRecord>(`/api/canvas/assets/${assetId}/restore`, 'POST');
  }

  async purgeAsset(assetId: string): Promise<void> {
    return this.json<void>(`/api/canvas/assets/${assetId}`, 'DELETE');
  }

  async listCodexRequests(canvasId?: string): Promise<CodexRequest[]> {
    const query = canvasId
      ? `?canvas_id=${encodeURIComponent(canvasId)}`
      : '';
    const response = await this.json<{ requests: CodexRequest[] }>(
      `/api/canvas/codex/requests${query}`);
    return response.requests;
  }

  async createCodexRequest(request: {
    canvas_id: string;
    node_ids: string[];
    mode: CodexRequestMode;
    base_revision: number;
  }): Promise<CodexRequest> {
    return this.json<CodexRequest>(
      '/api/canvas/codex/requests', 'POST', request);
  }

  async cancelCodexRequest(canvasId: string, runId: string): Promise<CodexRequest> {
    return this.json<CodexRequest>(
      `/api/canvas/codex/requests/${canvasId}/${runId}/cancel`, 'POST', {});
  }

  async listUnattachedResults(canvasId?: string): Promise<CodexDeliveryResult[]> {
    const query = canvasId
      ? `?canvas_id=${encodeURIComponent(canvasId)}`
      : '';
    const response = await this.json<{ results: CodexDeliveryResult[] }>(
      `/api/canvas/codex/unattached${query}`);
    return response.results;
  }

  async listComfyWorkflows(): Promise<ComfyWorkflowSummary[]> {
    const response = await this.json<{ workflows: ComfyWorkflowSummary[] }>(
      '/api/canvas/comfyui/workflows');
    return response.workflows;
  }

  async importComfyWorkflow(file: File): Promise<ComfyWorkflowSummary> {
    const parsed = JSON.parse(await file.text()) as Record<string, unknown>;
    let payload: Record<string, unknown> = parsed;
    if (parsed.schema_version !== 1) {
      const stem = file.name.replace(/\.json$/i, '');
      const normalized = stem.normalize('NFKD').replace(/[^A-Za-z0-9_-]+/g, '_')
        .replace(/^[_-]+|[_-]+$/g, '').slice(0, 100);
      payload = {
        id: normalized || `workflow_${Date.now()}`,
        name: stem.trim().slice(0, 80) || 'ComfyUI 工作流',
        prompt: parsed,
      };
    }
    return this.json<ComfyWorkflowSummary>(
      '/api/canvas/comfyui/workflows', 'POST', payload);
  }

  async configureComfyUI(baseUrls: string[]): Promise<{ base_urls: string[] }> {
    return this.json<{ base_urls: string[] }>(
      '/api/canvas/comfyui/config', 'PUT', { base_urls: baseUrls });
  }

  async configureNativeLLM(
    config: NativeLLMConfigInput,
  ): Promise<NativeLLMProvider> {
    return this.json<NativeLLMProvider>(
      '/api/canvas/llm/config', 'PUT', config);
  }

  async runNativeLLM(
    canvasId: string,
    nodeId?: string,
  ): Promise<NativeLLMRunResult> {
    return this.json<NativeLLMRunResult>(
      '/api/canvas/llm/run', 'POST', {
        canvas_id: canvasId,
        ...(nodeId === undefined ? {} : { node_id: nodeId }),
      });
  }

  async exportWorkflowPackage(
    projectId: string,
    workflow: Record<string, unknown>,
  ): Promise<Blob> {
    const response = await fetch('/api/canvas/workflows/export', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-VidFast-Session': this.sessionToken,
      },
      body: JSON.stringify({ project_id: projectId, workflow }),
    });
    if (!response.ok) await parseResponse<never>(response);
    return response.blob();
  }

  async importWorkflowPackage(
    projectId: string,
    file: File,
  ): Promise<CanvasDocument> {
    const form = new FormData();
    form.append('project_id', projectId);
    form.append('file', file);
    return parseResponse<CanvasDocument>(await fetch('/api/canvas/workflows/import', {
      method: 'POST',
      headers: { 'X-VidFast-Session': this.sessionToken },
      body: form,
    }));
  }

  async prepareRun(canvasId: string, nodeId: string): Promise<PreparedRun> {
    const wire = await this.json<Omit<PreparedRun, 'confirmation_token'> & {
      token: string;
    }>('/api/canvas/runs/prepare', 'POST', {
      canvas_id: canvasId,
      node_id: nodeId,
    });
    const { token, ...prepared } = wire;
    return { ...prepared, confirmation_token: token };
  }

  async submitRun(request: SubmitRunRequest): Promise<{
    job_id: string;
    run_id: string;
    status: 'queued';
  }> {
    return this.json('/api/canvas/runs/submit', 'POST', {
      token: request.confirmation_token,
      snapshot: request.snapshot,
    });
  }

  async pendingResults(canvasId: string): Promise<PendingResult[]> {
    const response = await this.json<{ results: PendingResult[] }>(
      `/api/canvas/canvases/${canvasId}/pending-results`);
    return response.results;
  }

  async addResult(
    canvasId: string,
    baseRevision: number,
    runId: string,
  ): Promise<ResultReconciliation> {
    return this.json<ResultReconciliation>(
      `/api/canvas/canvases/${canvasId}/results`,
      'POST',
      { base_revision: baseRevision, run_id: runId },
    );
  }

  async listJobs(): Promise<PublicJob[]> {
    const response = await this.json<{ jobs: PublicJob[] }>('/api/jobs');
    return response.jobs;
  }

  async refreshJob(jobId: string): Promise<PublicJob> {
    return this.json<PublicJob>(
      `/api/jobs/${encodeURIComponent(jobId)}/refresh`, 'POST');
  }

  async deleteJob(jobId: string): Promise<void> {
    return this.json<void>(`/api/jobs/${encodeURIComponent(jobId)}`, 'DELETE');
  }
}
