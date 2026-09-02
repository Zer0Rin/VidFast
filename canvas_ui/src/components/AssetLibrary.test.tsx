import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { AssetRecord, Project } from '../types';
import { AssetLibrary } from './AssetLibrary';

const projects: Project[] = [
  { id: 'default', name: '默认项目', created_at: 1, updated_at: 1, deleted_at: null },
];
const assets: AssetRecord[] = [
  {
    id: 'a1', project_id: 'default', kind: 'image', display_name: '角色参考.png',
    stored_name: 'a1.png', sha256: 'a'.repeat(64), size: 10,
    mime_type: 'image/png', created_at: 1, deleted_at: null,
  },
  {
    id: 'a2', project_id: 'default', kind: 'video', display_name: '环境镜头.mp4',
    stored_name: 'a2.mp4', sha256: 'b'.repeat(64), size: 20,
    mime_type: 'video/mp4', created_at: 2, deleted_at: null,
  },
];

describe('AssetLibrary', () => {
  it('filters project assets and exposes only the managed drag id', () => {
    render(<AssetLibrary
      projectId="default"
      projects={projects}
      assets={assets}
      busy={false}
      onUpload={vi.fn()}
      onRename={vi.fn()}
      onMove={vi.fn()}
      onTrash={vi.fn()}
    />);
    fireEvent.change(screen.getByRole('searchbox'), {
      target: { value: '角色' },
    });
    expect(screen.getByText('角色参考.png')).toBeVisible();
    expect(screen.queryByText('环境镜头.mp4')).not.toBeInTheDocument();

    const setData = vi.fn();
    fireEvent.dragStart(screen.getByText('角色参考.png').closest('[draggable="true"]')!, {
      dataTransfer: { setData, effectAllowed: '' },
    });
    expect(setData).toHaveBeenCalledWith('application/x-vidfast-asset-id', 'a1');
    expect(JSON.stringify(setData.mock.calls)).not.toContain('stored_name');
    expect(JSON.stringify(setData.mock.calls)).not.toContain('sha256');
  });
});
