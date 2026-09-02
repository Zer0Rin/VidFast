import { describe, expect, it } from 'vitest';

import type { CanvasRecord } from '../types';
import { exportWorkflow, parseWorkflow } from './workflowTransfer';

const canvas: CanvasRecord = {
  schema_version: 2, id: 'c1', project_id: 'default', title: '工作流',
  kind: 'classic', codex_binding: {
    status: 'unbound', prompt_version: 1, last_handoff_at: null,
  }, composer: null, revision: 2,
  nodes: [
    { id: 'p1', type: 'prompt', position: { x: 0, y: 0 }, data: { text: 'A' } },
    { id: 'l1', type: 'llm', position: { x: 200, y: 0 },
      data: { prompt: '', parameters: {} } },
    { id: 'r1', type: 'result', position: { x: 400, y: 0 },
      data: { run_id: 'run', completed_at: 1, text: 'old' } },
  ],
  edges: [
    { id: 'e1', source: 'p1', target: 'l1', sourceHandle: 'output', targetHandle: 'prompt' },
    { id: 'e2', source: 'l1', target: 'r1' },
  ],
  viewport: { x: 0, y: 0, zoom: 1 },
  created_at: 1, updated_at: 2, deleted_at: null,
};

describe('workflowTransfer', () => {
  it('exports selected editable nodes and their internal edges', () => {
    const workflow = exportWorkflow(canvas, ['p1', 'l1', 'r1']);
    expect(workflow.nodes.map((node) => node.id)).toEqual(['p1', 'l1']);
    expect(workflow.edges.map((edge) => edge.id)).toEqual(['e1']);
  });

  it('parses a closed versioned workflow and rejects unknown node data', () => {
    const exported = exportWorkflow(canvas);
    expect(parseWorkflow(JSON.stringify(exported))).toEqual(exported);
    const unsafe = structuredClone(exported);
    unsafe.nodes[0]!.data = { text: 'A', api_key: 'secret' };
    expect(() => parseWorkflow(JSON.stringify(unsafe))).toThrow(/节点字段/);
  });
});
