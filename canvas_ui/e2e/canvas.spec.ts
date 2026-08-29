import { expect, test, type Locator, type Page } from '@playwright/test';
import { readFileSync } from 'node:fs';

async function connect(page: Page, source: Locator, target: Locator) {
  await expect(source).toBeVisible();
  await expect(target).toBeVisible();
  const from = await source.boundingBox();
  const to = await target.boundingBox();
  if (!from || !to) throw new Error('React Flow handle has no bounding box');
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
  await page.mouse.down();
  await page.mouse.move(to.x + to.width / 2, to.y + to.height / 2, { steps: 8 });
  await page.mouse.up();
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
  await page.goto('/canvas/');
  await expect(page.getByRole('link', { name: '快速生成', exact: true })).toHaveAttribute('href', '/');

  await expect(page.getByRole('heading', { name: '项目' })).toBeVisible();
  await page.getByPlaceholder('新项目名称').fill('浏览器验收项目');
  await page.getByRole('button', { name: '创建项目' }).click();
  await expect(page.getByRole('heading', { name: '浏览器验收项目' })).toBeVisible();
  await page.getByLabel('画布标题').fill('浏览器验收画布');
  await page.getByRole('button', { name: '新建普通画布' }).click();
  await expect(page.locator('.flow-toolbar').getByText('浏览器验收画布')).toBeVisible();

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

  await page.getByRole('button', { name: /任务/ }).click();
  await expect(page.getByText('画布任务')).toHaveCount(2);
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
  await page.getByRole('complementary', { name: '项目' }).getByText(
    '浏览器验收项目', { exact: true }).click();
  await expect(page.getByText('智能画布', { exact: true })).toBeVisible();
  await expect(page.getByText('智能验收画布')).toBeVisible();
});
