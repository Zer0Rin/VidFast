import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ReactFlowProvider } from '@xyflow/react';
import type { ComponentProps } from 'react';

import { ResultNode } from './ResultNode';

describe('ResultNode', () => {
  it('renders Codex text as plain text rather than HTML', () => {
    const props = {
      id: 'r1', type: 'result', selected: false, dragging: false,
      data: {
        run_id: 'run-1', completed_at: 1, source: 'codex',
        output_kind: 'text', text: '<img src=x onerror=alert(1)>正常文本',
      },
    } as unknown as ComponentProps<typeof ResultNode>;
    const { container } = render(
      <ReactFlowProvider><ResultNode {...props} /></ReactFlowProvider>);
    expect(screen.getByText('<img src=x onerror=alert(1)>正常文本')).toBeVisible();
    expect(container.querySelector('img')).toBeNull();
  });

  it('uses only the managed asset content route for Codex images', () => {
    const props = {
      id: 'r2', type: 'result', selected: false, dragging: false,
      data: {
        run_id: 'run-2', completed_at: 1, source: 'codex',
        output_kind: 'image', asset_ids: ['asset-safe'], summary: '纸船',
      },
    } as unknown as ComponentProps<typeof ResultNode>;
    render(<ReactFlowProvider><ResultNode {...props} /></ReactFlowProvider>);
    expect(screen.getByRole('img', { name: '纸船' })).toHaveAttribute(
      'src', '/api/canvas/assets/asset-safe/content');
  });
});
