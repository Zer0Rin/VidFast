import type { AssetRecord } from '../types';
import { CanvasWorkspace, type CanvasWorkspaceProps } from './CanvasWorkspace';
import { EMPTY_COMPOSER, SmartComposer } from './SmartComposer';

export function SmartCanvas({
  assets, llmProvider, onRunSmartLLM, ...workspace
}: CanvasWorkspaceProps & { assets: AssetRecord[] }) {
  const composer = workspace.canvas.composer ?? EMPTY_COMPOSER;
  return (
    <div className="smart-canvas-layout">
      <SmartComposer
        value={composer}
        assets={assets.filter((asset) =>
          asset.project_id === workspace.canvas.project_id && asset.deleted_at === null)}
        llmProvider={llmProvider}
        onRunNativeLLM={onRunSmartLLM}
        onChange={(next) => workspace.onChange({
          ...workspace.canvas, composer: next,
        }, { recordHistory: true })}
      />
      <CanvasWorkspace {...workspace} llmProvider={llmProvider} />
    </div>
  );
}
