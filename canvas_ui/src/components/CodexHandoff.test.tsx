import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { CanvasRecord, CodexRequest } from '../types';
import { CodexHandoff } from './CodexHandoff';

const canvas: CanvasRecord = {
  schema_version: 2,
  id: 'canvas-1', project_id: 'default', title: '镜头构思', kind: 'classic',
  codex_binding: { status: 'unbound', prompt_version: 1, last_handoff_at: null },
  composer: null, revision: 3,
  nodes: [{ id: 'prompt-1', type: 'prompt', position: { x: 0, y: 0 },
    data: { text: '纸船' } }],
  edges: [], viewport: { x: 0, y: 0, zoom: 1 },
  created_at: 1, updated_at: 1, deleted_at: null,
};

function request(status: CodexRequest['status'] = 'waiting_codex'): CodexRequest {
  return {
    schema_version: 1, canvas_id: canvas.id, project_id: 'default',
    run_id: 'run-1', node_id: 'prompt-1', node_ids: ['prompt-1'],
    mode: 'codex_image', status, canvas_revision: 3,
    snapshot: { title: canvas.title }, created_at: 1, updated_at: 1,
    claimed_at: null, error: null, delivery_result: null,
  };
}

describe('CodexHandoff', () => {
  it('creates only a local request and explains the manual continuation', async () => {
    const onCreate = vi.fn().mockResolvedValue(request());
    render(<CodexHandoff
      canvas={canvas}
      selectedNodeIds={['prompt-1']}
      requests={[]}
      onCreate={onCreate}
      onCancel={vi.fn()}
    />);

    fireEvent.click(screen.getByRole('button', { name: '交给 Codex' }));

    expect(onCreate).toHaveBeenCalledWith('codex_image', ['prompt-1']);
    expect(await screen.findByText('待 Codex 处理')).toBeVisible();
    expect(screen.getByText('回到绑定的 Codex 任务并输入“处理待办”')).toBeVisible();
    expect(screen.queryByText(/打开 Codex|唤醒 Codex/)).not.toBeInTheDocument();
  });

  it('shows durable status and can cancel a pending request', async () => {
    const onCancel = vi.fn().mockResolvedValue(undefined);
    render(<CodexHandoff
      canvas={canvas}
      selectedNodeIds={[]}
      requests={[request('claimed')]}
      onCreate={vi.fn()}
      onCancel={onCancel}
    />);

    expect(screen.getByText('Codex 正在处理')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '取消待办' }));
    expect(onCancel).toHaveBeenCalledWith('run-1');
  });
});
