import { useRef, useState } from 'react';

import type { CanvasDocument, CanvasRecord } from '../types';
import { exportWorkflow, parseWorkflow } from './workflowTransfer';

interface WorkflowTransferProps {
  canvas: CanvasRecord;
  selectedIds: string[];
  onImport: (document: CanvasDocument) => void;
}

export function WorkflowTransfer({ canvas, selectedIds, onImport }: WorkflowTransferProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);

  function download() {
    const workflow = exportWorkflow(canvas, selectedIds);
    const blob = new Blob([
      JSON.stringify(workflow, null, 2),
    ], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = `${canvas.title.replace(/[^\p{L}\p{N}._-]+/gu, '-') || 'workflow'}.vidfast.json`;
    anchor.click();
    URL.revokeObjectURL(url);
  }

  async function importFile(file: File) {
    setError(null);
    try {
      const workflow = parseWorkflow(await file.text());
      onImport({
        title: workflow.title,
        nodes: workflow.nodes,
        edges: workflow.edges,
        viewport: workflow.viewport,
      });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '工作流导入失败');
    }
  }

  return (
    <div className="workflow-transfer">
      <button type="button" onClick={download}>导出{selectedIds.length ? '选择' : '工作流'}</button>
      <button type="button" onClick={() => inputRef.current?.click()}>导入工作流</button>
      <input
        ref={inputRef}
        type="file"
        accept="application/json,.json"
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
