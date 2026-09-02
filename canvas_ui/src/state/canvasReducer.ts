import type {
  CanvasDocument,
  CanvasEdge,
  CanvasNode,
  CanvasRecord,
  Point,
} from '../types';

export interface CanvasState {
  present: CanvasRecord | null;
  past: CanvasRecord[];
  future: CanvasRecord[];
  dirty: boolean;
}

export const initialCanvasState: CanvasState = {
  present: null,
  past: [],
  future: [],
  dirty: false,
};

export type CanvasAction =
  | { type: 'load'; canvas: CanvasRecord }
  | { type: 'clear' }
  | { type: 'replace-graph'; canvas: CanvasRecord; recordHistory: boolean;
      historyBase?: CanvasRecord }
  | { type: 'update-node-data'; nodeId: string; data: Record<string, unknown> }
  | { type: 'add-node'; node: CanvasNode }
  | { type: 'delete-node'; nodeId: string }
  | { type: 'delete-nodes'; nodeIds: string[] }
  | { type: 'delete-selection'; nodeIds: string[]; edgeIds: string[] }
  | { type: 'copy-node'; nodeId: string; newNodeId: string; offset?: Point }
  | { type: 'duplicate-selection'; ids: string[]; keepIncoming: boolean;
      offset: Point }
  | { type: 'append-workflow'; document: CanvasDocument; offset: Point }
  | { type: 'auto-layout' }
  | { type: 'mark-saved'; canvas: CanvasRecord }
  | { type: 'acknowledge-save'; canvas: CanvasRecord; clean: boolean }
  | { type: 'undo' }
  | { type: 'redo' };

function checkpoint(
  state: CanvasState,
  next: CanvasRecord,
  historyBase = state.present,
): CanvasState {
  if (state.present === null || historyBase === null) {
    return { present: next, past: [], future: [], dirty: true };
  }
  return {
    present: next,
    past: [...state.past, historyBase],
    future: [],
    dirty: true,
  };
}

function rebaseGraph(graph: CanvasRecord, metadata: CanvasRecord): CanvasRecord {
  return {
    ...graph,
    schema_version: metadata.schema_version,
    id: metadata.id,
    project_id: metadata.project_id,
    revision: metadata.revision,
    created_at: metadata.created_at,
    updated_at: metadata.updated_at,
    deleted_at: metadata.deleted_at,
  };
}

function freshId(prefix: string, used: Set<string>): string {
  let value = '';
  do {
    value = `${prefix}-${crypto.randomUUID()}`;
  } while (used.has(value));
  used.add(value);
  return value;
}

function cleanCopiedNode(node: CanvasNode): CanvasNode {
  const copied = structuredClone(node);
  if (copied.type === 'video_generation') {
    const { run_id: _run, task_id: _task, status: _status, ...clean } = copied.data;
    copied.data = clean;
  } else if (copied.type === 'llm' || copied.type === 'image_generation' ||
             copied.type === 'comfyui') {
    const {
      run_id: _run, status: _status, output_text: _output, ...clean
    } = copied.data;
    copied.data = clean;
  }
  return copied;
}

function duplicateNodes(
  canvas: CanvasRecord,
  ids: string[],
  keepIncoming: boolean,
  offset: Point,
): { nodes: CanvasNode[]; edges: CanvasEdge[] } {
  const selected = new Set(ids);
  const usedNodeIds = new Set(canvas.nodes.map((node) => node.id));
  const usedEdgeIds = new Set(canvas.edges.map((edge) => edge.id));
  const idMap = new Map<string, string>();
  const copies: CanvasNode[] = [];
  for (const node of canvas.nodes) {
    if (!selected.has(node.id) || node.type === 'result') continue;
    const copied = cleanCopiedNode(node);
    copied.id = freshId(node.type, usedNodeIds);
    copied.position = {
      x: node.position.x + offset.x,
      y: node.position.y + offset.y,
    };
    idMap.set(node.id, copied.id);
    copies.push(copied);
  }
  const copiedEdges: CanvasEdge[] = [];
  for (const edge of canvas.edges) {
    const mappedSource = idMap.get(edge.source);
    const mappedTarget = idMap.get(edge.target);
    if (!mappedTarget || (!mappedSource && !keepIncoming)) continue;
    const copied = structuredClone(edge);
    copied.id = freshId('edge', usedEdgeIds);
    copied.source = mappedSource ?? edge.source;
    copied.target = mappedTarget;
    copiedEdges.push(copied);
  }
  return { nodes: copies, edges: copiedEdges };
}

function layoutNodes(canvas: CanvasRecord): CanvasNode[] {
  const incoming = new Map(canvas.nodes.map((node) => [node.id, 0]));
  const outgoing = new Map<string, string[]>();
  for (const edge of canvas.edges) {
    incoming.set(edge.target, (incoming.get(edge.target) ?? 0) + 1);
    outgoing.set(edge.source, [...(outgoing.get(edge.source) ?? []), edge.target]);
  }
  const queue = canvas.nodes.filter((node) => (incoming.get(node.id) ?? 0) === 0)
    .map((node) => node.id);
  const column = new Map<string, number>(queue.map((id) => [id, 0]));
  while (queue.length) {
    const id = queue.shift()!;
    for (const target of outgoing.get(id) ?? []) {
      column.set(target, Math.max(column.get(target) ?? 0, (column.get(id) ?? 0) + 1));
      incoming.set(target, (incoming.get(target) ?? 1) - 1);
      if (incoming.get(target) === 0) queue.push(target);
    }
  }
  const rows = new Map<number, number>();
  return canvas.nodes.map((node, index) => {
    const col = column.get(node.id) ?? index;
    const row = rows.get(col) ?? 0;
    rows.set(col, row + 1);
    return { ...node, position: { x: 80 + col * 300, y: 80 + row * 190 } };
  });
}

