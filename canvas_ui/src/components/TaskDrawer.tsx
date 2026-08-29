import type { PublicJob } from '../types';

const STATUS_LABEL: Record<string, string> = {
  queued: '排队中', submitting: '提交中', running: '生成中', downloading: '下载中',
  succeeded: '已完成', failed: '失败', download_failed: '下载失败',
  interrupted: '已中断', poll_error: '查询中断',
};

const ACTIVE = new Set(['queued', 'submitting', 'running', 'downloading']);

interface TaskDrawerProps {
  open: boolean;
  jobs: PublicJob[];
  onClose: () => void;
  onRefresh: (jobId: string) => void;
  onDelete: (jobId: string) => void;
  onGoToCanvas: (job: PublicJob) => void;
}

export function TaskDrawer({
  open,
  jobs,
  onClose,
  onRefresh,
  onDelete,
  onGoToCanvas,
}: TaskDrawerProps) {
  return (
    <aside className={`task-drawer ${open ? 'open' : ''}`} aria-hidden={!open}>
      <header><div><strong>全局任务</strong><span>{jobs.length} 条本地记录</span></div>
        <button type="button" onClick={onClose}>关闭</button></header>
      <div className="task-list">
        {jobs.map((job) => {
          const status = job.status ?? 'unknown';
          return (
            <article key={job.id} className={`task-row status-${status}`}>
              <div><strong>{job.model ?? '未知模型'}</strong>
                <span>{job.source === 'canvas' ? '画布任务' : '快速生成'} · {STATUS_LABEL[status] ?? status}</span></div>
              {job.prompt && <p>{job.prompt}</p>}
              {job.error && <p className="task-error">{job.error}</p>}
              <footer>
                {job.source === 'canvas' && job.canvas_id && job.node_id && (
                  <button type="button" onClick={() => onGoToCanvas(job)}>回到画布</button>
                )}
                {!ACTIVE.has(status) && status !== 'succeeded' &&
                    (job.task_id || job.source_url) && (
                  <button type="button" onClick={() => onRefresh(job.id)}>重新查询</button>
                )}
                {!ACTIVE.has(status) && (
                  <button type="button" onClick={() => onDelete(job.id)}>删除记录</button>
                )}
              </footer>
            </article>
          );
        })}
        {jobs.length === 0 && <p className="task-empty">还没有生成任务。</p>}
      </div>
    </aside>
  );
}
