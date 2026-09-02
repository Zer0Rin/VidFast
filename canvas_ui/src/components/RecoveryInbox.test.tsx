import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { RecoveryInbox } from './RecoveryInbox';

describe('RecoveryInbox', () => {
  it('keeps successfully imported but detached results visible', () => {
    render(<RecoveryInbox results={[{
      run_id: 'run-orphan', canvas_id: 'canvas-1', node_id: 'gone-node',
      output_kind: 'image', text: '', asset_ids: ['asset-1'],
      summary: '源节点已经删除', attached: false, created: true, imported_at: 10,
    }]} />);
    expect(screen.getByText('未挂接结果')).toBeVisible();
    expect(screen.getByText('源节点已经删除')).toBeVisible();
    expect(screen.getByText('1 个素材已安全入库')).toBeVisible();
  });
});
