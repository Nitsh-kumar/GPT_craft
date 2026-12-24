import { test, expect, type Page } from '@playwright/test';

// Offline checks for the time limit on a command's approval card. Every API answer is mocked.
const card = (parameters: Record<string, unknown>) => ({
  actionId: 'act_1', conversationId: 1, tool: 'run_terminal_command', tier: 2, status: 'pending',
  rationale: 'Run the tests.', diff: '', parameters: { command: 'npm test', ...parameters },
});

/** Opens a saved chat with a waiting request, and collects the decisions that are sent. */
async function openRequest(page: Page, pending: unknown) {
  const decisions: unknown[] = [];
  await page.addInitScript(() => localStorage.setItem('accessToken', 'offline-test-token'));
  await page.route((url) => !['127.0.0.1', 'localhost'].includes(url.hostname), (r) => r.abort());
  await page.route('**/auth/me', (r) => r.fulfill({ json: { id: 1, name: 'Test User', email: 'test@example.com', plan: 'free' } }));
  await page.route('**/chat/models', (r) => r.fulfill({ json: [{ id: 'test/model', name: 'Test model', description: 'Offline', requiredPlan: 'free' }] }));
  await page.route('**/chat/quota', (r) => r.fulfill({ json: { requestsRemaining: 50, tokensRemaining: 50000, totalRequests: 50, totalTokens: 50000 } }));
  await page.route(/\/memory(\/|$)/, (r) => r.fulfill({ json: { userId: 1, memoryEnabled: true, memories: [], total: 0 } }));
  await page.route('**/chat/conversations', (r) => r.fulfill({ json: [{ id: 1, title: 'Saved chat' }] }));
  await page.route('**/chat/1/history', (r) => r.fulfill({ json: [{ id: 1, role: 'user', content: 'Do it', created_at: '2026-01-01T00:00:00Z' }] }));
  await page.route('**/chat/1/approval', (r) => r.fulfill({ json: pending }));
  await page.route('**/chat/approval', (r) => {
    decisions.push(r.request().postDataJSON());
    return r.fulfill({ contentType: 'text/event-stream', body: 'event: done\ndata: {"status":"completed","conversationId":"1"}\n\n' });
  });
  await page.goto('/chat');
  await page.getByTestId('conversation-item-1').first().click();
  await expect(page.getByTestId('approval-approve-btn')).toBeEnabled();
  return decisions;
}

for (const [seconds, text] of [[45, '45 seconds'], [1, '1 second']] as const) {
  test(`a limit of ${text} is shown once, in words`, async ({ page }) => {
    await openRequest(page, card({ timeout: seconds }));
    await expect(page.getByTestId('command-limit')).toHaveText(`This command is stopped after ${text}.`);
    await expect(page.getByTestId('approval-values')).toHaveCount(0);
  });
}

test('the normal limit is not mentioned', async ({ page }) => {
  await openRequest(page, card({}));
  await expect(page.getByTestId('command-viewer')).toBeVisible();
  await expect(page.getByTestId('command-limit')).toHaveCount(0);
});

test('the limit stays in view while the command is changed, and is not sent back', async ({ page }) => {
  const decisions = await openRequest(page, card({ timeout: 45 }));
  await page.getByTestId('approval-modify-btn').click();
  await expect(page.getByTestId('command-limit')).toContainText('45 seconds');
  await page.getByRole('textbox', { name: 'Shell Command' }).fill('npm run lint');
  await page.getByTestId('approval-submit-modify-btn').click();
  await expect.poll(() => decisions).toEqual([{ actionId: 'act_1', decision: 'modify', modifiedParams: { command: 'npm run lint' } }]);
});

test('another tool that has a value named timeout still lists it', async ({ page }) => {
  await openRequest(page, { ...card({ timeout: 45 }), tool: 'remote_command' });
  await expect(page.getByTestId('approval-values')).toContainText('timeout');
  await expect(page.getByTestId('command-limit')).toHaveCount(0);
});
