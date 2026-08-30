import { useEffect, useMemo, useState, type FormEvent } from 'react';

import type { NativeLLMConfigInput, NativeLLMProvider } from '../types';

export function NativeLLMPanel({
  provider, onSave,
}: {
  provider: NativeLLMProvider;
  onSave: (config: NativeLLMConfigInput) => Promise<NativeLLMProvider>;
}) {
  const [name, setName] = useState(provider.name);
  const [baseUrl, setBaseUrl] = useState(provider.base_url);
  const [modelsText, setModelsText] = useState(provider.models.join('\n'));
  const [defaultModel, setDefaultModel] = useState(provider.default_model);
  const [apiKey, setApiKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const models = useMemo(() => Array.from(new Set(
    modelsText.split(/[,\n]/).map((item) => item.trim()).filter(Boolean),
  )), [modelsText]);

  useEffect(() => {
    setName(provider.name);
    setBaseUrl(provider.base_url);
    setModelsText(provider.models.join('\n'));
    setDefaultModel(provider.default_model);
  }, [provider]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await onSave({
        name, base_url: baseUrl, models,
        default_model: defaultModel || models[0] || '', api_key: apiKey,
      });
      setApiKey('');
      setNotice('配置已保存');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'LLM 配置保存失败');
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="native-llm-panel">
      <summary>
        <span>原生 LLM</span>
        <small>{provider.configured ? '已配置' : '未配置'}</small>
      </summary>
      <form onSubmit={(event) => void submit(event)}>
        <p>供 VidFast 直接运行 LLM；不会经过 Codex。</p>
        <label>平台名称
          <input value={name} onChange={(event) => setName(event.target.value)} />
        </label>
        <label>Base URL
          <input value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)} />
        </label>
        <label>聊天模型
          <textarea rows={3} value={modelsText} onChange={(event) => {
            const value = event.target.value;
            const next = Array.from(new Set(
              value.split(/[,\n]/).map((item) => item.trim()).filter(Boolean),
            ));
            setModelsText(value);
            if (!next.includes(defaultModel)) setDefaultModel(next[0] ?? '');
          }} />
        </label>
        <label>默认模型
          <select value={defaultModel} onChange={(event) => setDefaultModel(event.target.value)}>
            {models.length === 0 && <option value="">请先填写模型</option>}
            {models.map((model) => <option key={model} value={model}>{model}</option>)}
          </select>
        </label>
        <label>API Key
          <input
            type="password"
            aria-label="API Key"
            value={apiKey}
            onChange={(event) => setApiKey(event.target.value)}
            autoComplete="new-password"
          />
          <small>{provider.configured ? '留空可保留钥匙串中的现有 Key' : '首次配置必须填写'}</small>
        </label>
        <button type="submit" disabled={busy || models.length === 0}>
          {busy ? '保存中…' : '保存 LLM 配置'}
        </button>
        {notice && <p role="status">{notice}</p>}
        {error && <p role="alert">{error}</p>}
      </form>
    </details>
  );
}
