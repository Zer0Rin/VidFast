import { Handle, Position, type NodeProps } from '@xyflow/react';

import type { ResultNode as ResultNodeType } from '../types';

const SAFE_MEDIA = /^\/media\/[A-Za-z0-9_-]{1,128}$/;

export function ResultNode({ data, selected }: NodeProps<ResultNodeType>) {
  const source = SAFE_MEDIA.test(data.media_url) ? data.media_url : undefined;
  return (
    <article className={`flow-node result-flow-node ${selected ? 'selected' : ''}`}>
      <span className="node-splice result" aria-hidden="true" />
      <span className="node-kind">生成结果</span>
      {source ? (
        <video src={source} controls preload="metadata" playsInline />
      ) : (
        <p className="unsafe-result">结果地址不可用</p>
      )}
      <small>运行 {data.run_id}</small>
      <Handle type="target" position={Position.Left} id="video_result" />
    </article>
  );
}
