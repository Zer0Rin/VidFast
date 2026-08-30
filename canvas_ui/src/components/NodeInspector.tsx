import { useState } from 'react';

import type {
  CanvasNode,
  ComfyWorkflowSummary,
  ModelDefinition,
  ModelParameter,
  NativeLLMProvider,
  ParameterValue,
  VideoGenerationNode,
} from '../types';

interface NodeInspectorProps {
  node: CanvasNode;
  models: ModelDefinition[];
  comfyWorkflows?: ComfyWorkflowSummary[];
  comfyBaseUrls?: string[];
  llmProvider?: NativeLLMProvider;
  onImportComfyWorkflow?: (file: File) => Promise<ComfyWorkflowSummary>;
  onConfigureComfyUI?: (baseUrls: string[]) => Promise<string[]>;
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
  comfyWorkflows = [],
  comfyBaseUrls = ['http://127.0.0.1:8188'],
  llmProvider,
  onImportComfyWorkflow,
  onConfigureComfyUI,
  onUpdateNodeData,
  onCopy,
  onDelete,
}: NodeInspectorProps) {
  const [workflowImportError, setWorkflowImportError] = useState<string | null>(null);
  const [comfyConfigStatus, setComfyConfigStatus] = useState<string | null>(null);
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
            {node.type === 'llm' ? (
              <select value={node.data.model ?? ''}
                onChange={(event) => update({ model: event.target.value })}>
                <option value="">默认 · {llmProvider?.default_model || '未配置'}</option>
                {(llmProvider?.models ?? []).map((model) => (
                  <option key={model} value={model}>{model}</option>
                ))}
              </select>
            ) : (
              <input value={node.data.model ?? ''}
                placeholder="留空，由 Codex 选择"
                onChange={(event) => update({ model: event.target.value })} />
            )}
          </label>
          {node.type === 'llm' && (
            <>
              <label>系统要求
                <textarea
                  value={node.data.system_prompt ?? ''}
                  onChange={(event) => update({ system_prompt: event.target.value })}
                  rows={4}
                />
              </label>
              <label>温度
                <input type="number" min={0} max={2} step={0.1}
                  value={Number(node.data.parameters.temperature ?? 0.7)}
                  onChange={(event) => update({ parameters: {
                    ...node.data.parameters, temperature: Number(event.target.value),
                  } })} />
              </label>
              {node.data.output_text && (
                <label>最近一次输出
                  <textarea value={node.data.output_text} readOnly rows={7} />
                </label>
              )}
            </>
          )}
          <p>{node.type === 'llm'
            ? '点击节点上的“运行 LLM”可直接调用已配置平台；上方仍可交给 Codex。'
            : '生图节点当前通过上方 Codex 待办运行。'}</p>
        </>
      )}
      {node.type === 'comfyui' && (
        <>
          <label>本地工作流
            <select
              value={node.data.workflow_id ?? ''}
              onChange={(event) => {
                const workflow = comfyWorkflows.find(
                  (item) => item.id === event.target.value);
                update({
                  workflow_id: event.target.value,
                  parameters: workflow ? Object.fromEntries(
                    workflow.parameters.map((item) => [item.name, item.default])) : {},
                });
              }}
            >
              <option value="">请选择工作流</option>
              {comfyWorkflows.map((workflow) => (
                <option key={workflow.id} value={workflow.id}>
                  {workflow.name} · {workflow.asset_count} 个素材输入
                </option>
              ))}
            </select>
          </label>
          {(() => {
            const workflow = comfyWorkflows.find(
              (item) => item.id === node.data.workflow_id);
            if (!workflow) return null;
            return (
              <div className="parameter-stack" aria-label="ComfyUI 参数">
                {workflow.parameters.map((parameter) => (
                  parameter.type === 'boolean' ? (
                    <label className="parameter-toggle" key={parameter.name}>
                      <input type="checkbox"
                        checked={Boolean(node.data.parameters[parameter.name] ?? parameter.default)}
                        onChange={(event) => update({ parameters: {
                          ...node.data.parameters, [parameter.name]: event.target.checked,
                        } })} />
                      <span>{parameter.name}</span>
                    </label>
                  ) : (
                    <label key={parameter.name}>{parameter.name}
                      <input
                        type={parameter.type === 'text' ? 'text' : 'number'}
                        step={parameter.type === 'integer' ? 1 : 'any'}
                        min={parameter.min} max={parameter.max}
                        value={String(node.data.parameters[parameter.name] ?? parameter.default)}
                        onChange={(event) => update({ parameters: {
                          ...node.data.parameters,
                          [parameter.name]: parameter.type === 'text'
                            ? event.target.value : Number(event.target.value),
                        } })}
                      />
                    </label>
                  )
                ))}
              </div>
            );
          })()}
          {onImportComfyWorkflow && (
            <label className="workflow-import-button">导入 ComfyUI API 工作流 JSON
              <input type="file" accept="application/json,.json" onChange={(event) => {
                const file = event.target.files?.[0];
                if (!file) return;
                setWorkflowImportError(null);
                void onImportComfyWorkflow(file).then((workflow) => update({
                  workflow_id: workflow.id,
                  parameters: Object.fromEntries(
                    workflow.parameters.map((item) => [item.name, item.default])),
                })).catch((error: unknown) => setWorkflowImportError(
                  error instanceof Error ? error.message : '工作流导入失败'));
                event.target.value = '';
              }} />
            </label>
          )}
          {workflowImportError && <p role="alert">{workflowImportError}</p>}
          {onConfigureComfyUI && (
            <form className="comfy-config-form" onSubmit={(event) => {
              event.preventDefault();
              const form = new FormData(event.currentTarget);
              const baseUrls = String(form.get('base_urls') ?? '')
                .split(/[\n,]+/).map((item) => item.trim()).filter(Boolean);
              setComfyConfigStatus('正在保存…');
              void onConfigureComfyUI(baseUrls).then((saved) => {
                setComfyConfigStatus(`已保存 ${saved.length} 个本地地址`);
              }).catch((error: unknown) => setComfyConfigStatus(
                error instanceof Error ? error.message : 'ComfyUI 配置保存失败'));
            }}>
              <label>本地 ComfyUI 地址（每行一个）
                <textarea name="base_urls" rows={3}
                  defaultValue={comfyBaseUrls.join('\n')} />
              </label>
              <button type="submit">保存地址</button>
            </form>
          )}
          {comfyConfigStatus && <p role="status">{comfyConfigStatus}</p>}
          <p>接受 ComfyUI 的 API 格式导出；运行前会显示工作流、参数与素材摘要。</p>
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
