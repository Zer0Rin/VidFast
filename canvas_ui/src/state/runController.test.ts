import { describe, expect, it, vi } from 'vitest';

import { CanvasApiError } from '../api';
import type { PreparedRun } from '../types';
import { CanvasRunController, RunControllerError } from './runController';

function prepared(): PreparedRun {
  return {
    confirmation_token: 'confirm-1',
    expires_at: 9999,
    snapshot: {
      schema_version: 1, canvas_id: 'c1', node_id: 'gen1', run_id: 'run1',
      canvas_revision: 2, model: 'seedance-2.0', prompt: '纸船漂流',
      parameters: { duration: 5 }, save_name: 'paper-boat', assets: [],
    },
    request: {}, asset_ids: {},
    summary: {
      model: 'Seedance 2.0', prompt: '纸船漂流', parameters: { duration: 5 },
      assets: [], media_reports: [], warnings: [],
      estimated_extra_image_cost: 0,
    },
  };
}

function api() {
  return {
    prepareRun: vi.fn().mockResolvedValue(prepared()),
    submitRun: vi.fn().mockResolvedValue({ job_id: 'job1', run_id: 'run1', status: 'queued' }),
    pendingResults: vi.fn().mockResolvedValue([]),
    addResult: vi.fn(),
  };
}

describe('CanvasRunController', () => {
  it('prepares without submitting and submits the frozen snapshot only after confirmation', async () => {
    const client = api();
    const controller = new CanvasRunController(client, () => 'draft-v1');

    const confirmation = await controller.prepare('c1', 'gen1');
    expect(client.submitRun).not.toHaveBeenCalled();
    await controller.confirm(confirmation);

    expect(client.submitRun).toHaveBeenCalledWith({
      confirmation_token: 'confirm-1',
      snapshot: confirmation.prepared.snapshot,
    });
  });

  it('invalidates confirmation after the graph changes and cancel never submits', async () => {
    const client = api();
    let fingerprint = 'draft-v1';
    const controller = new CanvasRunController(client, () => fingerprint);
    const confirmation = await controller.prepare('c1', 'gen1');
    fingerprint = 'draft-v2';

    await expect(controller.confirm(confirmation)).rejects.toMatchObject({
      code: 'draft_changed',
    } satisfies Partial<RunControllerError>);
    controller.cancel(confirmation);
    expect(client.submitRun).not.toHaveBeenCalled();
  });

  it('coalesces double confirmation into one paid submission', async () => {
    const client = api();
    const controller = new CanvasRunController(client, () => 'stable');
    const confirmation = await controller.prepare('c1', 'gen1');

    const first = controller.confirm(confirmation);
    const second = controller.confirm(confirmation);
    expect(first).toBe(second);
    await Promise.all([first, second]);
    expect(client.submitRun).toHaveBeenCalledOnce();
  });

  it('turns an expired server confirmation back into a prepare error', async () => {
    const client = api();
    client.submitRun.mockRejectedValueOnce(
      new CanvasApiError('confirmation_invalid', '确认已失效', 409));
    const controller = new CanvasRunController(client, () => 'stable');
    const confirmation = await controller.prepare('c1', 'gen1');

    await expect(controller.confirm(confirmation)).rejects.toMatchObject({
      code: 'confirmation_expired',
    } satisfies Partial<RunControllerError>);
    expect(controller.isCurrent(confirmation)).toBe(false);
  });

  it('reconciles a succeeded run once across repeated polls', async () => {
    const client = api();
    client.pendingResults.mockResolvedValue([{
      id: 'job1', run_id: 'run1', node_id: 'gen1', task_id: 'job1',
      media_url: '/media/job1', completed_at: 10,
    }]);
    client.addResult.mockResolvedValue({
      created: true,
      result: { id: 'result-run1' },
      canvas: { revision: 3 },
    });
    const controller = new CanvasRunController(client, () => 'stable');

    await controller.reconcile('c1', 2);
    await controller.reconcile('c1', 3);

    expect(client.pendingResults).toHaveBeenCalledTimes(2);
    expect(client.addResult).toHaveBeenCalledOnce();
  });
});
