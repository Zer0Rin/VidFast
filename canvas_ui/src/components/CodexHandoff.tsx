import { useMemo, useState } from 'react';

import type {
  CanvasRecord, CodexRequest, CodexRequestMode,
} from '../types';

const STATUS_LABEL: Record<CodexRequest['status'], string> = {
  waiting_codex: '待 Codex 处理',
  claimed: 'Codex 正在处理',
  failed: '处理失败',
  cancelled: '已取消',
  quarantined: '交付已隔离',
  imported: '结果已导入',
};

interface CodexHandoffProps {
  canvas: CanvasRecord;
  selectedNodeIds: string[];
  requests: CodexRequest[];
  onCreate: (mode: CodexRequestMode, nodeIds: string[]) => Promise<CodexRequest>;
  onCancel: (runId: string) => Promise<void>;
}

export function CodexHandoff({
  canvas, selectedNodeIds, requests, onCreate, onCancel,
}: CodexHandoffProps) {
  const initialMode = canvas.kind === 'smart' &&
    ['codex_llm', 'codex_image'].includes(canvas.composer?.mode ?? '')
    ? canvas.composer!.mode as CodexRequestMode
    : 'codex_image';
  const [mode, setMode] = useState<CodexRequestMode>(initialMode);
  const [localRequest, setLocalRequest] = useState<CodexRequest | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const current = useMemo(() => {
    const values = localRequest
      ? [localRequest, ...requests.filter((item) => item.run_id !== localRequest.run_id)]
      : requests;
    return values.find((item) => !['cancelled'].includes(item.status)) ?? values[0];
  }, [localRequest, requests]);

  async function create() {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const nodeIds = selectedNodeIds.length
        ? selectedNodeIds
        : canvas.nodes.map((node) => node.id);
      const created = await onCreate(mode, nodeIds);
      setLocalRequest(created);
      setNotice('回到绑定的 Codex 任务并输入“处理待办”');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '无法创建本地待办');
    } finally {
      setBusy(false);
    }
  }

  async function cancel() {
    if (!current || busy) return;
    setBusy(true);
    setError(null);
    try {
      await onCancel(current.run_id);
      setLocalRequest({ ...current, status: 'cancelled' });
      setNotice('待办已取消；Codex 之后写入的迟到交付不会进入画布。');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '无法取消待办');
    } finally {
      setBusy(false);
    }
  }

  async function copyBindingPrompt() {
    const text = [
      `这是 VidFast 画布 ${canvas.id} 对应的长期 Codex 任务。`,
      '用户说“处理待办”时，请用 VidFast MCP 调用 list_pending_requests，',
      '领取待办并按返回的 delivery_directory 写交付，READY 最后创建，',
      '然后调用 publish_delivery。不要调用或反向代理另一个 Codex。',
    ].join('');
    try {
      await navigator.clipboard.writeText(text);
      setNotice('绑定提示已复制；请粘贴到对应 Codex 任务。');
    } catch {
      setError('浏览器未允许复制，请手动在 Codex 任务中输入“处理待办”。');
    }
  }

  return (
    <section className="codex-handoff" aria-labelledby="codex-handoff-title">
      <span>CODEX / LOCAL MAILBOX</span>
      <h3 id="codex-handoff-title">交给 Codex</h3>
      <p>这里只创建本地待办，不会打开、唤醒或代理 Codex。</p>
      <label>
        处理方式
        <select value={mode} onChange={(event) => setMode(
          event.target.value as CodexRequestMode)}>
          <option value="codex_image">生图</option>
          <option value="codex_llm">LLM 文本</option>
          <option value="workflow">完整工作流</option>
        </select>
      </label>
      <div className="codex-handoff-actions">
        <button type="button" className="primary" disabled={busy} onClick={() => void create()}>
          {busy ? '正在写入…' : '交给 Codex'}
        </button>
        <button type="button" disabled={busy} onClick={() => void copyBindingPrompt()}>
          复制绑定提示
        </button>
      </div>
      {current && (
        <div className={`codex-request-status status-${current.status}`}>
          <strong>{STATUS_LABEL[current.status]}</strong>
          <code>{current.run_id}</code>
          {current.error && <p>{current.error}</p>}
          {['waiting_codex', 'claimed', 'failed'].includes(current.status) && (
            <button type="button" disabled={busy} onClick={() => void cancel()}>
              取消待办
            </button>
          )}
        </div>
      )}
      {notice && <p className="codex-handoff-notice" role="status">{notice}</p>}
      {error && <p className="codex-handoff-error" role="alert">{error}</p>}
    </section>
  );
}
