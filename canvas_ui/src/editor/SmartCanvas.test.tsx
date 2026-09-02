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

  it('selects VidFast LLM parameters and runs the smart composer directly', async () => {
    const onChange = vi.fn();
    const onRunNativeLLM = vi.fn().mockResolvedValue(undefined);
    const provider = {
      name: '团队 LLM', base_url: 'https://llm.example/v1',
      models: ['model-a', 'model-b'], default_model: 'model-a', configured: true,
    };
    const { rerender } = render(<SmartComposer
      value={composer}
      assets={[]}
      llmProvider={provider}
      onChange={onChange}
      onRunNativeLLM={onRunNativeLLM}
    />);

    fireEvent.change(screen.getByRole('combobox', { name: '处理方式' }), {
      target: { value: 'vidfast_llm' },
    });
    expect(onChange).toHaveBeenCalledWith({
      ...composer, mode: 'vidfast_llm',
      parameters: { model: 'model-a', temperature: 0.7 },
    });

    rerender(<SmartComposer
      value={{
        ...composer, mode: 'vidfast_llm', prompt: '整理三种方案',
        parameters: { model: 'model-a', temperature: 0.7 },
      }}
      assets={[]}
      llmProvider={provider}
      onChange={onChange}
      onRunNativeLLM={onRunNativeLLM}
    />);
    expect(screen.getByRole('combobox', { name: 'LLM 模型' })).toHaveValue('model-a');
    expect(screen.getByRole('spinbutton', { name: '温度' })).toHaveValue(0.7);
    fireEvent.click(screen.getByRole('button', { name: '使用 VidFast LLM' }));
    expect(onRunNativeLLM).toHaveBeenCalledOnce();
  });
});
