import type { NodeProps } from '@xyflow/react';
import type { GroupNode as GroupNodeType } from '../types';

export function GroupNode({ data, selected }: NodeProps<GroupNodeType>) {
  return (
    <article className={`flow-node group-flow-node color-${data.color || 'blue'} ${selected ? 'selected' : ''}`}>
      <span className="node-kind">GROUP</span>
      <strong>{data.label || '未命名分组'}</strong>
      <small>用于标记一个制作阶段</small>
    </article>
  );
}
