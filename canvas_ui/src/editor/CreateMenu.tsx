import type { NodeType } from '../types';

export const CREATE_NODE_OPTIONS: Array<{ type: NodeType; label: string }> = [
  { type: 'prompt', label: '提示词' },
  { type: 'llm', label: 'LLM' },
  { type: 'image_generation', label: '生图' },
  { type: 'video_generation', label: '视频生成' },
  { type: 'comfyui', label: 'ComfyUI' },
  { type: 'loop', label: '循环' },
  { type: 'group', label: '分组' },
];

export function CreateMenu({ onCreate }: { onCreate: (type: NodeType) => void }) {
  return (
    <label className="create-menu">
      <span className="sr-only">新增节点</span>
      <select aria-label="新增节点" defaultValue="" onChange={(event) => {
        if (event.target.value) onCreate(event.target.value as NodeType);
        event.target.value = '';
      }}>
        <option value="" disabled>＋ 节点</option>
        {CREATE_NODE_OPTIONS.map((option) => (
          <option key={option.type} value={option.type}>{option.label}</option>
        ))}
      </select>
    </label>
  );
}

export function PaneCreateMenu({
  position,
  onCreate,
  onClose,
}: {
  position: { x: number; y: number };
  onCreate: (type: NodeType) => void;
  onClose: () => void;
}) {
  return (
    <div
      className="pane-create-menu"
      role="menu"
      aria-label="新增节点"
      style={{ left: position.x, top: position.y }}
      onPointerDown={(event) => event.stopPropagation()}
    >
      <header>
        <span>添加到画布</span>
        <button type="button" onClick={onClose}>关闭</button>
      </header>
      <div>
        {CREATE_NODE_OPTIONS.map((option) => (
          <button key={option.type} type="button" role="menuitem" onClick={() => {
            onCreate(option.type);
            onClose();
          }}>{option.label}</button>
        ))}
      </div>
    </div>
  );
}
