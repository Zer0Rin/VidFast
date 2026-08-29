import { Handle, Position, type NodeProps } from '@xyflow/react';
import type { ImageGenerationNode as ImageGenerationNodeType } from '../types';

export function ImageGenerationNode({ data, selected }: NodeProps<ImageGenerationNodeType>) {
  return (
    <article className={`flow-node codex-flow-node image-generation-node ${selected ? 'selected' : ''}`}>
      <span className="node-splice image-generation" aria-hidden="true" />
      <span className="node-kind">CODEX / IMAGE</span>
      <strong>{data.model || 'Codex 生图'}</strong>
      <p>{data.prompt || '描述要生成的画面'}</p>
      <small>{data.status || '结果进入受管素材库'}</small>
      <Handle type="target" position={Position.Left} id="prompt" style={{ top: '38%' }} />
      <Handle type="target" position={Position.Left} id="reference_image" style={{ top: '72%' }} />
      <Handle type="source" position={Position.Right} id="image" />
    </article>
  );
}
