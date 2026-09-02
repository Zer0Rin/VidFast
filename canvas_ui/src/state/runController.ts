import { CanvasApiError } from '../api';
import type {
  CanvasRecord,
  PendingResult,
  PreparedRun,
  ResultReconciliation,
  SubmitRunRequest,
} from '../types';

interface RunApi {
  prepareRun(canvasId: string, nodeId: string): Promise<PreparedRun>;
  submitRun(request: SubmitRunRequest): Promise<{
    job_id: string;
    run_id: string;
    status: 'queued';
  }>;
  pendingResults(canvasId: string): Promise<PendingResult[]>;
  addResult(
    canvasId: string,
    baseRevision: number,
    runId: string,
  ): Promise<ResultReconciliation>;
}

export interface RunConfirmation {
  id: string;
  prepared: PreparedRun;
  fingerprint: string;
}

export class RunControllerError extends Error {
  readonly code: 'draft_changed' | 'confirmation_cancelled' | 'confirmation_expired';

  constructor(code: RunControllerError['code'], message: string) {
    super(message);
    this.name = 'RunControllerError';
    this.code = code;
  }
}

export class CanvasRunController {
  private readonly api: RunApi;
  private readonly fingerprint: () => string;
  private active: RunConfirmation | null = null;
  private submission: Promise<{
    job_id: string;
    run_id: string;
    status: 'queued';
  }> | null = null;
  private readonly reconciled = new Set<string>();

  constructor(api: RunApi, fingerprint: () => string) {
    this.api = api;
    this.fingerprint = fingerprint;
  }

  async prepare(canvasId: string, nodeId: string): Promise<RunConfirmation> {
    const prepared = await this.api.prepareRun(canvasId, nodeId);
    const confirmation = {
      id: crypto.randomUUID(),
      prepared,
      fingerprint: this.fingerprint(),
    };
    this.active = confirmation;
    this.submission = null;
    return confirmation;
  }

  isCurrent(confirmation: RunConfirmation): boolean {
    return this.active?.id === confirmation.id &&
      this.fingerprint() === confirmation.fingerprint;
  }

  cancel(confirmation: RunConfirmation) {
    if (this.active?.id === confirmation.id) {
      this.active = null;
      this.submission = null;
    }
  }

  confirm(confirmation: RunConfirmation) {
    if (this.active?.id !== confirmation.id) {
      return Promise.reject(new RunControllerError(
        'confirmation_cancelled', '这次确认已取消，请重新预检'));
    }
    if (this.fingerprint() !== confirmation.fingerprint) {
      this.active = null;
      return Promise.reject(new RunControllerError(
        'draft_changed', '画布已修改，请重新预检后再确认'));
    }
    if (this.submission) return this.submission;
    this.submission = this.api.submitRun({
      confirmation_token: confirmation.prepared.confirmation_token,
      snapshot: confirmation.prepared.snapshot,
    }).then((result) => {
      this.active = null;
      return result;
    }).catch((error: unknown) => {
      this.submission = null;
      if (error instanceof CanvasApiError &&
          error.status === 409 && error.code === 'confirmation_invalid') {
        this.active = null;
        throw new RunControllerError(
          'confirmation_expired', '确认已过期，正在重新预检');
      }
      throw error;
    });
    return this.submission;
  }

  async reconcile(canvasId: string, baseRevision: number): Promise<CanvasRecord | null> {
    const pending = await this.api.pendingResults(canvasId);
    let revision = baseRevision;
    let latest: CanvasRecord | null = null;
    for (const item of pending) {
      const key = `${canvasId}:${item.run_id}`;
      if (this.reconciled.has(key)) continue;
      this.reconciled.add(key);
      try {
        const result = await this.api.addResult(canvasId, revision, item.run_id);
        revision = result.canvas.revision;
        latest = result.canvas;
      } catch (error) {
        this.reconciled.delete(key);
        throw error;
      }
    }
    return latest;
  }
}
