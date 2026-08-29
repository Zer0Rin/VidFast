import { Handle, Position, type NodeProps } from '@xyflow/react';

import type { AssetNode as AssetNodeType } from '../types';

const KIND_NAME = { image: '图片', video: '视频', audio: '音频' } as const;

export function AssetNode({ data, selected }: NodeProps<AssetNodeType>) {
  const kind = data.kind ?? 'image';
  const source = `/api/canvas/assets/${encodeURIComponent(data.asset_id)}/content`;
  return (
    <article className={`flow-node asset-flow-node ${selected ? 'selected' : ''}`}>
      <span className={`node-splice ${kind}`} aria-hidden="true" />
      <span className="node-kind">{KIND_NAME[kind]}素材</span>
      {kind === 'image' && <img className="asset-node-preview" src={source} alt="" />}
      {kind === 'video' && <video className="asset-node-preview" src={source} muted />}
      {kind === 'audio' && <audio className="asset-node-audio" src={source} controls />}
      <strong>{data.display_name ?? '受管素材'}</strong>
      <small>{data.asset_id}</small>
      <Handle type="source" position={Position.Right} id="output" />
    </article>
  );
}
