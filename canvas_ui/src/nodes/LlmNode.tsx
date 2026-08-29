import { Handle, Position, type NodeProps } from '@xyflow/react';
import type { LlmNode as LlmNodeType } from '../types';

export function LlmNode({ data, selected }: NodeProps<LlmNodeType>) {
  return (
    <article className={`flow-node codex-flow-node ${selected ? 'selected' : ''}`}>
      <span className="node-splice llm" aria-hidden="true" />
      <span className="node-kind">CODEX / LLM</span>
      <strong>{data.model || '由 Codex 选择模型'}</strong>
      <p>{data.prompt || '连接提示词，或在检查器中输入任务'}</p>
      <small>{data.status || '通过本地待办运行'}</small>
      <Handle type="target" position={Position.Left} id="prompt" />
      <Handle type="source" position={Position.Right} id="text" />
    </article>
  );
}
