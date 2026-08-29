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
  const label = node.type === 'video_generation'
    ? '视频生成'
    : node.type === 'prompt' ? '提示词' : node.type === 'asset' ? '素材' : '结果';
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
      {node.type === 'asset' && <p>{node.data.display_name ?? node.data.asset_id}</p>}
      {node.type === 'result' && (
        <p>运行 {node.data.run_id}<br />任务 {node.data.task_id}</p>
      )}
      <div className="inspector-actions">
        {node.type !== 'result' && <button type="button" onClick={onCopy}>创建副本</button>}
        <button className="danger" type="button" onClick={onDelete}>删除节点</button>
      </div>
    </div>
  );
}
