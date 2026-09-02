import { useMemo, useState } from 'react';

import type { AssetKind, AssetRecord, Project } from '../types';

interface AssetLibraryProps {
  projectId: string;
  projects: Project[];
  assets: AssetRecord[];
  busy: boolean;
  onUpload: (file: File) => Promise<void>;
  onRename: (assetId: string, displayName: string) => Promise<void>;
  onMove: (assetId: string, projectId: string) => Promise<void>;
  onTrash: (assetId: string) => Promise<void>;
}

const kindLabels: Record<AssetKind, string> = {
  image: '图片', video: '视频', audio: '音频',
};

export function AssetLibrary(props: AssetLibraryProps) {
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState<AssetKind | 'all'>('all');
  const visible = useMemo(() => {
    const term = query.trim().toLocaleLowerCase();
    return props.assets.filter((asset) =>
      asset.project_id === props.projectId &&
      (kind === 'all' || asset.kind === kind) &&
      (!term || asset.display_name.toLocaleLowerCase().includes(term)));
  }, [props.assets, props.projectId, query, kind]);

  return (
    <section className="asset-library" aria-labelledby="asset-library-title">
      <header>
        <div><span>PROJECT ASSETS</span><h2 id="asset-library-title">项目素材</h2></div>
        <label className="asset-upload-button">
          导入素材
          <input
            type="file"
            accept="image/*,video/*,audio/*"
            disabled={props.busy}
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) void props.onUpload(file);
              event.target.value = '';
            }}
          />
        </label>
      </header>
      <div className="asset-library-filters">
        <input
          type="search"
          aria-label="搜索项目素材"
          placeholder="搜索素材"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <select aria-label="素材类型" value={kind} onChange={(event) => setKind(event.target.value as AssetKind | 'all')}>
          <option value="all">全部类型</option>
          <option value="image">图片</option>
          <option value="video">视频</option>
          <option value="audio">音频</option>
        </select>
      </div>
      {visible.length === 0 ? (
        <p className="asset-library-empty">还没有符合条件的素材。导入后可拖入任意画布。</p>
      ) : (
        <div className="asset-grid">
          {visible.map((asset) => (
            <article
              key={asset.id}
              draggable
              onDragStart={(event) => {
                event.dataTransfer.effectAllowed = 'copy';
                event.dataTransfer.setData('application/x-vidfast-asset-id', asset.id);
              }}
            >
              <div className={`asset-thumb ${asset.kind}`}>
                {asset.kind === 'image'
                  ? <img src={`/api/canvas/assets/${encodeURIComponent(asset.id)}/content`} alt="" />
                  : <span aria-hidden="true">{asset.kind === 'video' ? '▶' : '♪'}</span>}
              </div>
              <strong>{asset.display_name}</strong>
              <small>{kindLabels[asset.kind]} · {Math.max(1, Math.round(asset.size / 1024))} KB</small>
              <footer>
                <button type="button" onClick={() => {
                  const name = window.prompt('素材新名称', asset.display_name);
                  if (name?.trim()) void props.onRename(asset.id, name.trim());
                }}>重命名</button>
                {props.projects.length > 1 && (
                  <select
                    aria-label={`移动 ${asset.display_name}`}
                    value={asset.project_id}
                    onChange={(event) => void props.onMove(asset.id, event.target.value)}
                  >
                    {props.projects.map((project) => (
                      <option key={project.id} value={project.id}>{project.name}</option>
                    ))}
                  </select>
                )}
                <button type="button" onClick={() => void props.onTrash(asset.id)}>回收</button>
              </footer>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
