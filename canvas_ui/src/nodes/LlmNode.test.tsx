import { fireEvent, render, screen } from '@testing-library/react';
import { ReactFlowProvider } from '@xyflow/react';
import type { ComponentProps } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { GenerationRuntimeContext } from './VideoGenerationNode';
import { LlmNode } from './LlmNode';

describe('LlmNode', () => {
  it('runs through VidFast while keeping the Codex handoff available elsewhere', () => {
    const onRun = vi.fn();
    const props = {
      id: 'llm-1', type: 'llm', selected: false, dragging: false,
      data: { prompt: '整理镜头', parameters: {}, model: 'demo-chat' },
    } as unknown as ComponentProps<typeof LlmNode>;
    render(
      <ReactFlowProvider>
        <GenerationRuntimeContext.Provider value={{
          onRun, statusByNode: { 'llm-1': 'ready' },
        }}>
          <LlmNode {...props} />
        </GenerationRuntimeContext.Provider>
      </ReactFlowProvider>,
    );

    fireEvent.click(screen.getByRole('button', { name: '运行 LLM' }));

    expect(onRun).toHaveBeenCalledWith('llm-1');
    expect(screen.getByText(/可直接运行，也可交给 Codex/)).toBeVisible();
  });
});

