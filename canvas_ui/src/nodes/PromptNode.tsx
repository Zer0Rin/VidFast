import { Handle, Position, type NodeProps } from '@xyflow/react';

import type { PromptNode as PromptNodeType } from '../types';

export function PromptNode({ data, selected }: NodeProps<PromptNodeType>) {
  return (
    <article className={`flow-node prompt-flow-node ${selected ? 'selected' : ''}`}>
      <span className="node-splice prompt" aria-hidden="true" />
      <span className="node-kind">提示词</span>
      <p>{data.text || '在检查器中输入镜头描述'}</p>
      <Handle type="source" position={Position.Right} id="output" />
    </article>
  );
}
