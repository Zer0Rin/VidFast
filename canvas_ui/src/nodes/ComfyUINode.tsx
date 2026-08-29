import { Handle, Position, type NodeProps } from '@xyflow/react';
import type { ComfyUINode as ComfyUINodeType } from '../types';

export function ComfyUINode({ data, selected }: NodeProps<ComfyUINodeType>) {
  return (
    <article className={`flow-node comfy-flow-node ${selected ? 'selected' : ''}`}>
      <span className="node-splice comfy" aria-hidden="true" />
      <span className="node-kind">LOCAL / COMFYUI</span>
      <strong>{data.workflow_id || '选择本地工作流'}</strong>
      <p>{Object.keys(data.parameters).length} 个参数</p>
      <small>{data.status || '尚未运行'}</small>
      <Handle type="target" position={Position.Left} id="input" />
      <Handle type="source" position={Position.Right} id="output" />
    </article>
  );
}
