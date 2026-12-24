import { existsSync, readFileSync, rmSync } from 'node:fs';
import path from 'node:path';
import { test, expect, type Page } from '@playwright/test';

const data = process.env.REAL_E2E_DIR!;
const api = process.env.REAL_E2E_API!;
const file = (name: string) => path.join(data, 'workspace', `${name}.txt`);
/** Every request to the model, without the system message. */
const requests = () => readFileSync(path.join(data, 'requests.log'), 'utf8').trim().split('\n')
  .map((line) => JSON.parse(line) as Array<[string, string | null]>);

test.beforeEach(async ({ page }) => {
  for (const name of ['command', 'edit', 'limit']) rmSync(file(name), { force: true });
  const answer = await page.request.post(`${api}/auth/register`, {
    data: { name: 'Tester', email: `t-${crypto.randomUUID()}@example.com`, password: crypto.randomUUID() },
  });
  const { accessToken } = await answer.json() as { accessToken: string };
  await page.goto(`/auth-success#token=${accessToken}`);
  await page.waitForURL(/chat/);
  await expect(page.getByTestId('chat-input')).toBeEnabled();
});

async function say(page: Page, text: string, agent = true) {
  if (agent) await page.getByTestId('craft-mode-agent').click();
  await page.getByTestId('chat-input').fill(text);
  await page.getByTestId('send-button').click();
}
async function reopen(page: Page) {
  await page.reload();
  await page.locator('[data-testid^=conversation-item-]').first().click();
}
const approve = (page: Page) => page.getByTestId('approval-approve-btn').click();
const overall = (page: Page) => page.getByTestId('telemetry-status-badge').last();
const status = (page: Page, tool: string) => page.getByTestId(`status-badge-${tool}`).last();

test('Stop ends an approved command, and the screen says so, also after a reload', async ({ page }) => {
  await say(page, 'Please run command');
  await approve(page);
  await page.waitForTimeout(800);
  await page.getByTestId('stop-button').click();
  const check = async () => {
    await expect(overall(page)).toHaveText('Stopped');
    await expect(status(page, 'run_terminal_command')).toHaveText('Stopped');
    await expect(page.getByTestId('agent-action-telemetry')).toContainText('started separately may still be running');
    await expect(page.getByTestId('telemetry-actions-count')).toHaveText('1 tool call');
    await expect(page.getByTestId('approval-card')).toHaveCount(0);
    await expect(page.getByText('Aborted')).toHaveCount(0);
  };
  await check();
  await page.waitForTimeout(3200);
  expect(existsSync(file('command'))).toBe(false);
  await reopen(page);
  await check();
  await say(page, 'What happened?');
  await expect(page.getByText('Answer to What happened?')).toBeVisible();
  expect(requests().at(-1)!.filter(([role]) => role === 'tool').map(([, text]) => text)).toEqual([
    expect.stringContaining('Stopped before it finished'),
  ]);
});

test('an edit that was written before Stop is shown as finished', async ({ page }) => {
  await say(page, 'Please make the edit');
  await approve(page);
  await expect(page.getByText('word1')).toBeVisible();
  await page.getByTestId('stop-button').click();
  await expect(page.getByText('Generation interrupted')).toBeVisible();
  await expect(overall(page)).toHaveText('Completed');
  expect(readFileSync(file('edit'), 'utf8').trim()).toBe('WRITTEN');
  await reopen(page);
  await expect(overall(page)).toHaveText('Completed');
  await page.getByTestId('telemetry-drawer-toggle').click();
  await expect(page.getByTestId('agent-action-telemetry')).toContainText('Successfully updated');
});

test('a second decision after Stop shows the real state', async ({ page, context }) => {
  await say(page, 'Please run command');
  await expect(page.getByTestId('approval-approve-btn')).toBeEnabled();
  const other = await context.newPage();
  await other.goto('/chat');
  await other.locator('[data-testid^=conversation-item-]').first().click();
  await expect(other.getByTestId('approval-approve-btn')).toBeEnabled();
  await page.bringToFront();
  await approve(page);
  await page.waitForTimeout(800);
  await page.getByTestId('stop-button').click();
  await expect(overall(page)).toHaveText('Stopped');
  await other.bringToFront();
  await approve(other);
  await expect(other.getByTestId('chat-error-banner')).toContainText('stopped before it finished');
  await expect(overall(other)).toHaveText('Stopped');
  await expect(other.getByTestId('approval-card')).toHaveCount(0);
});

test('Stop before the server has answered finds out what the decision did', async ({ page }) => {
  await say(page, 'Please run command');
  await page.route('**/chat/approval', async (route) => {
    // The server gets the decision, but the page hears nothing until it is stopped.
    void fetch(`${api}/chat/approval`, {
      method: 'POST', body: route.request().postData()!,
      headers: { 'Content-Type': 'application/json', Authorization: (await route.request().allHeaders()).authorization },
    }).then((r) => r.text());
  });
  await approve(page);
  await page.waitForTimeout(500);
  await page.getByTestId('stop-button').click();
  await expect(page.getByTestId('approval-card')).toHaveCount(0);
  await expect(overall(page)).toHaveText('Completed');
  expect(existsSync(file('command'))).toBe(true);
});

test('a command that reaches the time limit is shown as stopped', async ({ page }) => {
  await say(page, 'Please run into the limit');
  await approve(page);
  await expect(page.getByTestId('chat-error-banner')).toContainText('took too long');
  await expect(overall(page)).toHaveText('Stopped');
});

for (const agent of [false, true]) {
  test(`a reply that the provider cuts off is marked (agent: ${agent})`, async ({ page }) => {
    await say(page, 'Please cut', agent);
    await expect(page.getByText('Half an answer')).toBeVisible();
    await expect(page.getByText('Generation interrupted')).toBeVisible();
    await expect(page.getByTestId('chat-error-banner')).toContainText('broke off');
  });
}

test('every message reaches the model once and in order', async ({ page }) => {
  for (const text of ['One', 'Two', 'Three']) {
    await say(page, text);
    await expect(page.getByText(`Answer to ${text}`)).toBeVisible();
    await expect(page.getByTestId('chat-input')).toBeEnabled();
  }
  expect(requests().at(-1)).toEqual([
    ['user', 'One'], ['assistant', 'Answer to One'], ['user', 'Two'], ['assistant', 'Answer to Two'], ['user', 'Three'],
  ]);
});
