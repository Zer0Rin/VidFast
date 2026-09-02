import type { CodexDeliveryResult } from '../types';

export function RecoveryInbox({ results }: { results: CodexDeliveryResult[] }) {
  if (results.length === 0) return null;
  return (
    <section className="recovery-inbox" aria-labelledby="recovery-title">
      <header>
        <div><span>RECOVERY</span><strong id="recovery-title">未挂接结果</strong></div>
        <b>{results.length}</b>
      </header>
      {results.map((result) => (
        <article key={result.run_id}>
          <strong>{result.summary || 'Codex 结果已安全导入'}</strong>
          <span>{result.asset_ids.length
            ? `${result.asset_ids.length} 个素材已安全入库`
            : '文本结果已安全保存'}</span>
          <code>{result.run_id}</code>
        </article>
      ))}
    </section>
  );
}
