import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { CanvasApiError } from '../api';
import type { AssetRecord } from '../types';
import { AssetImporter } from './AssetImporter';

function asset(id: string, kind: 'image' | 'video', name: string): AssetRecord {
  return {
    id, project_id: 'default', kind, display_name: name,
    stored_name: `${id}.bin`, sha256: id.repeat(32).slice(0, 64), size: 4,
    mime_type: kind === 'image' ? 'image/png' : 'video/mp4',
    created_at: 1, deleted_at: null,
  };
}

describe('AssetImporter', () => {
  it('uploads dropped files sequentially and creates only managed asset nodes', async () => {
    const uploaded = [asset('a1', 'image', 'face.png'), asset('a2', 'video', 'move.mp4')];
    const upload = vi.fn()
      .mockResolvedValueOnce(uploaded[0])
      .mockResolvedValueOnce(uploaded[1]);
    const createNode = vi.fn();
    const toCanvasPosition = vi.fn(() => ({ x: 120, y: 90 }));
    render(<AssetImporter
      projectId="default"
      upload={upload}
      toCanvasPosition={toCanvasPosition}
      onCreateNode={createNode}
    />);
    const image = new File([new Uint8Array([1, 2])], 'face.png', { type: 'image/png' });
    const video = new File([new Uint8Array([3, 4])], 'move.mp4', { type: 'video/mp4' });

    const drop = new Event('drop', { bubbles: true, cancelable: true });
    Object.defineProperties(drop, {
      clientX: { value: 300 },
      clientY: { value: 200 },
      dataTransfer: { value: { files: [image, video] } },
    });
    fireEvent(screen.getByTestId('asset-drop-zone'), drop);

    await waitFor(() => expect(createNode).toHaveBeenCalledTimes(2));
    expect(upload.mock.calls.map((call) => call[1].name)).toEqual(['face.png', 'move.mp4']);
    expect(upload.mock.calls.map((call) => call[0])).toEqual(['default', 'default']);
    expect(toCanvasPosition).toHaveBeenCalledWith({ x: 300, y: 200 });
    const serialized = JSON.stringify(createNode.mock.calls);
    expect(serialized).toContain('"asset_id":"a1"');
    expect(serialized).toContain('"kind":"video"');
    expect(serialized).not.toMatch(/Users|file:\/\/|blob:|Uint8Array|stored_name|sha256/);
    expect(screen.getByTestId('asset-preview-a1')).toHaveAttribute(
      'src', '/api/canvas/assets/a1/content');
    expect(screen.getByTestId('asset-preview-a2')).toHaveAttribute(
      'src', '/api/canvas/assets/a2/content');
  });

  it('shows the server error and creates no node when an upload is rejected', async () => {
    const upload = vi.fn().mockRejectedValue(
      new CanvasApiError('asset_too_large', '素材超过上传上限', 413));
    const createNode = vi.fn();
    render(<AssetImporter
      projectId="default"
      upload={upload}
      toCanvasPosition={() => ({ x: 0, y: 0 })}
      onCreateNode={createNode}
    />);

    fireEvent.change(screen.getByLabelText('导入素材'), {
      target: { files: [new File(['bad'], 'bad.png', { type: 'image/png' })] },
    });

    expect(await screen.findByRole('alert')).toHaveTextContent('素材超过上传上限');
    expect(createNode).not.toHaveBeenCalled();
  });
});
