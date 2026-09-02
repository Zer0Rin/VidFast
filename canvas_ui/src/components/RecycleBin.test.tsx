import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { RecycleBin } from './RecycleBin';

describe('RecycleBin', () => {
  it('restores and permanently deletes explicit item types', () => {
    const onRestoreCanvas = vi.fn();
    const onPurgeAsset = vi.fn();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<RecycleBin
      open
      projects={[]}
      canvases={[{
        schema_version: 2, id: 'c1', project_id: 'default', title: '旧画布',
        kind: 'classic', codex_binding: {
          status: 'unbound', prompt_version: 1, last_handoff_at: null,
        },
        composer: null, revision: 1, nodes: [], edges: [],
        viewport: { x: 0, y: 0, zoom: 1 }, created_at: 1,
        updated_at: 2, deleted_at: 2,
      }]}
      assets={[{
        id: 'a1', project_id: 'default', kind: 'image', display_name: '旧图片.png',
        stored_name: 'a1.png', sha256: 'a'.repeat(64), size: 1,
        mime_type: 'image/png', created_at: 1, deleted_at: 2,
      }]}
      onClose={vi.fn()}
      onRestoreProject={vi.fn()}
      onPurgeProject={vi.fn()}
      onRestoreCanvas={onRestoreCanvas}
      onPurgeCanvas={vi.fn()}
      onRestoreAsset={vi.fn()}
      onPurgeAsset={onPurgeAsset}
    />);

    fireEvent.click(screen.getByRole('button', { name: '恢复画布 旧画布' }));
    fireEvent.click(screen.getByRole('button', { name: '永久删除素材 旧图片.png' }));

    expect(onRestoreCanvas).toHaveBeenCalledWith('c1');
    expect(onPurgeAsset).toHaveBeenCalledWith('a1');
  });
});
