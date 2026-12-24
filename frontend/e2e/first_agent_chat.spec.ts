import { test, expect, type Page } from '@playwright/test';

// A new chat whose first agent reply fails or is stopped must go on as the same chat.
const START = 'event: start\ndata: {"conversationId":7,"requestId":"r","modelUsed":"test/model","modeUsed":"agent"}\n\n';
const ERROR = 'event: error\ndata: {"status":502,"error":"AI generation failed. Please try again.","conversationId":7}\n\n';
const DONE = 'event: token\ndata: {"token":"All good."}\n\n'
  + 'event: done\ndata: {"status":"completed","conversationId":7,"modelUsed":"test/model","modeUsed":"agent"}\n\n';

/** Every API answer is mocked. Each entry of `replies` answers one message; `open` ones never end. */
async function openChat(page: Page, replies: Array<{ text: string; open?: boolean }>) {
  await page.addInitScript((script) => {
    localStorage.setItem('accessToken', 'offline-test-token');
    const sent: unknown[] = [];
    Object.assign(window, { sent });
    const realFetch = window.fetch.bind(window);
    window.fetch = (input, init) => {
      if (!String(input instanceof Request ? input.url : input).includes('/chat/stream')) return realFetch(input, init);
      const reply = script[sent.length];
      sent.push(JSON.parse(String(init?.body)).conversation_id);
      return Promise.resolve(new Response(new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode(reply.text));
          if (!reply.open) controller.close();
          init?.signal?.addEventListener('abort', () => {
            if (reply.open) controller.error(new DOMException('Aborted', 'AbortError'));
          });
        },
      })));
    };
  }, replies);
  await page.route((url) => !['127.0.0.1', 'localhost'].includes(url.hostname), (route) => route.abort());
  await page.route('**/auth/me', (r) => r.fulfill({ json: { id: 1, name: 'Test User', email: 'test@example.com', plan: 'free' } }));
  await page.route('**/chat/models', (r) => r.fulfill({ json: [{ id: 'test/model', name: 'Test model', description: 'Offline', requiredPlan: 'free' }] }));
  await page.route('**/chat/quota', (r) => r.fulfill({ json: { requestsRemaining: 50, tokensRemaining: 5000, totalRequests: 50, totalTokens: 5000 } }));
  await page.route(/\/memory(\/|$)/, (r) => r.fulfill({ json: { userId: 1, memoryEnabled: true, memories: [], total: 0 } }));
  await page.route('**/chat/conversations', (r) => r.fulfill({ json: [{ id: 7, title: 'First' }] }));
  await page.goto('/chat');
  await page.getByTestId('craft-mode-agent').click();
}

async function send(page: Page, text: string) {
  await page.getByTestId('chat-input').fill(text);
  await page.getByTestId('send-button').click();
}

const sentTo = (page: Page) => page.evaluate(() => (window as unknown as { sent: unknown[] }).sent);

test('a retry after a failed first reply continues the same chat', async ({ page }) => {
  await openChat(page, [{ text: START + ERROR }, { text: START + DONE }]);
  await send(page, 'Look at my files');
  await expect(page.getByText('AI generation failed. Please try again.').first()).toBeVisible();
  await send(page, 'Look at my files');
  await expect(page.getByText('All good.')).toBeVisible();
  expect(await sentTo(page)).toEqual([null, 7]);
});

test('a retry after Stop in the first reply continues the same chat', async ({ page }) => {
  await openChat(page, [{ text: START + 'event: token\ndata: {"token":"Let me see"}\n\n', open: true }, { text: START + DONE }]);
  await send(page, 'Look at my files');
  await expect(page.getByText('Let me see')).toBeVisible();
  await page.getByTestId('stop-button').click();
  await send(page, 'Look at my files');
  await expect(page.getByText('All good.')).toBeVisible();
  expect(await sentTo(page)).toEqual([null, 7]);
});
