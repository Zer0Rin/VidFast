import { Handle, Position, type NodeProps } from '@xyflow/react';
import type { LoopNode as LoopNodeType } from '../types';

export function LoopNode({ data, selected }: NodeProps<LoopNodeType>) {
  return (
    <article className={`flow-node loop-flow-node ${selected ? 'selected' : ''}`}>
      <span className="node-splice loop" aria-hidden="true" />
      <span className="node-kind">FINITE LOOP</span>
      <strong>{data.label || '有限循环'}</strong>
      <p>最多执行 {data.iterations} 次</p>
      <small>循环不会自动提交付费任务</small>
      <Handle type="target" position={Position.Left} id="input" />
      <Handle type="source" position={Position.Right} id="output" />
    </article>
  );
}
