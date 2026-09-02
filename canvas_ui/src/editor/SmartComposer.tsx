import type {
  AssetRecord, ComposerMode, NativeLLMProvider, SmartComposerState,
} from '../types';
import { useState } from 'react';

const MODES: Array<{ value: ComposerMode; label: string; note: string }> = [
  { value: 'codex_llm', label: 'LLM 文本', note: '由绑定的 Codex 任务完成推理与文本交付' },
  { value: 'codex_image', label: 'Codex 生图', note: '由绑定的 Codex 任务生图并写入交付目录' },
  { value: 'vidfast_llm', label: 'VidFast LLM', note: '直接调用下方配置的 LLM 平台并追加文本结果' },
  { value: 'vidfast_video', label: 'VidFast 视频', note: '生成前仍会显示费用摘要并要求确认' },
  { value: 'comfyui', label: '本地 ComfyUI', note: '只调用本机已配置的工作流' },
];

export const EMPTY_COMPOSER: SmartComposerState = {
  mode: 'codex_image', prompt: '', parameters: {}, selected_asset_ids: [],
};

export function SmartComposer({
  value, assets, llmProvider, onChange, onRunNativeLLM,
}: {
  value: SmartComposerState;
  assets: AssetRecord[];
  llmProvider?: NativeLLMProvider | undefined;
  onChange: (value: SmartComposerState) => void;
  onRunNativeLLM?: (() => Promise<void>) | undefined;
}) {
  const selectedMode = MODES.find((mode) => mode.value === value.mode)!;
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);

  async function runNative() {
    if (!onRunNativeLLM || running) return;
    setRunning(true);
    setRunError(null);
    try {
      await onRunNativeLLM();
    } catch (reason) {
      setRunError(reason instanceof Error ? reason.message : '原生 LLM 运行失败');
    } finally {
      setRunning(false);
    }
  }
  return (
    <aside className="smart-composer" aria-labelledby="smart-composer-title">
      <header>
        <span>SMART CANVAS</span>
        <h2 id="smart-composer-title">这次想完成什么？</h2>
        <p>一句需求可以交给 Codex 拆解；下方节点保留每一步和每次结果。</p>
      </header>
      <label>处理方式
        <select value={value.mode} onChange={(event) => {
          const mode = event.target.value as ComposerMode;
          onChange({
            ...value, mode,
            parameters: mode === 'vidfast_llm' ? {
              model: llmProvider?.default_model ?? '', temperature: 0.7,
            } : value.parameters,
            selected_asset_ids: mode === 'vidfast_llm'
              ? value.selected_asset_ids.filter((id) =>
                assets.find((asset) => asset.id === id)?.kind === 'image')
              : value.selected_asset_ids,
          });
        }}>
          {MODES.map((mode) => <option key={mode.value} value={mode.value}>{mode.label}</option>)}
        </select>
      </label>
      <small>{selectedMode.note}</small>
      <label>创作要求
        <textarea
          aria-label="创作要求"
          value={value.prompt}
          onChange={(event) => onChange({ ...value, prompt: event.target.value })}
        />
      </label>
      {value.mode === 'vidfast_llm' && (
        <div className="smart-llm-parameters">
          <label>LLM 模型
            <select value={String(value.parameters.model ?? '')} onChange={(event) => onChange({
              ...value, parameters: { ...value.parameters, model: event.target.value },
            })}>
              {(llmProvider?.models ?? []).map((model) => (
                <option key={model} value={model}>{model}</option>
              ))}
            </select>
          </label>
          <label>系统要求
            <textarea value={String(value.parameters.system_prompt ?? '')}
              onChange={(event) => onChange({
                ...value, parameters: {
                  ...value.parameters, system_prompt: event.target.value,
                },
              })} />
          </label>
          <label>温度
            <input type="number" min={0} max={2} step={0.1}
              value={Number(value.parameters.temperature ?? 0.7)}
              onChange={(event) => onChange({
                ...value, parameters: {
                  ...value.parameters, temperature: Number(event.target.value),
                },
              })} />
          </label>
          <button type="button" className="primary"
            disabled={running || !llmProvider?.configured || !value.prompt.trim()}
            onClick={() => void runNative()}>
            {running ? '正在生成…' : '使用 VidFast LLM'}
          </button>
          {!llmProvider?.configured && <p>请先在右侧展开“原生 LLM”完成配置。</p>}
          {runError && <p role="alert">{runError}</p>}
        </div>
      )}
      <fieldset>
        <legend>项目参考素材</legend>
        {assets.map((asset) => (
          <label key={asset.id}>
            <input
              type="checkbox"
              disabled={value.mode === 'vidfast_llm' && asset.kind !== 'image'}
              checked={value.selected_asset_ids.includes(asset.id)}
              onChange={(event) => onChange({
                ...value,
                selected_asset_ids: event.target.checked
                  ? [...value.selected_asset_ids, asset.id]
                  : value.selected_asset_ids.filter((id) => id !== asset.id),
              })}
            />
            <span>{asset.display_name}</span><small>{asset.kind}</small>
          </label>
        ))}
        {assets.length === 0 && <p>项目素材库为空，可以先把文件拖入画布。</p>}
      </fieldset>
      <footer>{value.mode === 'vidfast_llm'
        ? '直接运行只调用已配置的 LLM 平台；也可以随时改用右侧 Codex 待办。'
        : '保存后使用右侧“交给 Codex”；VidFast 不会自动唤醒 Codex。'}</footer>
    </aside>
  );
}
