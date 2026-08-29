import { Handle, Position, type NodeProps } from '@xyflow/react';
import { createContext, useContext } from 'react';

import type { VideoGenerationNode as VideoGenerationNodeType } from '../types';

const INPUTS = [
  ['prompt', '提示词'],
  ['reference_image', '参考图'],
  ['first_frame', '首帧'],
  ['last_frame', '尾帧'],
  ['reference_video', '视频'],
  ['reference_audio', '音频'],
] as const;

export interface GenerationRuntime {
  onRun: (nodeId: string) => void;
  statusByNode: Record<string, string>;
}

export const GenerationRuntimeContext = createContext<GenerationRuntime>({
  onRun: () => undefined,
  statusByNode: {},
});

export function VideoGenerationNode({
  id,
  data,
  selected,
}: NodeProps<VideoGenerationNodeType>) {
  const runtime = useContext(GenerationRuntimeContext);
  const status = runtime.statusByNode[id];
  return (
    <article className={`flow-node generation-flow-node ${selected ? 'selected' : ''}`}>
      <span className="node-splice generation" aria-hidden="true" />
      <span className="node-kind">视频生成</span>
      <strong>{data.model_id}</strong>
      <small>{status ? `最近任务 · ${status}` : '连线不会自动运行'}</small>
      <button className="node-run nodrag" type="button" onClick={(event) => {
        event.stopPropagation();
        runtime.onRun(id);
      }}>生成</button>
      <div className="node-port-list" aria-hidden="true">
        {INPUTS.map(([id, label], index) => (
          <span key={id} style={{ top: 51 + index * 16 }}>
            <Handle type="target" position={Position.Left} id={id} />
            {label}
          </span>
        ))}
      </div>
      <Handle type="source" position={Position.Right} id="video_result" />
    </article>
  );
}
