import { describe, expect, it } from 'vitest';

import type { CanvasEdge, CanvasNode } from '../types';
import { validateConnection } from './connectionRules';

const nodes: CanvasNode[] = [
  { id: 'prompt1', type: 'prompt', position: { x: 0, y: 0 }, data: { text: 'A' } },
  { id: 'prompt2', type: 'prompt', position: { x: 0, y: 100 }, data: { text: 'B' } },
  { id: 'image1', type: 'asset', position: { x: 0, y: 200 },
    data: { asset_id: 'a1', display_name: 'face.png', kind: 'image' } },
  { id: 'result1', type: 'result', position: { x: 0, y: 300 },
    data: { run_id: 'r0', task_id: 'j0', media_url: '/media/j0', completed_at: 1 } },
  { id: 'gen1', type: 'video_generation', position: { x: 300, y: 0 },
    data: { model_id: 'seedance-2.0', parameters: {} } },
  { id: 'llm1', type: 'llm', position: { x: 300, y: 100 },
    data: { prompt: '', parameters: {} } },
  { id: 'imagegen1', type: 'image_generation', position: { x: 500, y: 100 },
    data: { prompt: '', parameters: {} } },
  { id: 'loop1', type: 'loop', position: { x: 700, y: 100 },
    data: { iterations: 2 } },
];

const promptToPromptHandle = {
  source: 'prompt1', target: 'gen1', sourceHandle: 'output', targetHandle: 'prompt',
};
const imageToReferenceImage = {
  source: 'image1', target: 'gen1', sourceHandle: 'output',
  targetHandle: 'reference_image',
};
const imageToReferenceAudio = {
  source: 'image1', target: 'gen1', sourceHandle: 'output',
  targetHandle: 'reference_audio',
};
const secondPrompt = {
  source: 'prompt2', target: 'gen1', sourceHandle: 'output', targetHandle: 'prompt',
};
const resultToGeneration = {
  source: 'result1', target: 'gen1', sourceHandle: 'output',
  targetHandle: 'reference_video',
};

describe('validateConnection', () => {
  it('accepts typed prompt and image connections', () => {
    expect(validateConnection(promptToPromptHandle, nodes, [])).toEqual({ ok: true });
    expect(validateConnection(imageToReferenceImage, nodes, [])).toEqual({ ok: true });
  });

  it('explains incompatible material ports', () => {
    expect(validateConnection(imageToReferenceAudio, nodes, [])).toEqual({
      ok: false, message: '图片素材不能连接到参考音频端口',
    });
  });

  it('rejects a second prompt and result nodes as paid inputs', () => {
    const firstPromptEdge: CanvasEdge = {
      id: 'e1', source: 'prompt1', target: 'gen1',
      sourceHandle: 'output', targetHandle: 'prompt',
    };
    expect(validateConnection(secondPrompt, nodes, [firstPromptEdge]).ok).toBe(false);
    expect(validateConnection(resultToGeneration, nodes, []).ok).toBe(false);
  });

  it('supports text-to-LLM-to-image flow and rejects cycles', () => {
    expect(validateConnection({
      source: 'prompt1', target: 'llm1', sourceHandle: 'output',
      targetHandle: 'prompt',
    }, nodes, [])).toEqual({ ok: true });
    expect(validateConnection({
      source: 'llm1', target: 'imagegen1', sourceHandle: 'text',
      targetHandle: 'prompt',
    }, nodes, [])).toEqual({ ok: true });
    const existing: CanvasEdge[] = [
      { id: 'a', source: 'loop1', target: 'llm1',
        sourceHandle: 'output', targetHandle: 'prompt' },
      { id: 'b', source: 'llm1', target: 'imagegen1',
        sourceHandle: 'text', targetHandle: 'prompt' },
      { id: 'c', source: 'imagegen1', target: 'loop1',
        sourceHandle: 'image', targetHandle: 'input' },
    ];
    expect(validateConnection({
      source: 'llm1', target: 'loop1', sourceHandle: 'text',
      targetHandle: 'input',
    }, nodes, existing).ok).toBe(false);
  });
});
