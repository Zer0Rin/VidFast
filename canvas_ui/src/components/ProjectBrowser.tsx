import { useState } from 'react';

import type { CanvasRecord, Project } from '../types';

interface ProjectBrowserProps {
  projects: Project[];
  canvases: CanvasRecord[];
  selectedProjectId: string | null;
  busy: boolean;
  onShowProjects: () => Promise<void>;
  onSelectProject: (projectId: string) => Promise<void>;
  onCreateProject: (name: string) => Promise<void>;
}

export function ProjectBrowser({
  projects,
  canvases,
  selectedProjectId,
  busy,
  onShowProjects,
  onSelectProject,
  onCreateProject,
}: ProjectBrowserProps) {
  const [projectName, setProjectName] = useState('');

  return (
    <aside className="project-rail" aria-label="项目">
      <div className="rail-heading">
        <span>项目架</span>
        <span>{projects.length}</span>
      </div>
      <button
        className={selectedProjectId === null ? 'project-index-link selected' : 'project-index-link'}
        type="button"
        onClick={() => void onShowProjects()}
      >
        <span className="project-index" aria-hidden="true">ALL</span>
        <span><strong>所有项目</strong><small>选择或新建一个创作项目</small></span>
      </button>
      <div className="project-list">
        {projects.map((project, index) => {
          const count = canvases.filter((canvas) => canvas.project_id === project.id).length;
          return (
            <button
              className={project.id === selectedProjectId ? 'project-list-item selected' : 'project-list-item'}
              type="button"
              key={project.id}
              onClick={() => void onSelectProject(project.id)}
            >
              <span className="project-index" aria-hidden="true">
                {String(index + 1).padStart(2, '0')}
              </span>
              <span><strong>{project.name}</strong><small>{count} 张画布</small></span>
            </button>
          );
        })}
      </div>
      <div className="rail-inline-form project-create-form">
        <input
          value={projectName}
          onChange={(event) => setProjectName(event.target.value)}
          placeholder="新项目名称"
          maxLength={60}
        />
        <button
          type="button"
          disabled={busy || !projectName.trim()}
          onClick={() => {
            const name = projectName.trim();
            if (!name) return;
            void onCreateProject(name).then(() => setProjectName(''));
          }}
        >创建项目</button>
      </div>
    </aside>
  );
}