export function canvasReducer(state: CanvasState, action: CanvasAction): CanvasState {
  if (action.type === 'load') {
    return { present: action.canvas, past: [], future: [], dirty: false };
  }
  if (action.type === 'clear') {
    return initialCanvasState;
  }
  if (state.present === null) {
    return state;
  }
  switch (action.type) {
    case 'replace-graph':
      if (!action.recordHistory) {
        return { ...state, present: action.canvas, dirty: true };
      }
      return checkpoint(state, action.canvas, action.historyBase);
    case 'update-node-data': {
      const nodes = state.present.nodes.map((node) =>
        node.id === action.nodeId
          ? { ...node, data: { ...node.data, ...action.data } } as CanvasNode
          : node);
      return checkpoint(state, { ...state.present, nodes });
    }
    case 'add-node':
      if (state.present.nodes.some((node) => node.id === action.node.id)) {
        return state;
      }
      return checkpoint(state, {
        ...state.present,
        nodes: [...state.present.nodes, action.node],
      });
    case 'delete-node':
    case 'delete-nodes': {
      const nodeIds = new Set(action.type === 'delete-node'
        ? [action.nodeId] : action.nodeIds);
      if (!state.present.nodes.some((node) => nodeIds.has(node.id))) {
        return state;
      }
      return checkpoint(state, {
        ...state.present,
        nodes: state.present.nodes.filter((node) => !nodeIds.has(node.id)),
        edges: state.present.edges.filter((edge) =>
          !nodeIds.has(edge.source) && !nodeIds.has(edge.target)),
      });
    }
    case 'delete-selection': {
      const nodeIds = new Set(action.nodeIds);
      const edgeIds = new Set(action.edgeIds);
      const removesNode = state.present.nodes.some((node) => nodeIds.has(node.id));
      const removesEdge = state.present.edges.some((edge) =>
        edgeIds.has(edge.id) || nodeIds.has(edge.source) || nodeIds.has(edge.target));
      if (!removesNode && !removesEdge) return state;
      return checkpoint(state, {
        ...state.present,
        nodes: state.present.nodes.filter((node) => !nodeIds.has(node.id)),
        edges: state.present.edges.filter((edge) =>
          !edgeIds.has(edge.id) &&
          !nodeIds.has(edge.source) &&
          !nodeIds.has(edge.target)),
      });
    }
    case 'copy-node': {
      const source = state.present.nodes.find((node) => node.id === action.nodeId);
      if (!source || source.type === 'result' ||
          state.present.nodes.some((node) => node.id === action.newNodeId)) {
        return state;
      }
      const offset = action.offset ?? { x: 28, y: 28 };
      const copied = structuredClone(source);
      copied.id = action.newNodeId;
      copied.position = {
        x: source.position.x + offset.x,
        y: source.position.y + offset.y,
      };
      if (copied.type === 'video_generation') {
        const { run_id: _run, task_id: _task, status: _status, ...clean } = copied.data;
        copied.data = clean;
      } else if (copied.type === 'llm') {
        const {
          run_id: _run, status: _status, output_text: _output, ...clean
        } = copied.data;
        copied.data = clean;
      }
      return checkpoint(state, {
        ...state.present,
        nodes: [...state.present.nodes, copied],
      });
    }
    case 'duplicate-selection': {
      const duplicated = duplicateNodes(
        state.present, action.ids, action.keepIncoming, action.offset);
      if (duplicated.nodes.length === 0) return state;
      return checkpoint(state, {
        ...state.present,
        nodes: [...state.present.nodes, ...duplicated.nodes],
        edges: [...state.present.edges, ...duplicated.edges],
      });
    }
    case 'append-workflow': {
      const fragment: CanvasRecord = {
        ...state.present,
        nodes: action.document.nodes,
        edges: action.document.edges,
      };
      const duplicated = duplicateNodes(
        fragment, fragment.nodes.map((node) => node.id), false, action.offset);
      if (duplicated.nodes.length === 0) return state;
      return checkpoint(state, {
        ...state.present,
        nodes: [...state.present.nodes, ...duplicated.nodes],
        edges: [...state.present.edges, ...duplicated.edges],
      });
    }
    case 'auto-layout':
      return checkpoint(state, {
        ...state.present, nodes: layoutNodes(state.present),
      });
    case 'mark-saved':
      return {
        present: action.canvas,
        past: state.past.map((item) => rebaseGraph(item, action.canvas)),
        future: state.future.map((item) => rebaseGraph(item, action.canvas)),
        dirty: false,
      };
    case 'acknowledge-save': {
      const present = action.clean
        ? action.canvas
        : rebaseGraph(state.present, action.canvas);
      return {
        present,
        past: state.past.map((item) => rebaseGraph(item, action.canvas)),
        future: state.future.map((item) => rebaseGraph(item, action.canvas)),
        dirty: action.clean ? false : state.dirty,
      };
    }
    case 'undo': {
      const previous = state.past.at(-1);
      if (!previous) return state;
      return {
        present: rebaseGraph(previous, state.present),
        past: state.past.slice(0, -1),
        future: [state.present, ...state.future],
        dirty: true,
      };
    }
    case 'redo': {
      const next = state.future[0];
      if (!next) return state;
      return {
        present: rebaseGraph(next, state.present),
        past: [...state.past, state.present],
        future: state.future.slice(1),
        dirty: true,
      };
    }
    default:
      return state;
  }
}
