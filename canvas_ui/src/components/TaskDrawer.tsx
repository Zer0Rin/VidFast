import type {
  CodexDeliveryResult, CodexRequest, PublicJob,
} from '../types';
import { RecoveryInbox } from './RecoveryInbox';

const STATUS_LABEL: Record<string, string> = {
  queued: '排队中', submitting: '提交中', running: '生成中', downloading: '下载中',
  succeeded: '已完成', failed: '失败', download_failed: '下载失败',
  interrupted: '已中断', poll_error: '查询中断',
};

const ACTIVE = new Set(['queued', 'submitting', 'running', 'downloading']);

interface TaskDrawerProps {
  open: boolean;
  jobs: PublicJob[];
  codexRequests: CodexRequest[];
  unattachedResults: CodexDeliveryResult[];
  onClose: () => void;
  onRefresh: (jobId: string) => void;
  onDelete: (jobId: string) => void;
  onGoToCanvas: (job: PublicJob) => void;
  onGoToCodexCanvas: (request: CodexRequest) => void;
  onCancelCodex: (request: CodexRequest) => void;
}

export function TaskDrawer({
  open,
  jobs,
  codexRequests,
  unattachedResults,
  onClose,
  onRefresh,
  onDelete,
  onGoToCanvas,
  onGoToCodexCanvas,
  onCancelCodex,
}: TaskDrawerProps) {
  return (
    <aside className={`task-drawer ${open ? 'open' : ''}`} aria-hidden={!open}>
      <header><div><strong>全局任务</strong><span>{jobs.length + codexRequests.length} 条本地记录</span></div>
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
        {codexRequests.length > 0 && <h3 className="task-section-title">Codex 待办</h3>}
        {codexRequests.map((request) => (
          <article key={request.run_id} className={`task-row codex-task status-${request.status}`}>
            <div>
              <strong>{request.mode === 'codex_image' ? 'Codex 生图' : request.mode === 'codex_llm' ? 'Codex 文本' : 'Codex 工作流'}</strong>
              <span>{request.status === 'waiting_codex' ? '待 Codex 处理'
                : request.status === 'claimed' ? 'Codex 正在处理'
                  : request.status === 'imported' ? '结果已导入'
                    : request.status === 'quarantined' ? '交付已隔离'
                      : request.status === 'cancelled' ? '已取消' : '处理失败'}</span>
            </div>
            {request.error && <p className="task-error">{request.error}</p>}
            <footer>
              <button type="button" onClick={() => onGoToCodexCanvas(request)}>回到画布</button>
              {['waiting_codex', 'claimed', 'failed'].includes(request.status) && (
                <button type="button" onClick={() => onCancelCodex(request)}>取消待办</button>
              )}
            </footer>
          </article>
        ))}
        <RecoveryInbox results={unattachedResults} />
      </div>
    </aside>
  );
}
