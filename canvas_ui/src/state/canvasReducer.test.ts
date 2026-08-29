import { describe, expect, it } from 'vitest';

import type { CanvasRecord } from '../types';
import { canvasReducer, initialCanvasState } from './canvasReducer';

function record(): CanvasRecord {
  return {
    schema_version: 2,
    id: 'c1', project_id: 'default', title: 'C', revision: 1,
    kind: 'classic',
    codex_binding: {
      status: 'unbound', prompt_version: 1, last_handoff_at: null,
    },
    composer: null,
    nodes: [
      { id: 'prompt1', type: 'prompt', position: { x: 0, y: 0 }, data: { text: 'A' } },
      { id: 'gen1', type: 'video_generation', position: { x: 100, y: 0 },
        data: { model_id: 'seedance-2.0', parameters: {}, run_id: 'r1',
          task_id: 'j1', status: 'running' } },
      { id: 'result1', type: 'result', position: { x: 200, y: 0 },
        data: { run_id: 'r0', task_id: 'j0', media_url: '/media/j0', completed_at: 1 } },
    ],
    edges: [
      { id: 'edge1', source: 'prompt1', target: 'gen1',
        sourceHandle: 'output', targetHandle: 'prompt' },
      { id: 'edge2', source: 'gen1', target: 'result1',
        sourceHandle: 'output', targetHandle: 'video_result' },
    ],
    viewport: { x: 0, y: 0, zoom: 1 },
    created_at: 1, updated_at: 1, deleted_at: null,
  };
}

describe('canvasReducer', () => {
  it('clears the editor after the active canvas is removed', () => {
    const loaded = canvasReducer(initialCanvasState, { type: 'load', canvas: record() });
    expect(canvasReducer(loaded, { type: 'clear' })).toEqual(initialCanvasState);
  });

  it('undoes and redoes a node edit', () => {
    let state = canvasReducer(initialCanvasState, { type: 'load', canvas: record() });
    state = canvasReducer(state, {
      type: 'update-node-data', nodeId: 'prompt1', data: { text: 'B' },
    });
    expect(state.present?.nodes[0]?.data).toEqual({ text: 'B' });
    expect(state.dirty).toBe(true);
    state = canvasReducer(state, { type: 'undo' });
    expect(state.present?.nodes[0]?.data).toEqual({ text: 'A' });
    state = canvasReducer(state, { type: 'redo' });
    expect(state.present?.nodes[0]?.data).toEqual({ text: 'B' });
  });

  it('deletes incident edges with a node', () => {
    let state = canvasReducer(initialCanvasState, { type: 'load', canvas: record() });
    state = canvasReducer(state, { type: 'delete-node', nodeId: 'gen1' });
    expect(state.present?.nodes.map((node) => node.id)).toEqual(['prompt1', 'result1']);
    expect(state.present?.edges).toEqual([]);
  });

  it('copies generation nodes without paid run state and rejects result copies', () => {
    let state = canvasReducer(initialCanvasState, { type: 'load', canvas: record() });
    state = canvasReducer(state, {
      type: 'copy-node', nodeId: 'gen1', newNodeId: 'gen-copy',
    });
    const copied = state.present?.nodes.find((node) => node.id === 'gen-copy');
    expect(copied?.type).toBe('video_generation');
    expect(copied?.data).toEqual({ model_id: 'seedance-2.0', parameters: {} });
    const afterCopy = state;
    state = canvasReducer(state, {
      type: 'copy-node', nodeId: 'result1', newNodeId: 'result-copy',
    });
    expect(state).toBe(afterCopy);
  });

  it('coalesces continuous positions into one history checkpoint', () => {
    const original = record();
    let state = canvasReducer(initialCanvasState, { type: 'load', canvas: original });
    const moving = { ...original, nodes: original.nodes.map((node) =>
      node.id === 'prompt1' ? { ...node, position: { x: 20, y: 10 } } : node) };
    state = canvasReducer(state, {
      type: 'replace-graph', canvas: moving, recordHistory: false,
    });
    const ended = { ...moving, nodes: moving.nodes.map((node) =>
      node.id === 'prompt1' ? { ...node, position: { x: 40, y: 20 } } : node) };
    state = canvasReducer(state, {
      type: 'replace-graph', canvas: ended, recordHistory: true,
      historyBase: original,
    });
    expect(state.past).toHaveLength(1);
    state = canvasReducer(state, { type: 'undo' });
    expect(state.present?.nodes[0]?.position).toEqual({ x: 0, y: 0 });
  });
});
