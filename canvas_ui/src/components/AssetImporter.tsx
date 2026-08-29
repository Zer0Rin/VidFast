import { useRef, useState, type DragEvent } from 'react';

import type { AssetNode, AssetRecord, Point } from '../types';

interface AssetImporterProps {
  projectId: string;
  upload: (projectId: string, file: File) => Promise<AssetRecord>;
  toCanvasPosition: (point: Point) => Point;
  onCreateNode: (node: AssetNode) => void;
}

export function AssetImporter({
  projectId,
  upload,
  toCanvasPosition,
  onCreateNode,
}: AssetImporterProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [recent, setRecent] = useState<AssetRecord[]>([]);

  async function importFiles(files: File[], origin: Point) {
    if (files.length === 0 || busy) return;
    setBusy(true);
    setError(null);
    const imported: AssetRecord[] = [];
    try {
      for (const [index, file] of files.entries()) {
        const asset = await upload(projectId, file);
        imported.push(asset);
        onCreateNode({
          id: `asset-${crypto.randomUUID()}`,
          type: 'asset',
          position: { x: origin.x + index * 30, y: origin.y + index * 30 },
          data: {
            asset_id: asset.id,
            display_name: asset.display_name,
            kind: asset.kind,
          },
        });
      }
      setRecent((items) => [...imported, ...items].slice(0, 3));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '素材导入失败');
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = '';
    }
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    const origin = toCanvasPosition({ x: event.clientX, y: event.clientY });
    void importFiles(Array.from(event.dataTransfer.files), origin);
  }

  return (
    <div
      className={`asset-importer ${busy ? 'busy' : ''}`}
      data-testid="asset-drop-zone"
      onDragOver={(event) => event.preventDefault()}
      onDrop={handleDrop}
    >
      <input
        ref={inputRef}
        id="asset-input"
        type="file"
        multiple
        accept="image/*,video/*,audio/*"
        aria-label="导入素材"
        onChange={(event) => {
          const origin = toCanvasPosition({
            x: window.innerWidth / 2,
            y: window.innerHeight / 2,
          });
          void importFiles(Array.from(event.target.files ?? []), origin);
        }}
      />
      <button type="button" disabled={busy} onClick={() => inputRef.current?.click()}>
        {busy ? '正在导入…' : '导入素材'}
      </button>
      <span>或拖入画布</span>
      {error && <p role="alert">{error}</p>}
      <div className="recent-assets" aria-hidden="true">
        {recent.map((asset) => {
          const source = `/api/canvas/assets/${encodeURIComponent(asset.id)}/content`;
          if (asset.kind === 'image') {
            return <img key={asset.id} data-testid={`asset-preview-${asset.id}`} src={source} alt="" />;
          }
          if (asset.kind === 'video') {
            return <video key={asset.id} data-testid={`asset-preview-${asset.id}`} src={source} muted />;
          }
          return <audio key={asset.id} data-testid={`asset-preview-${asset.id}`} src={source} />;
        })}
      </div>
    </div>
  );
}
