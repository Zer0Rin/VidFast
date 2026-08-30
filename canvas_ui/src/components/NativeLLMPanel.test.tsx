import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { NativeLLMPanel } from './NativeLLMPanel';

describe('NativeLLMPanel', () => {
  it('saves an OpenAI-compatible provider without echoing the existing key', async () => {
    const onSave = vi.fn().mockResolvedValue({
      name: '团队 LLM', base_url: 'https://llm.example/v1',
      models: ['model-a', 'model-b'], default_model: 'model-b', configured: true,
    });
    render(<NativeLLMPanel provider={{
      name: '原生 LLM', base_url: '', models: [], default_model: '', configured: false,
    }} onSave={onSave} />);

    fireEvent.change(screen.getByRole('textbox', { name: '平台名称' }), {
      target: { value: '团队 LLM' },
    });
    fireEvent.change(screen.getByRole('textbox', { name: 'Base URL' }), {
      target: { value: 'https://llm.example/v1' },
    });
    fireEvent.change(screen.getByRole('textbox', { name: '聊天模型' }), {
      target: { value: 'model-a\nmodel-b' },
    });
    fireEvent.change(screen.getByLabelText('默认模型'), {
      target: { value: 'model-b' },
    });
    fireEvent.change(screen.getByLabelText('API Key'), {
      target: { value: 'secret-key' },
    });
    fireEvent.click(screen.getByRole('button', { name: '保存 LLM 配置' }));

    await waitFor(() => expect(onSave).toHaveBeenCalledWith({
      name: '团队 LLM', base_url: 'https://llm.example/v1',
      models: ['model-a', 'model-b'], default_model: 'model-b',
      api_key: 'secret-key',
    }));
    expect(await screen.findByRole('status')).toHaveTextContent('配置已保存');
    expect(screen.getByLabelText('API Key')).toHaveValue('');
  });
});

