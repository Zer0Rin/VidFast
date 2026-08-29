import type {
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
  | { type: 'copy-node'; nodeId: string; newNodeId: string; offset?: Point }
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
    case 'delete-node': {
      if (!state.present.nodes.some((node) => node.id === action.nodeId)) {
        return state;
      }
      return checkpoint(state, {
        ...state.present,
        nodes: state.present.nodes.filter((node) => node.id !== action.nodeId),
        edges: state.present.edges.filter((edge) =>
          edge.source !== action.nodeId && edge.target !== action.nodeId),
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
      }
      return checkpoint(state, {
        ...state.present,
        nodes: [...state.present.nodes, copied],
      });
    }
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
