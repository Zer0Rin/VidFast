import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { SmartComposerState } from '../types';
import { SmartComposer } from './SmartComposer';

const composer: SmartComposerState = {
  mode: 'codex_image', prompt: '', parameters: {}, selected_asset_ids: [],
};

describe('SmartComposer', () => {
  it('edits the single intent panel and selects managed project assets', () => {
    const onChange = vi.fn();
    render(<SmartComposer
      value={composer}
      assets={[{
        id: 'a1', project_id: 'default', kind: 'image', display_name: '角色.png',
        stored_name: 'a1.png', sha256: 'a'.repeat(64), size: 10,
        mime_type: 'image/png', created_at: 1, deleted_at: null,
      }]}
      onChange={onChange}
    />);
    const promptInput = screen.getByRole('textbox', { name: '创作要求' });
    expect(promptInput).not.toHaveAttribute('placeholder');
    fireEvent.change(promptInput, {
      target: { value: '生成三个雨夜纸船方案' },
    });
    expect(onChange).toHaveBeenCalledWith({
      ...composer, prompt: '生成三个雨夜纸船方案',
    });
    fireEvent.click(screen.getByRole('checkbox', { name: /角色.png/ }));
    expect(onChange).toHaveBeenCalledWith({
      ...composer, selected_asset_ids: ['a1'],
    });
  });
});
