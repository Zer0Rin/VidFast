import { Handle, Position, type NodeProps } from '@xyflow/react';

import type { ResultNode as ResultNodeType } from '../types';

const SAFE_MEDIA = /^\/media\/[A-Za-z0-9_-]{1,128}$/;

export function ResultNode({ data, selected }: NodeProps<ResultNodeType>) {
  const videoSource = data.media_url && SAFE_MEDIA.test(data.media_url)
    ? data.media_url
    : undefined;
  const assetSource = data.asset_ids?.[0]
    ? `/api/canvas/assets/${encodeURIComponent(data.asset_ids[0])}/content`
    : undefined;
  return (
    <article className={`flow-node result-flow-node ${selected ? 'selected' : ''}`}>
      <span className="node-splice result" aria-hidden="true" />
      <span className="node-kind">生成结果</span>
      {videoSource ? (
        <video src={videoSource} controls preload="metadata" playsInline />
      ) : data.output_kind === 'image' && assetSource ? (
        <img className="result-image" src={assetSource} alt={data.summary || 'Codex 生成结果'} />
      ) : data.output_kind === 'video' && assetSource ? (
        <video src={assetSource} controls preload="metadata" playsInline />
      ) : data.output_kind === 'audio' && assetSource ? (
        <audio src={assetSource} controls preload="metadata" />
      ) : data.text ? (
        <p className="result-text">{data.text}</p>
      ) : (
        <p className="unsafe-result">结果内容不可用</p>
      )}
      <small>运行 {data.run_id}</small>
      <Handle type="target" position={Position.Left} id="video_result" />
    </article>
  );
}
