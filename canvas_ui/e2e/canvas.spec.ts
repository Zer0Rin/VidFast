import { expect, test, type Locator, type Page } from '@playwright/test';
import { readFileSync } from 'node:fs';

async function connect(page: Page, source: Locator, target: Locator) {
  await expect(source).toBeVisible();
  await expect(target).toBeVisible();
  const sourceId = await source.evaluate(
    (element) => element.closest('.react-flow__node')?.getAttribute('data-id'));
  const targetId = await target.evaluate(
    (element) => element.closest('.react-flow__node')?.getAttribute('data-id'));
  if (!sourceId || !targetId) throw new Error('React Flow handle has no node id');
  const expectedEdge = page.getByRole(
    'group', { name: `Edge from ${sourceId} to ${targetId}` });
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const from = await source.boundingBox();
    const to = await target.boundingBox();
    if (!from || !to) throw new Error('React Flow handle has no bounding box');
    await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
    await page.mouse.down();
    await page.mouse.move(to.x + to.width / 2, to.y + to.height / 2, { steps: 8 });
    await page.mouse.up();
    try {
      await expect(expectedEdge).toBeVisible({ timeout: 1_500 });
      return;
    } catch (error) {
      if (attempt === 1) throw error;
    }
  }
}

async function confirmAndObserveTask(page: Page, expectedResultCount: number) {
  await page.locator('.generation-flow-node').getByRole('button', { name: '生成' }).click();
  await expect(page.getByRole('dialog', { name: '确认本次生成快照' })).toBeVisible();
  const before = await page.request.get('/api/jobs');
  expect((await before.json()).jobs).toHaveLength(expectedResultCount - 1);
  await page.getByRole('button', { name: '确认并生成' }).click();

  const drawerButton = page.getByRole('button', { name: /任务/ });
  await drawerButton.click();
  await expect(page.getByText('排队中')).toBeVisible();
  const queuedResponse = await page.request.get('/api/jobs');
  const queuedJobs = (await queuedResponse.json()).jobs as Array<{ id: string }>;
  const jobId = queuedJobs[0]?.id;
  if (!jobId) throw new Error('fake queued job was not listed');
  await page.request.get(`/api/jobs/${jobId}`);
  await expect(page.getByText('生成中')).toBeVisible({ timeout: 10_000 });
  await page.request.get(`/api/jobs/${jobId}`);
  await expect(page.getByText('已完成')).toBeVisible({ timeout: 10_000 });
  await page.getByRole('button', { name: '关闭' }).click();
  await expect(page.locator('.react-flow__node-result')).toHaveCount(
    expectedResultCount, { timeout: 10_000 });
}

