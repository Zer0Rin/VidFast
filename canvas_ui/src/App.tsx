import { useEffect, useMemo, useState } from 'react';

import { CanvasApi, CanvasApiError } from './api';
import type { CanvasBootstrap } from './types';

type LoadState =
  | { status: 'loading' }
  | { status: 'failed'; message: string }
  | { status: 'ready'; bootstrap: CanvasBootstrap };

export function App() {
  const [state, setState] = useState<LoadState>({ status: 'loading' });
  const [tasksOpen, setTasksOpen] = useState(false);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const publicBootstrap = await CanvasApi.bootstrap();
        const api = new CanvasApi(publicBootstrap.session_token);
        const bootstrap = await api.bootstrapPrivate();
        if (active) {
          setState({ status: 'ready', bootstrap });
        }
      } catch (error) {
        if (active) {
          setState({
            status: 'failed',
            message: error instanceof CanvasApiError
              ? error.message
              : '无法读取本地画布数据',
          });
        }
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, []);

  const counts = useMemo(() => {
    if (state.status !== 'ready') {
      return { projects: 0, canvases: 0, jobs: 0 };
    }
    return {
      projects: state.bootstrap.projects?.length ?? 0,
      canvases: state.bootstrap.canvases?.length ?? 0,
      jobs: state.bootstrap.jobs?.length ?? 0,
    };
  }, [state]);

  return (
    <div className="canvas-app">
      <header className="canvas-header">
        <a className="brand" href="/" aria-label="VidFast 快速生成">
          <span className="brand-mark" aria-hidden="true">VF</span>
          <span>视频工作台</span>
        </a>
        <nav className="workspace-tabs" aria-label="工作区">
          <a href="/">快速生成</a>
          <a href="/canvas/" aria-current="page">画布</a>
        </nav>
        <span className="save-indicator" role="status">
          <i aria-hidden="true" /> 本地工作区
        </span>
        <button
          className="task-drawer-button"
          type="button"
          aria-expanded={tasksOpen}
          onClick={() => setTasksOpen((open) => !open)}
        >
          任务 <strong>{counts.jobs}</strong>
        </button>
      </header>

      <main className="canvas-shell">
        <aside className="project-rail" aria-label="项目与画布">
          <div className="rail-heading">
            <span>项目架</span>
            <button type="button" aria-label="新建项目">＋</button>
          </div>
          {state.status === 'ready' ? (
            <>
              <div className="rail-metric">
                <strong>{counts.canvases}</strong>
                <span>张画布 · {counts.projects} 个项目</span>
              </div>
              <div className="project-placeholder">
                <span className="project-index">A</span>
                <div>
                  <strong>{state.bootstrap.projects?.[0]?.name ?? '默认项目'}</strong>
                  <small>选择一张画布开始编排</small>
                </div>
              </div>
            </>
          ) : (
            <div className="rail-skeleton" aria-hidden="true" />
          )}
        </aside>

        <section className="canvas-stage" aria-label="节点画布">
          <div className="stage-toolbar">
            <div>
              <span className="stage-kicker">未命名画布</span>
              <h1>镜头编排台</h1>
            </div>
            <div className="stage-tools" aria-label="画布工具">
              <button type="button">素材</button>
              <button type="button">提示词</button>
              <button type="button">视频生成</button>
            </div>
          </div>
          <div className="canvas-surface">
            {state.status === 'loading' && (
              <div className="canvas-message" role="status">
                <span className="splice-loader" aria-hidden="true" />
                <strong>正在装载画布</strong>
                <p>读取本地项目、素材与任务记录…</p>
              </div>
            )}
            {state.status === 'failed' && (
              <div className="canvas-message error" role="alert">
                <strong>画布暂时无法打开</strong>
                <p>{state.message}</p>
                <button type="button" onClick={() => window.location.reload()}>
                  重新载入
                </button>
              </div>
            )}
            {state.status === 'ready' && (
              <div className="canvas-message empty">
                <span className="splice-sample" aria-hidden="true" />
                <strong>把第一段素材放到这里</strong>
                <p>素材与提示词连接后不会自动运行，只有点击生成节点才会预检并确认。</p>
                <button type="button">导入素材</button>
              </div>
            )}
          </div>
        </section>

        <aside className="inspector-rail" aria-label="节点检查器">
          <span className="inspector-kicker">检查器</span>
          <h2>尚未选择节点</h2>
          <p>选中素材、提示词、生成或结果节点后，在这里查看和修改它。</p>
          <dl>
            <div><dt>执行方式</dt><dd>仅手动</dd></div>
            <div><dt>任务记录</dt><dd>全局共享</dd></div>
            <div><dt>素材位置</dt><dd>本地受管</dd></div>
          </dl>
        </aside>
      </main>

      <aside className={`task-drawer ${tasksOpen ? 'open' : ''}`} aria-hidden={!tasksOpen}>
        <div><strong>全局任务</strong><span>{counts.jobs} 条本地记录</span></div>
        <button type="button" onClick={() => setTasksOpen(false)}>关闭</button>
      </aside>
    </div>
  );
}
