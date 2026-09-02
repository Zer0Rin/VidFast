import { Handle, Position, type NodeProps } from '@xyflow/react';
import { useContext } from 'react';
import type { LlmNode as LlmNodeType } from '../types';
import { GenerationRuntimeContext } from './VideoGenerationNode';

export function LlmNode({ id, data, selected }: NodeProps<LlmNodeType>) {
  const runtime = useContext(GenerationRuntimeContext);
  const status = runtime.statusByNode[id];
  return (
    <article className={`flow-node codex-flow-node ${selected ? 'selected' : ''}`}>
      <span className="node-splice llm" aria-hidden="true" />
      <span className="node-kind">LLM</span>
      <strong>{data.model || '由 Codex 选择模型'}</strong>
      <p>{data.prompt || '连接提示词，或在检查器中输入任务'}</p>
      <small>{status === 'running' ? '正在通过 VidFast 生成…'
        : '可直接运行，也可交给 Codex'}</small>
      <button className="node-run nodrag" type="button" disabled={status === 'running'}
        onClick={(event) => {
          event.stopPropagation();
          runtime.onRun(id);
        }}>运行 LLM</button>
      <Handle type="target" position={Position.Left} id="prompt" style={{ top: '42%' }} />
      <Handle type="target" position={Position.Left} id="reference_image" style={{ top: '72%' }} />
      <Handle type="source" position={Position.Right} id="text" />
    </article>
  );
}
