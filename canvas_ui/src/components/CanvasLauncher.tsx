import { useState } from 'react';

import type { CanvasKind } from '../types';

interface CanvasLauncherProps {
  busy: boolean;
  onCreate: (kind: CanvasKind, title: string) => Promise<void>;
}

const choices: Array<{
  kind: CanvasKind;
  label: string;
  kicker: string;
  description: string;
}> = [
  {
    kind: 'classic',
    label: '新建普通画布',
    kicker: 'CLASSIC FLOW',
    description: '明确摆放节点和连线，适合精确控制素材、提示词与生成步骤。',
  },
  {
    kind: 'smart',
    label: '新建智能画布',
    kicker: 'CODEX FLOW',
    description: '用中央生成面板组织完整任务，再交给绑定的 Codex 对话处理。',
  },
];

export function CanvasLauncher({ busy, onCreate }: CanvasLauncherProps) {
  const [title, setTitle] = useState('');

  function create(kind: CanvasKind) {
    const fallback = kind === 'classic' ? '未命名普通画布' : '未命名智能画布';
    void onCreate(kind, title.trim() || fallback).then(() => setTitle(''));
  }

  return (
    <section className="canvas-launcher" aria-labelledby="canvas-launcher-title">
      <div className="launcher-copy">
        <span>下一步</span>
        <h2 id="canvas-launcher-title">选择画布的工作方式</h2>
        <p>两种画布共用项目素材和任务记录，之后也可以在同一项目中继续添加。</p>
      </div>
      <label className="canvas-title-field">
        画布标题
        <input
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          placeholder="新画布标题（可选）"
          maxLength={80}
        />
      </label>
      <div className="launcher-choices">
        {choices.map((choice) => (
          <button
            type="button"
            className={`launcher-choice ${choice.kind}`}
            key={choice.kind}
            aria-label={choice.label}
            disabled={busy}
            onClick={() => create(choice.kind)}
          >
            <span className="launcher-film" aria-hidden="true" />
            <small>{choice.kicker}</small>
            <strong>{choice.label}</strong>
            <p>{choice.description}</p>
            <b aria-hidden="true">→</b>
          </button>
        ))}
      </div>
    </section>
  );
}
