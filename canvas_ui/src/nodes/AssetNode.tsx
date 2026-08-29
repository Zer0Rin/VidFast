import { Handle, Position, type NodeProps } from '@xyflow/react';

import type { AssetNode as AssetNodeType } from '../types';

const KIND_NAME = { image: '图片', video: '视频', audio: '音频' } as const;

export function AssetNode({ data, selected }: NodeProps<AssetNodeType>) {
  const kind = data.kind ?? 'image';
  return (
    <article className={`flow-node asset-flow-node ${selected ? 'selected' : ''}`}>
      <span className={`node-splice ${kind}`} aria-hidden="true" />
      <span className="node-kind">{KIND_NAME[kind]}素材</span>
      <strong>{data.display_name ?? '受管素材'}</strong>
      <small>{data.asset_id}</small>
      <Handle type="source" position={Position.Right} id="output" />
    </article>
  );
}
