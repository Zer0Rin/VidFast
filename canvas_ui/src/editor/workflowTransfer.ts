import type {
  CanvasDocument, CanvasNode, CanvasRecord, NodeType,
} from '../types';

export interface WorkflowFile {
  schema_version: 1;
  title: string;
  nodes: CanvasNode[];
  edges: CanvasDocument['edges'];
  viewport: CanvasDocument['viewport'];
}

const NODE_FIELDS: Record<NodeType, Set<string>> = {
  asset: new Set(['asset_id', 'display_name', 'kind']),
  prompt: new Set(['text']),
  llm: new Set([
    'prompt', 'system_prompt', 'model', 'parameters', 'run_id', 'status', 'output_text',
  ]),
  image_generation: new Set(['prompt', 'model', 'parameters', 'run_id', 'status']),
  video_generation: new Set([
    'model_id', 'parameters', 'save_name', 'run_id', 'task_id', 'status',
  ]),
  comfyui: new Set(['workflow_id', 'parameters', 'run_id', 'status']),
  group: new Set(['label', 'color']),
  loop: new Set(['iterations', 'label']),
  result: new Set([
    'run_id', 'task_id', 'media_url', 'completed_at', 'source', 'output_kind',
    'text', 'asset_ids', 'summary', 'status',
  ]),
};

export function exportWorkflow(
  canvas: CanvasRecord,
  selectedIds?: string[],
): WorkflowFile {
  const selected = selectedIds?.length
    ? new Set(selectedIds)
    : new Set(canvas.nodes.map((node) => node.id));
  const nodes = canvas.nodes.filter((node) =>
    selected.has(node.id) && node.type !== 'result').map((node) => structuredClone(node));
  const ids = new Set(nodes.map((node) => node.id));
  const edges = canvas.edges.filter((edge) =>
    ids.has(edge.source) && ids.has(edge.target)).map((edge) => structuredClone(edge));
  return {
    schema_version: 1,
    title: canvas.title,
    nodes,
    edges,
    viewport: { x: 0, y: 0, zoom: 1 },
  };
}

function finite(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

export function parseWorkflow(raw: string): WorkflowFile {
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    throw new Error('工作流不是有效 JSON');
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('工作流必须是对象');
  }
  const record = value as Record<string, unknown>;
  if (record.schema_version !== 1 ||
      new Set(Object.keys(record)).size !== 5 ||
      !['schema_version', 'title', 'nodes', 'edges', 'viewport'].every(
        (key) => key in record) ||
      typeof record.title !== 'string' || !Array.isArray(record.nodes) ||
      !Array.isArray(record.edges)) {
    throw new Error('工作流结构或版本无效');
  }
  const ids = new Set<string>();
  for (const rawNode of record.nodes) {
    if (!rawNode || typeof rawNode !== 'object' || Array.isArray(rawNode)) {
      throw new Error('工作流节点无效');
    }
    const node = rawNode as Record<string, unknown>;
    if (new Set(Object.keys(node)).size !== 4 ||
        typeof node.id !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(node.id) ||
        typeof node.type !== 'string' || !(node.type in NODE_FIELDS) ||
        !node.position || typeof node.position !== 'object' ||
        !node.data || typeof node.data !== 'object' || Array.isArray(node.data)) {
      throw new Error('工作流节点结构无效');
    }
    if (ids.has(node.id)) throw new Error('工作流节点 ID 重复');
    ids.add(node.id);
    const position = node.position as Record<string, unknown>;
    if (!finite(position.x) || !finite(position.y)) throw new Error('节点位置无效');
    const fields = Object.keys(node.data as Record<string, unknown>);
    if (fields.some((field) => !NODE_FIELDS[node.type as NodeType].has(field))) {
      throw new Error('节点字段不受支持');
    }
  }
  for (const rawEdge of record.edges) {
    if (!rawEdge || typeof rawEdge !== 'object' || Array.isArray(rawEdge)) {
      throw new Error('工作流连线无效');
    }
    const edge = rawEdge as Record<string, unknown>;
    if (typeof edge.id !== 'string' || typeof edge.source !== 'string' ||
        typeof edge.target !== 'string' || !ids.has(edge.source) || !ids.has(edge.target)) {
      throw new Error('工作流连线引用无效');
    }
  }
  const viewport = record.viewport as Record<string, unknown>;
  if (!viewport || !finite(viewport.x) || !finite(viewport.y) ||
      !finite(viewport.zoom) || viewport.zoom <= 0) {
    throw new Error('工作流视口无效');
  }
  return structuredClone(record) as unknown as WorkflowFile;
}
