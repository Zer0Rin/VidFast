import { afterEach, describe, expect, it, vi } from 'vitest';

import { CanvasApi, CanvasApiError } from './api';


function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}


describe('CanvasApi', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('sends session-bound JSON when creating a project', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({
      id: 'p1', name: 'P', created_at: 1, updated_at: 1, deleted_at: null,
    }, 201));
    vi.stubGlobal('fetch', fetchMock);

    const result = await new CanvasApi('session-1').createProject('P');

    expect(result.id).toBe('p1');
    expect(fetchMock).toHaveBeenCalledOnce();
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/canvas/projects');
    expect(init.method).toBe('POST');
    expect(init.headers).toEqual({
      'Content-Type': 'application/json',
      'X-VidFast-Session': 'session-1',
    });
    expect(init.body).toBe('{"name":"P"}');
  });

  it('sends the selected canvas kind when creating a canvas', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({
      schema_version: 2, id: 'c1', project_id: 'p1', title: '智能分镜',
      kind: 'smart', codex_binding: {
        status: 'unbound', prompt_version: 1, last_handoff_at: null,
      },
      composer: null, revision: 0, nodes: [], edges: [],
      viewport: { x: 0, y: 0, zoom: 1 },
      created_at: 1, updated_at: 1, deleted_at: null,
    }, 201));
    vi.stubGlobal('fetch', fetchMock);

    const result = await new CanvasApi('session-1').createCanvas(
      'p1', '智能分镜', 'smart');

    expect(result.kind).toBe('smart');
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/canvas/canvases');
    expect(init.method).toBe('POST');
    expect(init.body).toBe(
      '{"project_id":"p1","title":"智能分镜","kind":"smart"}');
  });

  it('preserves the latest safe canvas on a revision conflict', async () => {
    const latest = {
      schema_version: 2 as const,
      id: 'c1', project_id: 'default', title: 'remote', revision: 2,
      kind: 'classic' as const,
      codex_binding: {
        status: 'unbound' as const, prompt_version: 1, last_handoff_at: null,
      },
      composer: null,
      nodes: [], edges: [], viewport: { x: 0, y: 0, zoom: 1 },
      created_at: 1, updated_at: 2, deleted_at: null,
    };
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      error: {
        code: 'canvas_conflict', message: '画布已更新', latest,
      },
    }, 409)));

    const api = new CanvasApi('session-1');
    const request = api.saveCanvas('c1', 1, {
      title: 'local', nodes: [], edges: [],
      viewport: { x: 0, y: 0, zoom: 1 },
    });

    await expect(request).rejects.toMatchObject({
      code: 'canvas_conflict', status: 409, latest,
    } satisfies Partial<CanvasApiError>);
  });

  it('maps the browser confirmation name to the backend single-use token field', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({
      job_id: 'job1', run_id: 'run1', status: 'queued',
    }, 202));
    vi.stubGlobal('fetch', fetchMock);
    const snapshot = {
      schema_version: 1 as const,
      canvas_id: 'c1', node_id: 'gen1', run_id: 'run1', canvas_revision: 1,
      model: 'seedance-2.0', prompt: 'p', parameters: {}, save_name: 'v', assets: [],
    };

    await new CanvasApi('session-1').submitRun({
      confirmation_token: 'confirm-1', snapshot,
    });

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({ token: 'confirm-1', snapshot });
  });

  it('lists explicit recycle-bin collections', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(jsonResponse({ projects: [] }))
      .mockResolvedValueOnce(jsonResponse({ canvases: [] }))
      .mockResolvedValueOnce(jsonResponse({ assets: [] }));
    vi.stubGlobal('fetch', fetchMock);
    const api = new CanvasApi('session-1');

    await api.listProjects(true);
    await api.listCanvases('p1', true);
    await api.listAssets('p1', true);

    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual([
      '/api/canvas/projects?deleted=true',
      '/api/canvas/canvases?project_id=p1&deleted=true',
      '/api/canvas/assets?project_id=p1&deleted=true',
    ]);
  });

  it('sends revision-safe canvas lifecycle changes', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => jsonResponse({}));
    vi.stubGlobal('fetch', fetchMock);
    const api = new CanvasApi('session-1');

    await api.renameCanvas('c1', 4, '新标题');
    await api.moveCanvas('c1', 5, 'p2');

    expect(fetchMock.mock.calls.map((call) => [call[0], JSON.parse(
      String((call[1] as RequestInit).body))])).toEqual([
      ['/api/canvas/canvases/c1/rename', { base_revision: 4, title: '新标题' }],
      ['/api/canvas/canvases/c1/move', { base_revision: 5, project_id: 'p2' }],
    ]);
  });

  it('sends structured graph patches with an idempotency key', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({}));
    vi.stubGlobal('fetch', fetchMock);

    await new CanvasApi('session-1').patchCanvas('c1', 7, [
      { op: 'move_nodes', positions: { n1: { x: 4, y: 5 } } },
    ], 'patch-1');

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/canvas/canvases/c1/patch');
    expect(JSON.parse(String(init.body))).toEqual({
      base_revision: 7,
      operations: [{ op: 'move_nodes', positions: { n1: { x: 4, y: 5 } } }],
      idempotency_key: 'patch-1',
    });
  });

  it('creates a Codex request without any Codex endpoint or credential', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({}));
    vi.stubGlobal('fetch', fetchMock);

    await new CanvasApi('session-1').createCodexRequest({
      canvas_id: 'c1', node_ids: ['n1'], mode: 'codex_image', base_revision: 4,
    });

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/canvas/codex/requests');
    expect(JSON.parse(String(init.body))).toEqual({
      canvas_id: 'c1', node_ids: ['n1'], mode: 'codex_image', base_revision: 4,
    });
    expect(String(init.body).toLowerCase()).not.toMatch(/api_key|token|codex_url/);
  });

  it('configures and runs the native LLM through session-bound canvas routes', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(jsonResponse({ configured: true }))
      .mockResolvedValueOnce(jsonResponse({
        run_id: 'run-1', result_node_id: 'result-1', text: '回复',
        model: 'demo-chat', usage: null, canvas: { id: 'c1', revision: 2 },
      }));
    vi.stubGlobal('fetch', fetchMock);
    const api = new CanvasApi('session-1');
    const config = {
      name: '团队 LLM', base_url: 'https://llm.example/v1',
      models: ['demo-chat'], default_model: 'demo-chat', api_key: 'secret',
    };

    await api.configureNativeLLM(config);
    const result = await api.runNativeLLM('c1', 'llm-1');

    expect(result.text).toBe('回复');
    expect(fetchMock.mock.calls.map((call) => [
      call[0], (call[1] as RequestInit).method,
      JSON.parse(String((call[1] as RequestInit).body)),
    ])).toEqual([
      ['/api/canvas/llm/config', 'PUT', config],
      ['/api/canvas/llm/run', 'POST', { canvas_id: 'c1', node_id: 'llm-1' }],
    ]);
  });
});