test('canvas survives reload and reconciles distinct paid runs through the fake provider', async ({ page }) => {
  test.setTimeout(60_000);
  const pageErrors: string[] = [];
  page.on('pageerror', (error) => pageErrors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') pageErrors.push(message.text());
  });
  await page.goto('/canvas/');
  await expect(page.getByRole('link', { name: '快速生成', exact: true })).toHaveAttribute('href', '/');

  await expect(page.getByRole('heading', { name: '项目' })).toBeVisible();
  await page.getByPlaceholder('新项目名称').fill('浏览器验收项目');
  await page.getByRole('button', { name: '创建项目' }).click();
  await expect(page.getByRole('heading', { name: '浏览器验收项目' })).toBeVisible();
  await page.getByLabel('画布标题').fill('浏览器验收画布');
  await page.getByRole('button', { name: '新建普通画布' }).click();
  await expect(page.locator('.flow-toolbar').getByText('浏览器验收画布')).toBeVisible();

  await page.setViewportSize({ width: 790, height: 755 });
  await page.getByRole('button', { name: '快捷键' }).click();
  const shortcutDialog = page.getByRole('dialog', { name: '画布快捷键' });
  await expect(shortcutDialog).toContainText('双击空白处');
  await expect(shortcutDialog).toContainText('删除选中节点或连线');
  await shortcutDialog.getByRole('button', { name: '关闭' }).click();
  await page.locator('.react-flow__pane').dblclick({ position: { x: 100, y: 260 } });
  const paneCreateMenu = page.getByRole('menu', { name: '新增节点' });
  await expect(paneCreateMenu).toBeVisible();
  await paneCreateMenu.getByRole('menuitem', { name: '提示词' }).click();
  const disposablePrompt = page.locator('.react-flow__node-prompt');
  const saveStatus = page.getByRole('status');
  await expect(saveStatus).toHaveText('有未保存更改');
  await expect(saveStatus).toHaveText('已保存', { timeout: 5_000 });
  let savesDuringDrag = 0;
  page.on('request', (request) => {
    if (request.method() === 'PUT' && request.url().includes('/api/canvas/canvases/')) {
      savesDuringDrag += 1;
    }
  });
  const promptBox = await disposablePrompt.boundingBox();
  if (!promptBox) throw new Error('Prompt node has no bounding box');
  await page.mouse.move(promptBox.x + 70, promptBox.y + 18);
  await page.mouse.down();
  await page.mouse.move(promptBox.x + 130, promptBox.y + 58, { steps: 6 });
  await page.waitForTimeout(700);
  const draggedPromptBox = await disposablePrompt.boundingBox();
  expect(draggedPromptBox?.x).toBeGreaterThan(promptBox.x + 40);
  await expect(disposablePrompt.getByText('在检查器中输入镜头描述')).toBeVisible();
  await expect(saveStatus).toHaveText('已保存');
  expect(savesDuringDrag).toBe(0);
  await page.mouse.up();
  await expect.poll(() => savesDuringDrag).toBe(1);
  await expect(saveStatus).toHaveText('已保存', { timeout: 5_000 });
  const savesBeforeViewport = savesDuringDrag;
  await page.locator('.react-flow__controls-zoomin').click();
  const zoomedTransform = await page.locator('.react-flow__viewport').getAttribute('style');
  expect(zoomedTransform).toContain('scale(');
  await expect.poll(() => savesDuringDrag).toBe(savesBeforeViewport + 1);
  await expect(saveStatus).toHaveText('已保存', { timeout: 5_000 });
  await page.reload();
  await expect(page.locator('.react-flow__viewport')).toHaveAttribute('style', zoomedTransform!);
  expect(pageErrors).toEqual([]);
  await expect(page.getByRole('complementary', { name: '节点检查器' })).toBeVisible();
  await expect(page.locator('.flow-toolbar').getByRole(
    'button', { name: '删除选择' })).toBeVisible();
  await page.locator('.react-flow__node-prompt').click();
  await page.locator('.flow-toolbar').getByRole('button', { name: '删除选择' }).click();
  await expect(page.locator('.react-flow__node-prompt')).toHaveCount(0);
  await page.setViewportSize({ width: 1280, height: 720 });

  await page.locator('.native-llm-panel summary').click();
  await page.getByRole('textbox', { name: '平台名称' }).fill('E2E LLM');
  await page.getByRole('textbox', { name: 'Base URL' }).fill('http://127.0.0.1:18766/v1');
  await page.getByRole('textbox', { name: '聊天模型' }).fill('fake-llm');
  await page.getByLabel('API Key').fill('fake-secret');
  await page.getByRole('button', { name: '保存 LLM 配置' }).click();
  await expect(page.locator('.native-llm-panel').getByRole('status')).toHaveText('配置已保存');

  const fixture = readFileSync(new URL('./fixtures/reference.png.b64', import.meta.url), 'utf8').trim();
  await page.getByLabel('导入素材').setInputFiles({
    name: 'reference.png',
    mimeType: 'image/png',
    buffer: Buffer.from(fixture, 'base64'),
  });
  await expect(page.locator('.react-flow__node-asset')).toHaveCount(1);

  await page.getByLabel('新增节点').selectOption('prompt');
  await page.getByLabel('新增节点').selectOption('video_generation');
  await page.locator('.react-flow__node-prompt').click();
  await page.getByRole('textbox', { name: '镜头描述' }).fill('蓝色纸片缓慢旋转，镜头固定');

  await connect(
    page,
    page.locator('.react-flow__node-prompt .react-flow__handle[data-handleid="output"]'),
    page.locator('.react-flow__node-video_generation .react-flow__handle[data-handleid="prompt"]'),
  );
  await connect(
    page,
    page.locator('.react-flow__node-asset .react-flow__handle[data-handleid="output"]'),
    page.locator('.react-flow__node-video_generation .react-flow__handle[data-handleid="reference_image"]'),
  );
  await expect(page.locator('.react-flow__edge')).toHaveCount(2);

  const deleteSelection = page.locator('.flow-toolbar').getByRole(
    'button', { name: '删除选择' });
  await page.locator('.react-flow__pane').click({ position: { x: 24, y: 300 } });
  await expect(deleteSelection).toBeDisabled();
  await page.locator('.react-flow__edge').first().evaluate((element) => {
    element.dispatchEvent(new MouseEvent('click', { bubbles: true }));
  });
  await expect(page.locator('.react-flow__node.selected')).toHaveCount(0);
  await expect(page.locator('.react-flow__edge.selected')).toHaveCount(1);
  await expect(deleteSelection).toBeEnabled();
  await deleteSelection.click();
  await expect(page.locator('.react-flow__edge')).toHaveCount(1);
  await page.getByRole('button', { name: '撤销' }).click();
  await expect(page.locator('.react-flow__edge')).toHaveCount(2);

  await confirmAndObserveTask(page, 1);
  const firstVideo = page.locator('.react-flow__node-result video');
  await expect(firstVideo).toHaveCount(1);
  expect(await firstVideo.getAttribute('src')).toMatch(/^\/media\/[A-Za-z0-9_-]+$/);

  await page.reload();
  await expect(page.locator('.flow-toolbar').getByText('浏览器验收画布')).toBeVisible();
  await expect(page.locator('.react-flow__node-result')).toHaveCount(1);

  await confirmAndObserveTask(page, 2);
  const resultIds = await page.locator('.react-flow__node-result').evaluateAll(
    (nodes) => nodes.map((node) => node.getAttribute('data-id')));
  expect(new Set(resultIds).size).toBe(2);

  const sessionToken = await page.evaluate(async () => {
    const response = await fetch('/api/canvas/bootstrap');
    return (await response.json() as { session_token: string }).session_token;
  });
  const workflowResponse = await page.request.post('/api/canvas/comfyui/workflows', {
    headers: { 'X-VidFast-Session': sessionToken },
    data: {
      schema_version: 1, id: 'e2e_comfy', name: 'E2E Comfy',
      prompt: {
        '3': { class_type: 'LoadImage', inputs: { image: 'reference.png' } },
        '4': { class_type: 'KSampler', inputs: { steps: 20, image: ['3', 0] } },
        '9': { class_type: 'SaveImage', inputs: { images: ['4', 0] } },
      },
      bindings: {
        input_image: { node_id: '3', input: 'image', type: 'asset', kind: 'image' },
        steps: { node_id: '4', input: 'steps', type: 'integer', min: 1, max: 50 },
      },
    },
  });
  expect(workflowResponse.status()).toBe(201);
  await page.reload();
  await page.getByLabel('新增节点').selectOption('comfyui');
  const comfyNode = page.locator('.react-flow__node-comfyui');
  await comfyNode.click();
  await page.getByRole('combobox', { name: '本地工作流' }).selectOption('e2e_comfy');
  await connect(
    page,
    page.locator('.react-flow__node-asset .react-flow__handle[data-handleid="output"]'),
    comfyNode.locator('.react-flow__handle[data-handleid="input"]'),
  );
  await comfyNode.getByRole('button', { name: '运行' }).click();
  await expect(page.getByRole('dialog', { name: '确认本次生成快照' })).toContainText(
    'ComfyUI · E2E Comfy');
  await page.getByRole('button', { name: '确认并运行' }).click();
  await page.getByRole('button', { name: /任务/ }).click();
  await expect(page.getByText('排队中')).toBeVisible();
  const comfyJobs = (await (await page.request.get('/api/jobs')).json()).jobs as Array<{
    id: string; provider?: string;
  }>;
  const comfyJob = comfyJobs.find((job) => job.provider === 'comfyui');
  if (!comfyJob) throw new Error('ComfyUI job was not persisted');
  await page.request.get(`/api/jobs/${comfyJob.id}`);
  await page.getByRole('button', { name: '关闭' }).click();
  await expect(page.locator('.react-flow__node-result')).toHaveCount(3, { timeout: 10_000 });
  await expect(page.locator('.react-flow__node-result img')).toHaveAttribute(
    'src', /^\/api\/canvas\/assets\/[A-Za-z0-9_-]+\/content$/);
  const comfyState = await (
    await page.request.get('http://127.0.0.1:18766/state')).json() as {
      upload_seen: boolean;
      prompt_payload: { prompt: Record<string, { inputs: Record<string, unknown> }> };
    };
  expect(comfyState.upload_seen).toBe(true);
  expect(comfyState.prompt_payload.prompt['3']?.inputs.image).toBe(
    'vidfast/reference.png');
  expect(comfyState.prompt_payload.prompt['4']?.inputs.steps).toBe(20);

  await page.getByLabel('新增节点').selectOption('llm');
  const nativeLlmNode = page.locator('.react-flow__node-llm');
  await nativeLlmNode.click();
  await page.getByRole('textbox', { name: '节点提示' }).fill('输出三个简洁镜头标题');
  await connect(
    page,
    page.locator('.react-flow__node-prompt .react-flow__handle[data-handleid="output"]'),
    nativeLlmNode.locator('.react-flow__handle[data-handleid="prompt"]'),
  );
  await nativeLlmNode.getByRole('button', { name: '运行 LLM' }).click();
  await expect(page.locator('.react-flow__node-result')).toHaveCount(4, { timeout: 10_000 });
  await expect(page.locator('.react-flow__node-result').last()).toContainText(
    '原生 LLM 回复：蓝色纸片缓慢旋转，镜头固定');
  const llmState = await (
    await page.request.get('http://127.0.0.1:18766/state')).json() as {
      llm_payloads: Array<{ model: string; messages: Array<{ content: string }> }>;
    };
  expect(llmState.llm_payloads).toHaveLength(1);
  expect(llmState.llm_payloads[0]?.model).toBe('fake-llm');
  expect(JSON.stringify(llmState.llm_payloads)).not.toContain('fake-secret');
  const llmNodeId = await nativeLlmNode.getAttribute('data-id');
  const llmResultId = await page.locator('.react-flow__node-result').last()
    .getAttribute('data-id');
  if (!llmNodeId || !llmResultId) throw new Error('LLM result has no graph node id');
  await expect(page.getByRole('group', {
    name: `Edge from ${llmNodeId} to ${llmResultId}`,
  })).toBeVisible();
  await page.reload();
  await expect(page.locator('.react-flow__node-result')).toHaveCount(4);

  await page.getByRole('button', { name: /任务/ }).click();
  await expect(page.getByText('画布任务')).toHaveCount(3);
  await expect(page.locator('.task-drawer').getByText('ComfyUI · E2E Comfy')).toBeVisible();
  await page.getByRole('button', { name: '关闭' }).click();

  await page.getByRole('complementary', { name: '项目' }).getByText(
    '浏览器验收项目', { exact: true }).click();
  await expect(page.getByRole('heading', { name: '浏览器验收项目' })).toBeVisible();
  await expect(page.getByText('reference.png')).toBeVisible();
  page.once('dialog', (dialog) => dialog.accept('角色参考.png'));
  await page.getByText('reference.png').locator('..').getByRole('button', { name: '重命名' }).click();
  await expect(page.getByText('角色参考.png')).toBeVisible();
  await page.getByText('角色参考.png').locator('..').getByRole('button', { name: '回收' }).click();
  await expect(page.getByText('角色参考.png')).not.toBeVisible();
  await page.getByRole('button', { name: '回收站', exact: true }).click();
  await page.getByRole('button', { name: '恢复素材 角色参考.png' }).click();
  await page.getByRole('dialog', { name: '回收站' }).getByRole('button', { name: '关闭' }).click();
  await expect(page.getByText('角色参考.png')).toBeVisible();

  await page.getByLabel('画布标题').fill('智能验收画布');
  await page.getByRole('button', { name: '新建智能画布' }).click();
  await expect(page.getByRole('heading', { name: '这次想完成什么？' })).toBeVisible();
  await page.locator('.smart-composer').getByLabel('处理方式').selectOption('vidfast_llm');
  await page.getByRole('textbox', { name: '创作要求' }).fill('分析参考图的构图');
  await page.locator('.smart-composer').getByRole('checkbox', { name: /角色参考.png/ }).check();
  await page.getByRole('button', { name: '使用 VidFast LLM' }).click();
  await expect(page.locator('.react-flow__node-result')).toHaveCount(1, { timeout: 10_000 });
  await expect(page.locator('.react-flow__node-result')).toContainText(
    '原生 LLM 回复：分析参考图的构图（图片 1 张）');
  await page.reload();
  await expect(page.getByRole('textbox', { name: '创作要求' })).toHaveValue('分析参考图的构图');
  await expect(page.locator('.react-flow__node-result')).toHaveCount(1);
  await page.locator('.smart-composer').getByLabel('处理方式').selectOption('codex_image');
  await page.getByRole('button', { name: '交给 Codex', exact: true }).click();
  await expect(page.getByRole('complementary', { name: '节点检查器' }).getByText(
    '待 Codex 处理', { exact: true })).toBeVisible();
  await expect(page.getByText('回到绑定的 Codex 任务并输入“处理待办”')).toBeVisible();
  await page.reload();
  await expect(page.getByRole('complementary', { name: '节点检查器' }).getByText(
    '待 Codex 处理', { exact: true })).toBeVisible();
  await page.getByRole('textbox', { name: '创作要求' }).fill('整理三个雨夜纸船方案');
  await expect(page.getByRole('status').filter({ hasText: '已保存' })).toBeVisible({ timeout: 5_000 });
  await page.reload();
  await expect(page.getByRole('textbox', { name: '创作要求' })).toHaveValue('整理三个雨夜纸船方案');
  await page.getByLabel('新增节点').selectOption('llm');
  await page.getByLabel('新增节点').selectOption('image_generation');
  await expect(page.locator('.react-flow__node-llm')).toHaveCount(1);
  await expect(page.locator('.react-flow__node-image_generation')).toHaveCount(1);
  await page.getByRole('button', { name: '自动布局' }).click();
  await page.getByRole('button', { name: /任务/ }).click();
  await expect(page.locator('.task-drawer').getByText('Codex 生图')).toBeVisible();
  await expect(page.getByText('待 Codex 处理', { exact: true })).toHaveCount(2);
  await page.getByRole('button', { name: '关闭' }).click();
  await page.locator('.react-flow__node-llm').click();
  await page.locator('.react-flow__node-image_generation').click({ modifiers: ['Meta'] });
  await page.getByRole('complementary', { name: '节点检查器' })
    .getByLabel('处理方式').selectOption('workflow');
  const selectedRequest = page.waitForRequest((request) =>
    request.method() === 'POST' && request.url().endsWith('/api/canvas/codex/requests'));
  await page.getByRole('button', { name: '交给 Codex', exact: true }).click();
  const selectedBody = (await selectedRequest).postDataJSON() as { node_ids: string[] };
  expect(selectedBody.node_ids).toHaveLength(2);
  await page.getByRole('complementary', { name: '项目' }).getByText(
    '浏览器验收项目', { exact: true }).click();
  await expect(page.getByText('智能画布', { exact: true })).toBeVisible();
  await expect(page.getByText('智能验收画布')).toBeVisible();
});
