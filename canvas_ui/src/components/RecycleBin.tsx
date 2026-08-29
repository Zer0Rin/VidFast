import type { AssetRecord, CanvasRecord, Project } from '../types';

interface RecycleBinProps {
  open: boolean;
  projects: Project[];
  canvases: CanvasRecord[];
  assets: AssetRecord[];
  onClose: () => void;
  onRestoreProject: (id: string) => void;
  onPurgeProject: (id: string) => void;
  onRestoreCanvas: (id: string) => void;
  onPurgeCanvas: (id: string) => void;
  onRestoreAsset: (id: string) => void;
  onPurgeAsset: (id: string) => void;
}

function allowPermanentDelete(label: string) {
  return window.confirm(`永久删除“${label}”？此操作无法恢复。`);
}

export function RecycleBin(props: RecycleBinProps) {
  if (!props.open) return null;
  const empty = props.projects.length + props.canvases.length + props.assets.length === 0;
  return (
    <div className="dialog-backdrop" role="presentation">
      <section className="recycle-bin" role="dialog" aria-modal="true" aria-labelledby="recycle-title">
        <header><div><span>LOCAL RECOVERY</span><h2 id="recycle-title">回收站</h2></div><button type="button" onClick={props.onClose}>关闭</button></header>
        {empty && <p className="recycle-empty">回收站为空。</p>}
        {props.projects.length > 0 && <div className="recycle-section"><h3>项目</h3>{props.projects.map((item) => (
          <article key={item.id}><span><strong>{item.name}</strong><small>项目</small></span><div><button type="button" aria-label={`恢复项目 ${item.name}`} onClick={() => props.onRestoreProject(item.id)}>恢复</button><button type="button" aria-label={`永久删除项目 ${item.name}`} onClick={() => allowPermanentDelete(item.name) && props.onPurgeProject(item.id)}>永久删除</button></div></article>
        ))}</div>}
        {props.canvases.length > 0 && <div className="recycle-section"><h3>画布</h3>{props.canvases.map((item) => (
          <article key={item.id}><span><strong>{item.title}</strong><small>{item.kind === 'smart' ? '智能画布' : '普通画布'}</small></span><div><button type="button" aria-label={`恢复画布 ${item.title}`} onClick={() => props.onRestoreCanvas(item.id)}>恢复</button><button type="button" aria-label={`永久删除画布 ${item.title}`} onClick={() => allowPermanentDelete(item.title) && props.onPurgeCanvas(item.id)}>永久删除</button></div></article>
        ))}</div>}
        {props.assets.length > 0 && <div className="recycle-section"><h3>素材</h3>{props.assets.map((item) => (
          <article key={item.id}><span><strong>{item.display_name}</strong><small>{item.kind}</small></span><div><button type="button" aria-label={`恢复素材 ${item.display_name}`} onClick={() => props.onRestoreAsset(item.id)}>恢复</button><button type="button" aria-label={`永久删除素材 ${item.display_name}`} onClick={() => allowPermanentDelete(item.display_name) && props.onPurgeAsset(item.id)}>永久删除</button></div></article>
        ))}</div>}
      </section>
    </div>
  );
}
