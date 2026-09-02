import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from '../App';

const defaultProject = {
  id: 'default', name: '默认项目', created_at: 1, updated_at: 1, deleted_at: null,
};

function response(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('project navigation', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('enters a newly created empty project and offers both canvas types', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/canvas/bootstrap') {
        const headers = init?.headers as Record<string, string> | undefined;
        if (headers?.['X-VidFast-Session']) {
          return response({
            session_token: 'session-1', configured: false, base_url: '',
            models: [], projects: [defaultProject], canvases: [], assets: [], jobs: [],
          });
        }
        return response({
          session_token: 'session-1', configured: false, base_url: '', models: [],
        });
      }
      if (url === '/api/canvas/projects' && init?.method === 'POST') {
        return response({
          id: 'project-1', name: '镜头项目',
          created_at: 2, updated_at: 2, deleted_at: null,
        }, 201);
      }
      if (url === '/api/jobs') return response({ jobs: [] });
      throw new Error(`unexpected fetch: ${init?.method ?? 'GET'} ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<App />);

    expect(await screen.findByRole('heading', { name: '项目' })).toBeVisible();
    fireEvent.change(screen.getByPlaceholderText('新项目名称'), {
      target: { value: '镜头项目' },
    });
    fireEvent.click(screen.getByRole('button', { name: '创建项目' }));

    expect(await screen.findByRole('heading', { name: '镜头项目' })).toBeVisible();
    expect(screen.getByText('这个项目还没有画布')).toBeVisible();
    expect(screen.getByRole('button', { name: '新建普通画布' })).toBeVisible();
    expect(screen.getByRole('button', { name: '新建智能画布' })).toBeVisible();
    expect(localStorage.getItem('vidfast:last-project')).toBe('project-1');
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  });
});
