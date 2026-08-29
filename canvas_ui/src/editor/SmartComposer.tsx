import type {
  AssetRecord, ComposerMode, SmartComposerState,
} from '../types';

const MODES: Array<{ value: ComposerMode; label: string; note: string }> = [
  { value: 'codex_llm', label: 'LLM 文本', note: '由绑定的 Codex 任务完成推理与文本交付' },
  { value: 'codex_image', label: 'Codex 生图', note: '由绑定的 Codex 任务生图并写入交付目录' },
  { value: 'vidfast_video', label: 'VidFast 视频', note: '生成前仍会显示费用摘要并要求确认' },
  { value: 'comfyui', label: '本地 ComfyUI', note: '只调用本机已配置的工作流' },
];

export const EMPTY_COMPOSER: SmartComposerState = {
  mode: 'codex_image', prompt: '', parameters: {}, selected_asset_ids: [],
};

export function SmartComposer({
  value, assets, onChange,
}: {
  value: SmartComposerState;
  assets: AssetRecord[];
  onChange: (value: SmartComposerState) => void;
}) {
  const selectedMode = MODES.find((mode) => mode.value === value.mode)!;
  return (
    <aside className="smart-composer" aria-labelledby="smart-composer-title">
      <header>
        <span>SMART CANVAS</span>
        <h2 id="smart-composer-title">这次想完成什么？</h2>
        <p>一句需求可以交给 Codex 拆解；下方节点保留每一步和每次结果。</p>
      </header>
      <label>处理方式
        <select value={value.mode} onChange={(event) => onChange({
          ...value, mode: event.target.value as ComposerMode,
        })}>
          {MODES.map((mode) => <option key={mode.value} value={mode.value}>{mode.label}</option>)}
        </select>
      </label>
      <small>{selectedMode.note}</small>
      <label>创作要求
        <textarea
          aria-label="创作要求"
          value={value.prompt}
          placeholder="例如：根据角色参考图，先整理三种镜头方案，再生成雨夜街道上的纸船画面。"
          onChange={(event) => onChange({ ...value, prompt: event.target.value })}
        />
      </label>
      <fieldset>
        <legend>项目参考素材</legend>
        {assets.map((asset) => (
          <label key={asset.id}>
            <input
              type="checkbox"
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
      <footer>保存后使用右侧“交给 Codex”；VidFast 不会自动唤醒 Codex。</footer>
    </aside>
  );
}
