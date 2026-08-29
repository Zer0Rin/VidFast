import type {
  CanvasNode,
  ModelDefinition,
  ModelParameter,
  ParameterValue,
  VideoGenerationNode,
} from '../types';

interface NodeInspectorProps {
  node: CanvasNode;
  models: ModelDefinition[];
  onUpdateNodeData: (nodeId: string, data: Record<string, unknown>) => void;
  onCopy: () => void;
  onDelete: () => void;
}

export function defaultParameters(model: ModelDefinition): Record<string, ParameterValue> {
  return Object.fromEntries(
    model.parameters.map((parameter) => [parameter.name, parameter.default]));
}

function ParameterControl({
  parameter,
  value,
  onChange,
}: {
  parameter: ModelParameter;
  value: ParameterValue;
  onChange: (value: ParameterValue) => void;
}) {
  if (parameter.type === 'boolean') {
    return (
      <label className="parameter-toggle">
        <input
          type="checkbox"
          checked={Boolean(value)}
          onChange={(event) => onChange(event.target.checked)}
        />
        <span>{parameter.label}</span>
      </label>
    );
  }
  if (parameter.type === 'select') {
    return (
      <label>{parameter.label}
        <select value={String(value)} onChange={(event) => onChange(event.target.value)}>
          {(parameter.options ?? []).map((option) => (
            <option key={option} value={option}>{option}</option>
          ))}
        </select>
      </label>
    );
  }
  if (parameter.type === 'textarea') {
    return (
      <label>{parameter.label}
        <textarea value={String(value)} onChange={(event) => onChange(event.target.value)} />
      </label>
    );
  }
  return (
    <label>{parameter.label}
      <input
        type={parameter.type === 'integer' ? 'number' : 'text'}
        value={value as string | number}
        min={parameter.min}
        max={parameter.max}
        step={parameter.type === 'integer' ? 1 : undefined}
        onChange={(event) => onChange(
          parameter.type === 'integer' ? Number(event.target.value) : event.target.value)}
      />
    </label>
  );
}

function GenerationFields({
  node,
  models,
  update,
}: {
  node: VideoGenerationNode;
  models: ModelDefinition[];
  update: (data: Record<string, unknown>) => void;
}) {
  const model = models.find((item) => item.id === node.data.model_id) ?? models[0];
  if (!model) return <p>没有可用模型。</p>;
  return (
    <>
      <label>模型
        <select value={model.id} onChange={(event) => {
          const selected = models.find((item) => item.id === event.target.value);
          if (selected) {
            update({ model_id: selected.id, parameters: defaultParameters(selected) });
          }
        }}>
          {models.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select>
      </label>
      <div className="parameter-stack">
        {model.parameters.map((parameter) => (
          <ParameterControl
            key={parameter.name}
            parameter={parameter}
            value={node.data.parameters[parameter.name] ?? parameter.default}
            onChange={(value) => update({
              parameters: { ...node.data.parameters, [parameter.name]: value },
            })}
          />
        ))}
      </div>
      <div className="asset-limits" aria-label="模型素材限制">
        {(['image', 'video', 'audio'] as const).map((kind) => (
          <span key={kind}>
            {kind === 'image' ? '图片' : kind === 'video' ? '视频' : '音频'} ≤ {model.assets[kind].max_count}
          </span>
        ))}
      </div>
    </>
  );
}

export function NodeInspector({
  node,
  models,
  onUpdateNodeData,
  onCopy,
  onDelete,
}: NodeInspectorProps) {
  const labels = {
    asset: '素材', prompt: '提示词', llm: 'LLM',
    image_generation: '生图', video_generation: '视频生成',
    comfyui: 'ComfyUI', group: '分组', loop: '循环', result: '结果',
  } as const;
  const label = labels[node.type];
  const update = (data: Record<string, unknown>) => onUpdateNodeData(node.id, data);
  return (
    <div className="node-summary">
      <h2>{label}</h2>
      <code>{node.id}</code>
      {node.type === 'prompt' && (
        <label>镜头描述
          <textarea
            value={node.data.text}
            onChange={(event) => update({ text: event.target.value })}
            rows={8}
          />
        </label>
      )}
      {node.type === 'video_generation' && (
        <GenerationFields node={node} models={models} update={update} />
      )}
      {(node.type === 'llm' || node.type === 'image_generation') && (
        <>
          <label>节点提示
            <textarea
              value={node.data.prompt}
              onChange={(event) => update({ prompt: event.target.value })}
              rows={7}
            />
          </label>
          <label>模型偏好
            <input
              value={node.data.model ?? ''}
              placeholder="留空，由 Codex 选择"
              onChange={(event) => update({ model: event.target.value })}
            />
          </label>
          {node.type === 'llm' && (
            <label>系统要求
              <textarea
                value={node.data.system_prompt ?? ''}
                onChange={(event) => update({ system_prompt: event.target.value })}
                rows={4}
              />
            </label>
          )}
          <p>运行时只创建本地 Codex 待办；请使用上方“交给 Codex”。</p>
        </>
      )}
      {node.type === 'comfyui' && (
        <>
          <label>本地工作流 ID
            <input
              value={node.data.workflow_id ?? ''}
              placeholder="例如 upscale_portrait"
              onChange={(event) => update({ workflow_id: event.target.value })}
            />
          </label>
          <p>ComfyUI 只连接本机服务，运行前会显示工作流与参数摘要。</p>
        </>
      )}
      {node.type === 'group' && (
        <>
          <label>分组名称
            <input value={node.data.label ?? ''}
              onChange={(event) => update({ label: event.target.value })} />
          </label>
          <label>颜色
            <select value={node.data.color ?? 'blue'}
              onChange={(event) => update({ color: event.target.value })}>
              <option value="blue">蓝灰</option>
              <option value="amber">琥珀</option>
              <option value="green">绿色</option>
            </select>
          </label>
        </>
      )}
      {node.type === 'loop' && (
        <>
          <label>循环名称
            <input value={node.data.label ?? ''}
              onChange={(event) => update({ label: event.target.value })} />
          </label>
          <label>最大次数
            <input type="number" min={1} max={20} value={node.data.iterations}
              onChange={(event) => update({ iterations: Number(event.target.value) })} />
          </label>
        </>
      )}
      {node.type === 'asset' && <p>{node.data.display_name ?? node.data.asset_id}</p>}
      {node.type === 'result' && (
        <p>运行 {node.data.run_id}<br />
          {node.data.summary ?? (node.data.task_id ? `任务 ${node.data.task_id}` : '结果已入库')}</p>
      )}
      <div className="inspector-actions">
        {node.type !== 'result' && <button type="button" onClick={onCopy}>创建副本</button>}
        <button className="danger" type="button" onClick={onDelete}>删除节点</button>
      </div>
    </div>
  );
}
