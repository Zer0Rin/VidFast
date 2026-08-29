import type { CanvasEdge, CanvasNode } from '../types';

export interface ConnectionLike {
  source: string | null;
  target: string | null;
  sourceHandle?: string | null;
  targetHandle?: string | null;
}

export type ConnectionVerdict =
  | { ok: true }
  | { ok: false; message: string };

const HANDLE_KIND = {
  reference_image: 'image',
  first_frame: 'image',
  last_frame: 'image',
  reference_video: 'video',
  reference_audio: 'audio',
} as const;

const HANDLE_LABEL: Record<keyof typeof HANDLE_KIND, string> = {
  reference_image: '参考图片',
  first_frame: '首帧',
  last_frame: '尾帧',
  reference_video: '参考视频',
  reference_audio: '参考音频',
};

const KIND_LABEL = { image: '图片', video: '视频', audio: '音频' } as const;

export function validateConnection(
  connection: ConnectionLike,
  nodes: CanvasNode[],
  edges: CanvasEdge[],
): ConnectionVerdict {
  if (!connection.source || !connection.target || !connection.targetHandle) {
    return { ok: false, message: '连线端口不完整' };
  }
  if (connection.source === connection.target) {
    return { ok: false, message: '节点不能连接到自身' };
  }
  const source = nodes.find((node) => node.id === connection.source);
  const target = nodes.find((node) => node.id === connection.target);
  if (!source || !target) {
    return { ok: false, message: '连线节点不存在' };
  }
  if (target.type !== 'video_generation') {
    return { ok: false, message: '输入只能连接到视频生成节点' };
  }
  if (source.type === 'result') {
    return { ok: false, message: '结果节点不能作为付费生成输入' };
  }
  if (connection.targetHandle === 'prompt') {
    if (source.type !== 'prompt') {
      return { ok: false, message: '只有提示词节点能连接到提示词端口' };
    }
    const occupied = edges.some((edge) =>
      edge.target === connection.target && edge.targetHandle === 'prompt');
    return occupied
      ? { ok: false, message: '视频生成节点只能连接一个提示词' }
      : { ok: true };
  }
  if (!(connection.targetHandle in HANDLE_KIND)) {
    return { ok: false, message: '目标端口不受支持' };
  }
  if (source.type !== 'asset') {
    return { ok: false, message: '该端口只能连接素材节点' };
  }
  const handle = connection.targetHandle as keyof typeof HANDLE_KIND;
  const expectedKind = HANDLE_KIND[handle];
  if (source.data.kind !== expectedKind) {
    const sourceKind = source.data.kind ?? 'image';
    return {
      ok: false,
      message: `${KIND_LABEL[sourceKind]}素材不能连接到${HANDLE_LABEL[handle]}端口`,
    };
  }
  if (handle === 'first_frame' || handle === 'last_frame') {
    const occupied = edges.some((edge) =>
      edge.target === connection.target && edge.targetHandle === handle);
    if (occupied) {
      return { ok: false, message: `${HANDLE_LABEL[handle]}只能连接一个素材` };
    }
  }
  return { ok: true };
}
