import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import registry from '../../../model_registry.json';
import type {
  ComfyUINode, ImageGenerationNode, ModelDefinition, VideoGenerationNode,
} from '../types';
import { NodeInspector } from './NodeInspector';

const registeredModels = registry.models as unknown as ModelDefinition[];

function generationNode(): VideoGenerationNode {
  return {
    id: 'gen-1',
    type: 'video_generation',
    position: { x: 0, y: 0 },
    data: {
      model_id: 'seedance-2.0',
      parameters: {
        duration: 5,
        resolution: '720p',
        aspect_ratio: 'adaptive',
        generate_audio: false,
        watermark: false,
        style_hint: '',
        negative_prompt: '',
      },
    },
  };
}

describe('NodeInspector', () => {
  it('renders every registry parameter type and updates by stable name', () => {
    const seedance = registeredModels.find((model) => model.id === 'seedance-2.0');
    if (!seedance) throw new Error('Seedance registry fixture missing');
    const model: ModelDefinition = {
      ...seedance,
      parameters: [
        ...seedance.parameters,
        { name: 'style_hint', label: '风格提示', type: 'text', default: '' },
        { name: 'negative_prompt', label: '负面提示', type: 'textarea', default: '' },
      ],
    };
    const update = vi.fn();
    render(<NodeInspector
      node={generationNode()}
      models={[model]}
      onUpdateNodeData={update}
      onCopy={vi.fn()}
      onDelete={vi.fn()}
    />);

    expect(screen.getByRole('spinbutton', { name: '时长' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '分辨率' })).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: '生成声音' })).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: '风格提示' })).toHaveAttribute('type', 'text');
    expect(screen.getByRole('textbox', { name: '负面提示' }).tagName).toBe('TEXTAREA');

    fireEvent.change(screen.getByRole('spinbutton', { name: '时长' }), {
      target: { value: '8' },
    });
    expect(update).toHaveBeenCalledWith('gen-1', {
      parameters: expect.objectContaining({ duration: 8 }),
    });
  });

  it('replaces unsupported parameters with the selected model defaults', () => {
    const update = vi.fn();
    render(<NodeInspector
      node={generationNode()}
      models={registeredModels}
      onUpdateNodeData={update}
      onCopy={vi.fn()}
      onDelete={vi.fn()}
    />);

    fireEvent.change(screen.getByRole('combobox', { name: '模型' }), {
      target: { value: 'minimax-h3' },
    });

    const h3 = registeredModels.find((model) => model.id === 'minimax-h3');
    expect(update).toHaveBeenCalledWith('gen-1', {
      model_id: 'minimax-h3',
      parameters: Object.fromEntries(
        (h3?.parameters ?? []).map((parameter) => [parameter.name, parameter.default])),
    });
    expect(update.mock.calls[0]?.[1].parameters).not.toHaveProperty('watermark');
  });

  it('selects an imported ComfyUI workflow and edits inferred parameters', () => {
    const update = vi.fn();
    const node: ComfyUINode = {
      id: 'comfy-1', type: 'comfyui', position: { x: 0, y: 0 },
      data: { parameters: {} },
    };
    render(<NodeInspector
      node={node}
      models={registeredModels}
      comfyWorkflows={[{
        id: 'upscale', name: '高清放大', parameter_count: 2, asset_count: 1,
        parameters: [
          { name: '4_steps', type: 'integer', default: 20, min: 1, max: 50 },
          { name: '5_tiled', type: 'boolean', default: false },
        ],
      }]}
      onUpdateNodeData={update}
      onCopy={vi.fn()}
      onDelete={vi.fn()}
    />);

    fireEvent.change(screen.getByRole('combobox', { name: '本地工作流' }), {
      target: { value: 'upscale' },
    });
    expect(update).toHaveBeenCalledWith('comfy-1', {
      workflow_id: 'upscale', parameters: { '4_steps': 20, '5_tiled': false },
    });
  });

  it('keeps Codex image model preference separate from native LLM models', () => {
    const node: ImageGenerationNode = {
      id: 'image-1', type: 'image_generation', position: { x: 0, y: 0 },
      data: { prompt: '', parameters: {} },
    };
    render(<NodeInspector
      node={node}
      models={registeredModels}
      llmProvider={{
        name: 'LLM', base_url: 'https://llm.example/v1', models: ['chat-only'],
        default_model: 'chat-only', configured: true,
      }}
      onUpdateNodeData={vi.fn()}
      onCopy={vi.fn()}
      onDelete={vi.fn()}
    />);

    expect(screen.getByRole('textbox', { name: '模型偏好' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'chat-only' })).not.toBeInTheDocument();
  });
});
