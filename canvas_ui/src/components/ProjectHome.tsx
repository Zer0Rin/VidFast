import type { CanvasKind, CanvasRecord, Project, PublicJob } from '../types';
import { CanvasLauncher } from './CanvasLauncher';

interface ProjectHomeProps {
  project: Project | null;
  projects: Project[];
  canvases: CanvasRecord[];
  jobs: PublicJob[];
  busy: boolean;
  onOpenProject: (projectId: string) => Promise<void>;
  onCreateCanvas: (kind: CanvasKind, title: string) => Promise<void>;
  onOpenCanvas: (canvasId: string) => Promise<void>;
  onRenameProject: (projectId: string, name: string) => Promise<void>;
  onDuplicateCanvas: (canvasId: string) => Promise<void>;
  onTrashCanvas: (canvasId: string) => Promise<void>;
}

function kindLabel(kind: CanvasKind) {
  return kind === 'smart' ? '智能画布' : '普通画布';
}

export function ProjectHome(props: ProjectHomeProps) {
  if (!props.project) {
    return (
      <section className="project-home project-index-page" aria-labelledby="project-index-title">
        <header className="project-home-header">
          <div><span>VIDFAST WORKSPACE</span><h1 id="project-index-title">项目</h1></div>
          <p>项目保存画布、素材和任务。先选择一个项目，再进入对应的创作上下文。</p>
        </header>
        <div className="project-contact-sheet">
          {props.projects.map((project) => {
            const count = props.canvases.filter((canvas) => canvas.project_id === project.id).length;
            return (
              <button type="button" key={project.id} onClick={() => void props.onOpenProject(project.id)}>
                <span className="contact-strip" aria-hidden="true" />
                <small>{count} 张画布</small>
                <strong>{project.name}</strong>
                <b aria-hidden="true">打开项目 →</b>
              </button>
            );
          })}
        </div>
      </section>
    );
  }

  const canvases = props.canvases.filter(
    (canvas) => canvas.project_id === props.project?.id);
  const activeJobs = props.jobs.filter((job) =>
    job.canvas_id && canvases.some((canvas) => canvas.id === job.canvas_id) &&
    ['queued', 'submitting', 'running', 'downloading'].includes(job.status ?? '')).length;

  return (
    <section className="project-home" aria-labelledby="project-home-title">
      <header className="project-home-header">
        <div>
          <span>PROJECT / {props.project.id === 'default' ? 'DEFAULT' : 'LOCAL'}</span>
          <h1 id="project-home-title">{props.project.name}</h1>
        </div>
        <div className="project-summary">
          <span><strong>{canvases.length}</strong>画布</span>
          <span><strong>{activeJobs}</strong>进行中</span>
          <button type="button" onClick={() => {
            const name = window.prompt('项目新名称', props.project?.name ?? '');
            if (name?.trim()) void props.onRenameProject(props.project!.id, name.trim());
          }}>重命名项目</button>
        </div>
      </header>

      {canvases.length === 0 ? (
        <div className="project-empty-copy">
          <span className="splice-sample" aria-hidden="true" />
          <strong>这个项目还没有画布</strong>
          <p>创建画布后，它会像一段长期对话一样保存当前工作流和每次生成结果。</p>
        </div>
      ) : (
        <div className="canvas-card-grid" aria-label="项目画布">
          {canvases.map((canvas) => (
            <article className={`canvas-card ${canvas.kind}`} key={canvas.id}>
              <button className="canvas-card-open" type="button" onClick={() => void props.onOpenCanvas(canvas.id)}>
                <span>{kindLabel(canvas.kind)}</span>
                <strong>{canvas.title}</strong>
                <small>{canvas.nodes.length} 个节点 · 修订 {canvas.revision}</small>
              </button>
              <footer>
                <button type="button" onClick={() => void props.onDuplicateCanvas(canvas.id)}>复制</button>
                <button type="button" onClick={() => void props.onTrashCanvas(canvas.id)}>移入回收站</button>
              </footer>
            </article>
          ))}
        </div>
      )}

      <CanvasLauncher busy={props.busy} onCreate={props.onCreateCanvas} />
    </section>
  );
}
