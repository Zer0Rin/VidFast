import { useState } from 'react';

import type { CanvasRecord, Project } from '../types';

interface ProjectBrowserProps {
  projects: Project[];
  canvases: CanvasRecord[];
  selectedCanvasId: string | null;
  busy: boolean;
  onCreateProject: (name: string) => Promise<void>;
  onRenameProject: (projectId: string, name: string) => Promise<void>;
  onCreateCanvas: (projectId: string, title: string) => Promise<void>;
  onSelectCanvas: (canvasId: string) => Promise<void>;
  onDuplicateCanvas: (canvasId: string) => Promise<void>;
  onTrashCanvas: (canvasId: string) => Promise<void>;
}

export function ProjectBrowser(props: ProjectBrowserProps) {
  const [projectName, setProjectName] = useState('');
  const [canvasTitle, setCanvasTitle] = useState('');
  const [projectId, setProjectId] = useState(props.projects[0]?.id ?? 'default');

  const visibleCanvases = props.canvases.filter((canvas) =>
    canvas.project_id === projectId);

  return (
    <aside className="project-rail" aria-label="项目与画布">
      <div className="rail-heading"><span>项目架</span><span>{props.canvases.length}</span></div>
      <label className="rail-select">
        当前项目
        <select value={projectId} onChange={(event) => setProjectId(event.target.value)}>
          {props.projects.map((project) => (
            <option key={project.id} value={project.id}>{project.name}</option>
          ))}
        </select>
      </label>
      <div className="rail-inline-form">
        <input value={projectName} onChange={(event) => setProjectName(event.target.value)} placeholder="新项目名称" maxLength={60} />
        <button type="button" disabled={props.busy || !projectName.trim()} onClick={() => {
          void props.onCreateProject(projectName.trim()).then(() => setProjectName(''));
        }}>新建</button>
      </div>
      <button className="rail-rename" type="button" disabled={props.busy} onClick={() => {
        const current = props.projects.find((project) => project.id === projectId);
        const name = window.prompt('项目新名称', current?.name ?? '');
        if (name?.trim()) void props.onRenameProject(projectId, name.trim());
      }}>重命名当前项目</button>
      <div className="rail-inline-form canvas-create">
        <input value={canvasTitle} onChange={(event) => setCanvasTitle(event.target.value)} placeholder="新画布标题" maxLength={80} />
        <button type="button" disabled={props.busy || !canvasTitle.trim()} onClick={() => {
          void props.onCreateCanvas(projectId, canvasTitle.trim()).then(() => setCanvasTitle(''));
        }}>创建</button>
      </div>
      <div className="canvas-list">
        {visibleCanvases.map((canvas) => (
          <div className={canvas.id === props.selectedCanvasId ? 'canvas-list-item selected' : 'canvas-list-item'} key={canvas.id}>
            <button type="button" onClick={() => void props.onSelectCanvas(canvas.id)}>
              <strong>{canvas.title}</strong><small>修订 {canvas.revision}</small>
            </button>
            <div>
              <button type="button" aria-label={`复制 ${canvas.title}`} onClick={() => void props.onDuplicateCanvas(canvas.id)}>⧉</button>
              <button type="button" aria-label={`移入回收站 ${canvas.title}`} onClick={() => void props.onTrashCanvas(canvas.id)}>×</button>
            </div>
          </div>
        ))}
        {visibleCanvases.length === 0 && <p className="rail-empty">这个项目还没有画布。</p>}
      </div>
    </aside>
  );
}
