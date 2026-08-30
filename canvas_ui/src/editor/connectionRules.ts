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

type PortKind = 'text' | 'image' | 'video' | 'audio' | 'any';

function sourceKind(node: CanvasNode, handle?: string | null): PortKind | null {
  if (node.type === 'prompt') return 'text';
  if (node.type === 'llm') return 'text';
  if (node.type === 'image_generation') return 'image';
  if (node.type === 'video_generation') return 'video';
  if (node.type === 'asset') return node.data.kind ?? null;
  if (node.type === 'loop' || node.type === 'comfyui') return 'any';
  if (node.type === 'result') return node.data.output_kind === 'mixed'
    ? 'any'
    : node.data.output_kind ?? (handle === 'video_result' ? 'video' : null);
  return null;
}

function createsCycle(source: string, target: string, edges: CanvasEdge[]): boolean {
  const outgoing = new Map<string, string[]>();
  for (const edge of edges) {
    outgoing.set(edge.source, [...(outgoing.get(edge.source) ?? []), edge.target]);
  }
  const pending = [target];
  const seen = new Set<string>();
  while (pending.length) {
    const current = pending.pop()!;
    if (current === source) return true;
    if (seen.has(current)) continue;
    seen.add(current);
    pending.push(...(outgoing.get(current) ?? []));
  }
  return false;
}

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
  if (edges.some((edge) => edge.source === connection.source &&
      edge.target === connection.target &&
      edge.sourceHandle === (connection.sourceHandle ?? undefined) &&
      edge.targetHandle === (connection.targetHandle ?? undefined))) {
    return { ok: false, message: '这条连线已经存在' };
  }
  if (createsCycle(connection.source, connection.target, edges)) {
    return { ok: false, message: '连线不能形成循环依赖' };
  }
  if (target.type === 'group' || target.type === 'prompt' || target.type === 'asset' ||
      target.type === 'result') {
    return { ok: false, message: '目标节点没有可连接的输入端口' };
  }
  if (target.type === 'video_generation' && source.type === 'result') {
    return { ok: false, message: '结果节点不能作为付费生成输入' };
  }
  if (target.type === 'video_generation') {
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
      const kind = source.data.kind ?? 'image';
      return {
        ok: false,
        message: `${KIND_LABEL[kind]}素材不能连接到${HANDLE_LABEL[handle]}端口`,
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

  const kind = sourceKind(source, connection.sourceHandle);
  if (kind === null || source.type === 'group') {
    return { ok: false, message: '源节点没有可连接的输出' };
  }
  if (target.type === 'llm' || target.type === 'image_generation') {
    if (connection.targetHandle === 'prompt') {
      if (kind !== 'text' && kind !== 'any') {
        return { ok: false, message: '提示输入只接受文本输出' };
      }
      const occupied = edges.some((edge) =>
        edge.target === connection.target && edge.targetHandle === 'prompt');
      return occupied
        ? { ok: false, message: '提示输入只能连接一个上游节点' }
        : { ok: true };
    }
    if (target.type === 'image_generation' &&
        connection.targetHandle === 'reference_image') {
      return kind === 'image' || kind === 'any'
        ? { ok: true }
        : { ok: false, message: '参考图输入只接受图片输出' };
    }
    if (target.type === 'llm' && connection.targetHandle === 'reference_image') {
      return kind === 'image'
        ? { ok: true }
        : { ok: false, message: 'LLM 参考图输入只接受图片素材' };
    }
    return { ok: false, message: '目标端口不受支持' };
  }
  if (target.type === 'comfyui' || target.type === 'loop') {
    return connection.targetHandle === 'input'
      ? { ok: true }
      : { ok: false, message: '目标端口不受支持' };
  }
  return { ok: true };
}
