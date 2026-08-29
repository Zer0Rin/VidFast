import type { CanvasRecord } from '../types';

interface ConflictDialogProps {
  latest: CanvasRecord;
  busy: boolean;
  onRefreshRemote: () => void;
  onSaveCopy: () => void;
}

export function ConflictDialog({
  latest,
  busy,
  onRefreshRemote,
  onSaveCopy,
}: ConflictDialogProps) {
  return (
    <div className="dialog-backdrop" role="presentation">
      <section className="conflict-dialog" role="dialog" aria-modal="true" aria-labelledby="conflict-title">
        <span>保存冲突</span>
        <h2 id="conflict-title">这张画布已在别处更新</h2>
        <p>远端版本是第 {latest.revision} 版。你的本地草稿仍保留在当前窗口。</p>
        <div>
          <button type="button" onClick={onRefreshRemote} disabled={busy}>刷新远端版本</button>
          <button className="primary" type="button" onClick={onSaveCopy} disabled={busy}>
            另存为新画布
          </button>
        </div>
      </section>
    </div>
  );
}
