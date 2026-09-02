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

  it('deletes a selection atomically and restores it with one undo', () => {
    let state = canvasReducer(initialCanvasState, { type: 'load', canvas: record() });
    state = canvasReducer(state, { type: 'delete-nodes', nodeIds: ['prompt1', 'gen1'] });
    expect(state.present?.nodes.map((node) => node.id)).toEqual(['result1']);
    expect(state.present?.edges).toEqual([]);
    state = canvasReducer(state, { type: 'undo' });
    expect(state.present).toEqual(record());
  });

  it('deletes selected connections without deleting their endpoint nodes', () => {
    let state = canvasReducer(initialCanvasState, { type: 'load', canvas: record() });
    state = canvasReducer(state, {
      type: 'delete-selection', nodeIds: [], edgeIds: ['edge1'],
    });
    expect(state.present?.nodes).toHaveLength(3);
    expect(state.present?.edges.map((edge) => edge.id)).toEqual(['edge2']);
    state = canvasReducer(state, { type: 'undo' });
    expect(state.present).toEqual(record());
  });

  it('deletes selected nodes and connections as one undoable operation', () => {
    let state = canvasReducer(initialCanvasState, { type: 'load', canvas: record() });
    state = canvasReducer(state, {
      type: 'delete-selection', nodeIds: ['prompt1'], edgeIds: ['edge2'],
    });
    expect(state.present?.nodes.map((node) => node.id)).toEqual(['gen1', 'result1']);
    expect(state.present?.edges).toEqual([]);
    state = canvasReducer(state, { type: 'undo' });
    expect(state.present).toEqual(record());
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

  it('duplicates a selection and remaps internal edges without paid state', () => {
    let state = canvasReducer(initialCanvasState, { type: 'load', canvas: record() });
    state = canvasReducer(state, {
      type: 'duplicate-selection', ids: ['prompt1', 'gen1'],
      keepIncoming: false, offset: { x: 32, y: 32 },
    });
    expect(state.present?.nodes).toHaveLength(5);
    expect(new Set(state.present?.nodes.map((node) => node.id)).size).toBe(5);
    const copies = state.present!.nodes.slice(3);
    const copiedGeneration = copies.find((node) => node.type === 'video_generation');
    expect(copiedGeneration?.data).toEqual({ model_id: 'seedance-2.0', parameters: {} });
    const copiedIds = new Set(copies.map((node) => node.id));
    expect(state.present?.edges.filter((edge) =>
      copiedIds.has(edge.source) && copiedIds.has(edge.target))).toHaveLength(1);
  });

  it('duplicates incoming edges only when explicitly requested', () => {
    let state = canvasReducer(initialCanvasState, { type: 'load', canvas: record() });
    state = canvasReducer(state, {
      type: 'duplicate-selection', ids: ['gen1'], keepIncoming: true,
      offset: { x: 20, y: 20 },
    });
    const copied = state.present!.nodes.at(-1)!;
    expect(state.present?.edges.some((edge) =>
      edge.source === 'prompt1' && edge.target === copied.id)).toBe(true);
  });

  it('auto-layouts the graph into dependency columns and can undo it', () => {
    let state = canvasReducer(initialCanvasState, { type: 'load', canvas: record() });
    state = canvasReducer(state, { type: 'auto-layout' });
    const positions = Object.fromEntries(state.present!.nodes.map(
      (node) => [node.id, node.position.x]));
    expect(positions.prompt1!).toBeLessThan(positions.gen1!);
    expect(positions.gen1!).toBeLessThan(positions.result1!);
    state = canvasReducer(state, { type: 'undo' });
    expect(state.present?.nodes[0]?.position).toEqual({ x: 0, y: 0 });
  });
});
