import type { RunConfirmation } from '../state/runController';

interface ConfirmRunDialogProps {
  confirmation: RunConfirmation;
  submitting: boolean;
  error: string | null;
  onConfirm: () => void;
  onCancel: () => void;
}

function bytes(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1024 / 1024).toFixed(1)} MB`;
}

export function ConfirmRunDialog({
  confirmation,
  submitting,
  error,
  onConfirm,
  onCancel,
}: ConfirmRunDialogProps) {
  const { prepared } = confirmation;
  const { summary } = prepared;
  const isComfy = prepared.snapshot.kind === 'comfyui';
  return (
    <div className="dialog-backdrop" role="presentation">
      <section className="run-dialog" role="dialog" aria-modal="true" aria-labelledby="run-dialog-title">
        <span>{isComfy ? '本地任务确认' : '付费任务确认'}</span>
        <h2 id="run-dialog-title">确认本次生成快照</h2>
        <p className="run-dialog-model">{summary.model}</p>
        <dl>
          <div><dt>提示词</dt><dd>{summary.prompt}</dd></div>
          {Object.entries(summary.parameters).map(([name, value]) => (
            <div key={name}><dt>{name}</dt><dd>{String(value)}</dd></div>
          ))}
        </dl>
        {summary.assets.length > 0 && (
          <div className="run-summary-section">
            <strong>输入素材</strong>
            {summary.assets.map((asset, index) => (
              <p key={`${asset.label}-${index}`}>{asset.label} · {asset.name} · {asset.role}</p>
            ))}
          </div>
        )}
        {summary.media_reports.length > 0 && (
          <div className="run-summary-section">
            <strong>素材检查</strong>
            {summary.media_reports.map((report, index) => (
              <p key={`${report.label}-${index}`}>
                {report.label} · {report.mime_type} · {bytes(report.size)}
              </p>
            ))}
          </div>
        )}
        <div className="run-warning-box">
          {summary.warnings.map((warning) => <p key={warning}>{warning}</p>)}
          <p>预计额外图片费用：{summary.estimated_extra_image_cost || 0}</p>
        </div>
        {error && <p className="run-dialog-error" role="alert">{error}</p>}
        <div className="run-dialog-actions">
          <button type="button" disabled={submitting} onClick={onCancel}>返回修改</button>
          <button className="primary" type="button" disabled={submitting} onClick={onConfirm}>
            {submitting ? '正在提交…' : isComfy ? '确认并运行' : '确认并生成'}
          </button>
        </div>
      </section>
    </div>
  );
}
