import { useRef, useState } from 'react';

import type { CanvasDocument, CanvasRecord } from '../types';
import { exportWorkflow, parseWorkflow } from './workflowTransfer';

interface WorkflowTransferProps {
  canvas: CanvasRecord;
  selectedIds: string[];
  onImport: (document: CanvasDocument) => void;
  onExportPackage: (workflow: Record<string, unknown>) => Promise<Blob>;
  onImportPackage: (file: File) => Promise<CanvasDocument>;
}

function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}

export function WorkflowTransfer({
  canvas, selectedIds, onImport, onExportPackage, onImportPackage,
}: WorkflowTransferProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);

  function download() {
    const workflow = exportWorkflow(canvas, selectedIds);
    const blob = new Blob([
      JSON.stringify(workflow, null, 2),
    ], { type: 'application/json' });
    saveBlob(blob, `${canvas.title.replace(/[^\p{L}\p{N}._-]+/gu, '-') || 'workflow'}.vidfast.json`);
  }

  async function downloadPackage() {
    setError(null);
    try {
      const blob = await onExportPackage(
        exportWorkflow(canvas, selectedIds) as unknown as Record<string, unknown>);
      saveBlob(blob, `${canvas.title.replace(/[^\p{L}\p{N}._-]+/gu, '-') || 'workflow'}.vidfast.zip`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'ZIP 工作流导出失败');
    }
  }

  async function importFile(file: File) {
    setError(null);
    try {
      if (/\.zip$/i.test(file.name) || file.type === 'application/zip') {
        onImport(await onImportPackage(file));
      } else {
        const workflow = parseWorkflow(await file.text());
        onImport({
          title: workflow.title,
          nodes: workflow.nodes,
          edges: workflow.edges,
          viewport: workflow.viewport,
        });
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '工作流导入失败');
    }
  }

  return (
    <div className="workflow-transfer">
      <button type="button" onClick={download}>导出 JSON</button>
      <button type="button" onClick={() => void downloadPackage()}>导出 ZIP</button>
      <button type="button" onClick={() => inputRef.current?.click()}>导入工作流</button>
      <input
        ref={inputRef}
        type="file"
        accept="application/json,application/zip,.json,.zip"
        aria-label="选择工作流文件"
        onChange={(event) => {
          const file = event.target.files?.[0];
          if (file) void importFile(file);
          event.target.value = '';
        }}
      />
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
