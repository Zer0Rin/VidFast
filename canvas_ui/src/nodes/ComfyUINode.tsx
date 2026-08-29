import { Handle, Position, type NodeProps } from '@xyflow/react';
import { useContext } from 'react';
import type { ComfyUINode as ComfyUINodeType } from '../types';
import { GenerationRuntimeContext } from './VideoGenerationNode';

export function ComfyUINode({ id, data, selected }: NodeProps<ComfyUINodeType>) {
  const runtime = useContext(GenerationRuntimeContext);
  const status = runtime.statusByNode[id];
  return (
    <article className={`flow-node comfy-flow-node ${selected ? 'selected' : ''}`}>
      <span className="node-splice comfy" aria-hidden="true" />
      <span className="node-kind">LOCAL / COMFYUI</span>
      <strong>{data.workflow_id || '选择本地工作流'}</strong>
      <p>{Object.keys(data.parameters).length} 个参数</p>
      <small>{status ? `最近任务 · ${status}` : data.status || '尚未运行'}</small>
      <button className="node-run nodrag" type="button" onClick={(event) => {
        event.stopPropagation();
        runtime.onRun(id);
      }}>运行</button>
      <Handle type="target" position={Position.Left} id="input" />
      <Handle type="source" position={Position.Right} id="output" />
    </article>
  );
}
