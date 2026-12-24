import { readFileSync } from 'node:fs';
import { test, expect, type Locator, type Page } from '@playwright/test';

// Offline checks for defects seen in the chat screen. Every API answer is mocked.
type Theme = 'light' | 'dark';
type History = Array<{ role: 'user' | 'assistant'; content: string; actions?: unknown[] }>;

const DONE = 'event: done\ndata: {"status":"completed","conversationId":"1","modelUsed":"test/model","modeUsed":"agent"}\n\n';
const sse = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

/** Records requests that leave the app; none of them reaches the network. */
async function open(page: Page, options: { theme?: Theme; history?: History; pending?: unknown } = {}) {
  const outside: string[] = [];
  await page.addInitScript((theme) => {
    localStorage.setItem('accessToken', 'offline-test-token');
    localStorage.setItem('gptcraft-theme', theme);
  }, options.theme ?? 'light');
  await page.route((url) => !['127.0.0.1', 'localhost'].includes(url.hostname), (route) => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'offline.invalid') outside.push(url.href);
    return route.abort();
  });
  await page.route('**/auth/me', (r) => r.fulfill({ json: { id: 1, name: 'Test User', email: 'test@example.com', plan: 'free' } }));
  await page.route('**/chat/models', (r) => r.fulfill({ json: [
    { id: 'test/model', name: 'Test model', description: 'Offline', requiredPlan: 'free' },
    { id: 'test/other', name: 'Other model', description: 'Offline', requiredPlan: 'free' },
  ] }));
  await page.route('**/chat/quota', (r) => r.fulfill({ json: { requestsRemaining: 50, tokensRemaining: 50000, totalRequests: 50, totalTokens: 50000 } }));
  await page.route(/\/memory(\/|$)/, (r) => r.fulfill({ json: { userId: 1, memoryEnabled: true, memories: [], total: 0 } }));
  await page.route('**/chat/conversations', (r) => r.fulfill({ json: options.history ? [{ id: 1, title: 'Saved chat' }] : [] }));
  await page.route('**/chat/1/history', (r) => r.fulfill({ json: (options.history ?? []).map((m, i) => ({
    id: i + 1, created_at: '2026-01-01T00:00:00Z', model_used: 'test/model', mode_used: 'standard', ...m,
  })) }));
  await page.route('**/chat/1/approval', (r) => r.fulfill({ contentType: 'application/json', body: JSON.stringify(options.pending ?? null) }));
  return outside;
}

async function openSaved(page: Page) {
  await page.goto('/chat');
  await page.getByTestId('conversation-item-1').first().click();
}

/** Replaces the reply stream with one the test feeds piece by piece. */
async function controlStream(page: Page) {
  await page.addInitScript(() => {
    const realFetch = window.fetch.bind(window);
    const encoder = new TextEncoder();
    window.fetch = (input, init) => {
      const url = String(input instanceof Request ? input.url : input);
      if (!url.includes('/chat/stream') && !url.endsWith('/chat/approval')) return realFetch(input, init);
      if (url.endsWith('/chat/approval')) {
        const sent = window as unknown as { decisions?: unknown[]; held?: boolean };
        (sent.decisions ??= []).push(JSON.parse(String(init?.body)));
        if (sent.held) return new Promise<Response>(() => undefined);
      }
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          Object.assign(window, {
            feed: (text: string) => controller.enqueue(encoder.encode(text)),
            finish: () => controller.close(),
            drop: () => controller.error(new TypeError('network error')),
          });
        },
      });
      return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
    };
  });
  const feed = (text: string) => page.evaluate((t) => (window as unknown as { feed(v: string): void }).feed(t), text);
  return {
    feed,
    end: async (status: 'completed' | 'interrupted') => {
      await feed(DONE.replace('completed', status));
      await page.evaluate(() => (window as unknown as { finish(): void }).finish());
    },
    drop: () => page.evaluate(() => (window as unknown as { drop(): void }).drop()),
    decisions: () => page.evaluate(() => (window as unknown as { decisions?: unknown[] }).decisions ?? []),
    hold: () => page.evaluate(() => { (window as unknown as { held: boolean }).held = true; }),
    chunk: (content: string) => feed(`data: ${JSON.stringify({ type: 'chunk', content })}\n\n`),
    start: () => feed('data: {"type":"start","conversation_id":1,"model_used":"test/model","mode_used":"standard"}\n\n'),
  };
}

async function send(page: Page, text: string, agent = false) {
  if (agent) await page.getByTestId('craft-mode-agent').click();
  await page.getByTestId('chat-input').fill(text);
  await page.getByTestId('send-button').click();
}

/** The form is replaced once while its data loads, so wait for the final one. */
async function openPersonalization(page: Page) {
  const loaded = Promise.all([page.waitForResponse(/\/memory\/preferences/), page.waitForResponse(/\/memory(\?|$)/)]);
  await page.getByTestId('personalization-button').first().click();
  await (await loaded)[1].finished();
  await expect(page.getByTestId('save-instructions-button')).toBeVisible();
}

const scroller = (page: Page) => page.getByTestId('message-scroller');
const distanceFromEnd = (page: Page) => scroller(page).evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop);
const longText = (n: number) => Array.from({ length: n }, (_, i) => `Paragraph ${i + 1} of the text.`).join('\n\n');

const LONG_PATH = `services/${'deeply-nested-folder/'.repeat(9)}settings.production.yaml`;
const LONG_DIFF = `--- a/x\n+++ b/x\n@@ -1,1 +1,120 @@\n${Array.from({ length: 120 }, (_, i) => `+line ${i + 1} ${'value '.repeat(i % 30)}`).join('\n')}`;
const approval = (over: Record<string, unknown> = {}) => ({
  actionId: 'act_1', tool: 'edit_workspace_file', tier: 2,
  parameters: { path: LONG_PATH, content: longText(60) },
  rationale: 'Update the settings so that the service starts with the new values.', diff: LONG_DIFF, ...over,
});

/** The element and its whole box are inside the message area, and nothing covers it. */
async function expectFullyShown(page: Page, target: Locator) {
  await expect.poll(async () => {
    const box = await target.boundingBox();
    const area = await scroller(page).boundingBox();
    if (!box || !area) return 'missing';
    if (box.y < area.y - 0.5) return `top cut by ${area.y - box.y}`;
    if (box.y + box.height > area.y + area.height + 0.5) return `bottom cut by ${box.y + box.height - area.y - area.height}`;
    if (box.x < area.x || box.x + box.width > area.x + area.width) return 'side cut';
    return 'shown';
  }).toBe('shown');
}

test.describe('images in a reply', () => {
  const forms = [
    '![Sales chart](https://images.invalid/inline.png?d=1 "title")',
    '![Reference picture][ref]\n\n[ref]: https://images.invalid/reference.png',
    '![shortcut]\n\n[shortcut]: https://images.invalid/shortcut.png',
    '[![Badge](https://images.invalid/badge.svg)](https://images.invalid/page)',
    '![No protocol](//images.invalid/relative.png)',
    '![Local address](/auth/image-probe)',
    '![Inline data](data:image/png;base64,iVBORw0KGgo=)',
    '| a |\n|---|\n| ![Cell](https://images.invalid/cell.png) |',
    '<img src="https://images.invalid/raw.png"><picture><source srcset="https://images.invalid/set.png"></picture>',
    '<style>body{background:url(https://images.invalid/style.png)}</style>',
    '<div style="background-image:url(https://images.invalid/attr.png)">x</div>',
    '<link rel="preload" as="image" href="https://images.invalid/preload.png"><iframe src="https://images.invalid/f"></iframe>',
    '<video poster="https://images.invalid/poster.png" src="https://images.invalid/v.mp4"></video><svg><image href="https://images.invalid/svg.png"/></svg>',
    'https://images.invalid/preview and [a page](https://images.invalid/article)',
  ].join('\n\n');

  for (const from of ['saved', 'streamed'] as const) {
    test(`a ${from} reply shows them as text and requests nothing`, async ({ page }) => {
      const probes: string[] = [];
      const outside = await open(page, { history: [{ role: 'user', content: forms }, { role: 'assistant', content: forms }] });
      page.on('request', (r) => { if (r.url().includes('image-probe')) probes.push(r.url()); });
      if (from === 'saved') {
        await openSaved(page);
      } else {
        const stream = await controlStream(page);
        await page.goto('/chat');
        await send(page, forms);
        await stream.start();
        // Split inside addresses, so that half-written Markdown is rendered too.
        for (let i = 0; i < forms.length; i += 37) await stream.chunk(forms.slice(i, i + 37));
      }
      await expect(page.getByText('Sales chart')).toHaveCount(2);
      await expect(page.getByText('Local address')).toHaveCount(2);
      const link = page.getByRole('link', { name: /images\.invalid\/inline\.png/ }).first();
      await expect(link).toHaveAttribute('href', 'https://images.invalid/inline.png?d=1');
      await expect(link).toHaveAttribute('target', '_blank');
      await expect(link).toHaveAttribute('rel', /noopener.*noreferrer/);
      await expect(page.getByText('https://images.invalid/reference.png').first()).toBeVisible();
      // A picture inside a link must not produce a link inside a link.
      await expect(page.locator('a a')).toHaveCount(0);
      await expect(page.locator('.prose-craft').locator('img, picture, source, video, iframe, svg image, style, link')).toHaveCount(0);
      // Browsers may look up the host of a link before it is chosen.
      await expect(page.locator('meta[http-equiv="x-dns-prefetch-control"]')).toHaveAttribute('content', 'off');
      await page.waitForTimeout(300);
      expect(outside).toEqual([]);
      expect(probes).toEqual([]);
    });
  }

  test('a link opens beside the app, only when chosen', async ({ page, context }) => {
    await open(page, { history: [{ role: 'assistant', content: '![Plan](https://images.invalid/plan.png)' }] });
    await context.route('https://images.invalid/**', (r) => r.fulfill({ body: 'opened' }));
    await openSaved(page);
    const popup = page.waitForEvent('popup');
    await page.getByRole('link', { name: /plan\.png/ }).click();
    expect((await popup).url()).toBe('https://images.invalid/plan.png');
    expect(new URL(page.url()).pathname).toBe('/chat');
  });
});

test('fonts come with the app', async ({ page }) => {
  const outside = await open(page);
  const fonts: string[] = [];
  page.on('response', (r) => { if (/\.woff2/.test(r.url()) && r.ok()) fonts.push(r.url()); });
  await page.goto('/chat');
  await expect(page.locator('h1')).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  expect(outside).toEqual([]);
  for (const name of ['inter', 'outfit', 'jetbrains-mono']) expect(fonts.join()).toContain(name);
  await page.goto('/');
  await page.waitForLoadState('load');
  expect(outside).toEqual([]);
});

test.describe('approval card', () => {
  for (const size of [{ width: 900, height: 600 }, { width: 1280, height: 720 }, { width: 390, height: 700 }]) {
    test(`is fully visible when it opens at ${size.width}x${size.height}`, async ({ page }) => {
      await page.setViewportSize(size);
      await open(page);
      const stream = await controlStream(page);
      await page.goto('/chat');
      await send(page, longText(20), true);
      await stream.feed(sse('thought', { thought: longText(25) }));
      await stream.feed(sse('action_call', { actionId: 'c1', tool: 'edit_workspace_file', args: { path: LONG_PATH }, tier: 2 }));
      await stream.feed(sse('approval_required', approval({ rationale: 'Because. '.repeat(150) })));
      const card = page.getByTestId('approval-card');
      await expectFullyShown(page, card);
      await stream.end('interrupted');
      for (const id of ['approval-reject-btn', 'approval-modify-btn', 'approval-approve-btn']) {
        await expectFullyShown(page, page.getByTestId(id));
      }
      await page.getByTestId('diff-viewer').getByText('+line 120', { exact: false }).scrollIntoViewIfNeeded();
      await expectFullyShown(page, page.getByTestId('approval-approve-btn'));
      await page.getByTestId('approval-modify-btn').click();
      await expectFullyShown(page, card);
      await expectFullyShown(page, page.getByTestId('approval-submit-modify-btn'));
      // On a phone the wrapped path can be taller than the space for it.
      await expect(card.getByRole('textbox').first()).toBeInViewport({ ratio: size.width < 500 ? 0.5 : 1 });
      await page.getByRole('button', { name: 'Cancel' }).click();
      await page.getByTestId('approval-reject-btn').click();
      await expectFullyShown(page, card);
      await expectFullyShown(page, page.getByTestId('approval-confirm-reject-btn'));
      await expect(card.getByRole('textbox')).toBeInViewport({ ratio: 1 });
    });
  }

  test('is fully visible after reopening a chat and after the window shrinks', async ({ page }) => {
    await open(page, { history: [{ role: 'user', content: longText(40) }], pending: approval() });
    await openSaved(page);
    await expectFullyShown(page, page.getByTestId('approval-card'));
    await page.setViewportSize({ width: 900, height: 600 });
    await expectFullyShown(page, page.getByTestId('approval-card'));
  });

  test('shows the end of a long file name', async ({ page }) => {
    await page.setViewportSize({ width: 900, height: 600 });
    await open(page, { history: [{ role: 'user', content: 'Edit' }], pending: approval() });
    await openSaved(page);
    const target = page.getByTestId('approval-target');
    await expect(target).toHaveText(LONG_PATH);
    const cut = await target.evaluate((el) => {
      const range = document.createRange();
      range.selectNodeContents(el);
      const last = [...range.getClientRects()].at(-1)!;
      for (let box: Element | null = el; box && box !== document.body; box = box.parentElement) {
        const style = getComputedStyle(box);
        const area = box.getBoundingClientRect();
        if (style.overflowX !== 'visible' && box.scrollWidth > box.clientWidth + 1) return 'right';
        if (style.overflowX !== 'visible' && last.right > area.right + 1) return 'right';
        if (style.overflowY !== 'visible' && last.bottom > area.bottom + 1) return 'bottom';
      }
      return 'none';
    });
    expect(cut).toBe('none');
  });

  for (const correlated of [true, false]) {
    test(`leaves one finished entry after approval (${correlated ? 'with' : 'without'} the original call id)`, async ({ page }) => {
      await open(page);
      await page.route('**/chat/stream', (r) => r.fulfill({ contentType: 'text/event-stream', body:
        sse('action_call', { actionId: 'call_1', tool: 'edit_workspace_file', args: { path: 'notes.md' }, tier: 2 }) +
        sse('approval_required', approval()) + DONE.replace('completed', 'interrupted') }));
      await page.route('**/chat/approval', (r) => r.fulfill({ contentType: 'text/event-stream', body:
        sse('action_result', { actionId: 'act_1', tool: 'edit_workspace_file', output: 'Updated notes.md', status: 'completed', ...(correlated ? { toolCallId: 'call_1' } : {}) }) +
        sse('token', { token: 'The edit is done.' }) + DONE }));
      await page.goto('/chat');
      await send(page, 'Edit the notes', true);
      await page.getByTestId('approval-approve-btn').click();
      await expect(page.getByText('The edit is done.')).toBeVisible();
      await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Completed');
      await expect(page.getByTestId('telemetry-actions-count')).toHaveText('1 tool call');
      if (await page.getByTestId('telemetry-drawer-toggle').getAttribute('aria-expanded') === 'false') {
        await page.getByTestId('telemetry-drawer-toggle').click();
      }
      const entry = page.getByTestId('action-telemetry-item-edit_workspace_file');
      await expect(entry).toHaveCount(1);
      await expect(entry).toContainText('notes.md');
      await expect(entry).toContainText('Updated notes.md');
      await expect(page.getByText('Running...')).toHaveCount(0);
    });
  }
});

test.describe('input method', () => {
  for (const key of [{ isComposing: true, keyCode: 13 }, { isComposing: false, keyCode: 229 }]) {
    test(`Enter while composing does not send (${JSON.stringify(key)})`, async ({ page }) => {
      await open(page);
      let sent = 0;
      await page.route('**/chat/stream', (r) => { sent += 1; return r.abort(); });
      await page.goto('/chat');
      const input = page.getByTestId('chat-input');
      await input.fill('にほんご');
      const prevented = await input.evaluate((el, init) => !el.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true, ...init } as KeyboardEventInit)), key);
      expect(prevented).toBe(false);
      await expect(input).toHaveValue('にほんご');
      expect(sent).toBe(0);
      await input.press('Enter');
      await expect.poll(() => sent).toBe(1);
    });
  }
});

test.describe('scrolling', () => {
  test('follows a growing reply, and stays put after the reader scrolls up', async ({ page }) => {
    await open(page);
    const stream = await controlStream(page);
    await page.goto('/chat');
    await send(page, 'Tell me a lot');
    await stream.start();
    for (let i = 0; i < 12; i += 1) await stream.chunk(`${longText(5)}\n\n`);
    await expect.poll(() => scroller(page).evaluate((el) => el.scrollHeight - el.clientHeight)).toBeGreaterThan(500);
    await expect.poll(() => distanceFromEnd(page)).toBeLessThan(2);

    await scroller(page).hover();
    await page.mouse.wheel(0, -30);
    await expect.poll(() => distanceFromEnd(page)).toBeGreaterThan(20);
    const place = await scroller(page).evaluate((el) => el.scrollTop);
    for (let i = 0; i < 5; i += 1) await stream.chunk(`${longText(5)}\n\n`);
    await expect.poll(() => distanceFromEnd(page)).toBeGreaterThan(300);
    expect(Math.abs(await scroller(page).evaluate((el) => el.scrollTop) - place)).toBeLessThan(2);

    await page.mouse.wheel(0, 100000);
    await expect.poll(() => distanceFromEnd(page)).toBeLessThan(2);
    for (let i = 0; i < 5; i += 1) await stream.chunk(`${longText(5)}\n\n`);
    await expect.poll(() => distanceFromEnd(page)).toBeLessThan(2);
  });

  test('the start screen opens at its top', async ({ page }) => {
    await page.setViewportSize({ width: 900, height: 600 });
    await open(page, { history: [{ role: 'user', content: 'Hi' }, { role: 'assistant', content: longText(80) }] });
    await page.goto('/chat');
    await expect(page.locator('h1')).toBeInViewport();
    await openSaved(page);
    await expect(page.getByText('Paragraph 80 of the text.')).toBeVisible();
    await page.getByTestId('new-conversation-button').first().click();
    await expect(page.locator('h1')).toBeInViewport();
    await page.waitForTimeout(200);
    expect(await scroller(page).evaluate((el) => el.scrollTop)).toBe(0);
  });

  test('opens a saved chat at its newest message', async ({ page }) => {
    await open(page, { history: [{ role: 'user', content: 'Hi' }, { role: 'assistant', content: longText(80) }] });
    await openSaved(page);
    await expect(page.getByText('Paragraph 80 of the text.')).toBeVisible();
    await expect.poll(() => distanceFromEnd(page)).toBeLessThan(2);
  });
});

test('messages that did not change are not rendered again while a reply streams', async ({ page }) => {
  // Each message formats its time once per render, so counting that call counts renders.
  await page.addInitScript(() => {
    const original = Date.prototype.toLocaleTimeString;
    Object.assign(window, { renders: 0 });
    Date.prototype.toLocaleTimeString = function (...args: Parameters<typeof original>) {
      if (this.getUTCFullYear() === 2026 && this.getUTCMonth() === 0) (window as unknown as { renders: number }).renders += 1;
      return original.apply(this, args);
    };
  });
  await open(page, { history: Array.from({ length: 200 }, (_, i) => ({ role: i % 2 ? 'assistant' as const : 'user' as const, content: `Saved message ${i + 1}` })) });
  const stream = await controlStream(page);
  await openSaved(page);
  await expect(page.getByText('Saved message 200')).toBeVisible();
  const renders = () => page.evaluate(() => (window as unknown as { renders: number }).renders);
  expect(await renders()).toBeGreaterThanOrEqual(200);
  await send(page, 'One more');
  await stream.start();
  await stream.chunk('Start.');
  await expect(page.getByText('Start.')).toBeVisible();
  const before = await renders();
  for (let i = 0; i < 20; i += 1) await stream.chunk(` part ${i}`);
  await expect(page.getByText('part 19')).toBeVisible();
  expect(await renders() - before).toBe(0);
});

/** Contrast of every piece of text inside enabled buttons, on its real (blended) background. */
async function lowContrast(page: Page): Promise<string[]> {
  // Entrance animations start transparent; look at the screen once they are over.
  await page.evaluate(() => Promise.all(document.getAnimations()
    .filter((a) => a.effect?.getComputedTiming().iterations !== Infinity).map((a) => a.finished.catch(() => undefined))));
  return page.evaluate(() => {
    type Rgba = [number, number, number, number];
    const pen = document.createElement('canvas').getContext('2d', { willReadFrequently: true })!;
    const parse = (color: string): Rgba => {
      pen.clearRect(0, 0, 1, 1);
      pen.fillStyle = color;
      pen.fillRect(0, 0, 1, 1);
      const [r, g, b, a] = pen.getImageData(0, 0, 1, 1).data;
      return [r, g, b, a / 255];
    };
    const over = (top: Rgba, base: Rgba): Rgba => [0, 1, 2].map((i) => top[i] * top[3] + base[i] * (1 - top[3])).concat(1) as Rgba;
    const light = (c: Rgba) => [0.2126, 0.7152, 0.0722].reduce((sum, k, i) => {
      const v = c[i] / 255;
      return sum + k * (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    }, 0);
    const problems = new Set<string>();
    for (const button of document.querySelectorAll('button:not(:disabled), a, [data-testid*="badge"]')) {
      if (!button.getClientRects().length) continue;
      const walker = document.createTreeWalker(button, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const holder = node.parentElement!;
        if (!node.textContent?.trim() || !holder.getClientRects().length) continue;
        const layers: Rgba[] = [];
        // Opacity of an element also applies to everything inside it.
        const chain: Element[] = [];
        for (let el: Element | null = holder; el; el = el.parentElement) chain.unshift(el);
        let opacity = 1;
        for (const el of chain) {
          opacity *= Number(getComputedStyle(el).opacity);
          const [red, green, blue, alpha] = parse(getComputedStyle(el).backgroundColor);
          layers.push([red, green, blue, alpha * opacity]);
        }
        const back = layers.reduce((base, layer) => over(layer, base), [255, 255, 255, 1] as Rgba);
        const ink = parse(getComputedStyle(holder).color);
        const text = over([ink[0], ink[1], ink[2], ink[3] * opacity], back);
        const [hi, lo] = [light(text), light(back)].sort((a, b) => b - a);
        const ratio = (hi + 0.05) / (lo + 0.05);
        if (ratio < 4.5) problems.add(`${node.textContent.trim().slice(0, 30)}: ${ratio.toFixed(2)}`);
      }
    }
    return [...problems];
  });
}

async function lowContrastWithHover(page: Page, scope: Locator): Promise<string[]> {
  const found = await lowContrast(page);
  for (const button of await scope.locator('button:enabled:visible').all()) {
    await button.hover();
    found.push(...(await lowContrast(page)).map((p) => `hover ${p}`));
  }
  return [...new Set(found)];
}

for (const theme of ['light', 'dark'] as const) {
  test.describe(`${theme} theme`, () => {
    test.use({ contextOptions: { reducedMotion: 'reduce' } });

    test('text on buttons has a contrast of at least 4.5:1', async ({ page }) => {
      test.setTimeout(120000);
      await open(page, { theme });
      const stream = await controlStream(page);
      await page.goto('/chat');
      const main = page.locator('main');
      await expect(page.getByTestId('starter-card-agent')).toBeVisible();
      expect(await lowContrastWithHover(page, main)).toEqual([]);
      await page.getByTestId('model-selector-button').click();
      expect(await lowContrastWithHover(page, page.getByRole('listbox'))).toEqual([]);
      await page.keyboard.press('Escape');
      await openPersonalization(page);
      expect(await lowContrastWithHover(page, page.getByRole('dialog'))).toEqual([]);
      await page.getByTestId('tab-memories').click();
      await page.getByTestId('new-memory-input').fill('A fact');
      expect(await lowContrastWithHover(page, page.getByRole('dialog'))).toEqual([]);
      await page.getByRole('button', { name: 'Close dialog' }).click();

      await send(page, 'Edit', true);
      await stream.feed(sse('thought', { thought: 'Look first' }));
      await stream.feed(sse('action_call', { actionId: 'r1', tool: 'read_workspace_file', args: { path: 'a.md' }, tier: 1 }));
      await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Running');
      expect(await lowContrast(page)).toEqual([]);
      await stream.feed(sse('action_result', { actionId: 'r1', tool: 'read_workspace_file', output: 'Error: missing', durationMs: 1200 }));
      await stream.feed(sse('approval_required', approval()));
      await stream.end('interrupted');
      await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Waiting for approval');
      await expect(page.getByTestId('status-badge-read_workspace_file')).toHaveText('Failed');
      expect(await lowContrastWithHover(page, main)).toEqual([]);
      await page.getByTestId('approval-modify-btn').click();
      expect(await lowContrastWithHover(page, page.getByTestId('approval-card'))).toEqual([]);
      await page.getByRole('button', { name: 'Cancel' }).click();
      await page.getByTestId('approval-reject-btn').click();
      expect(await lowContrastWithHover(page, page.getByTestId('approval-card'))).toEqual([]);
    });

    test('text that moves or fades stays readable', async ({ browser, baseURL }) => {
      const context = await browser.newContext({ baseURL, reducedMotion: 'no-preference' });
      const page = await context.newPage();
      await open(page, { theme });
      const stream = await controlStream(page);
      await page.goto('/chat');
      await send(page, 'Read', true);
      await stream.feed(sse('action_call', { actionId: 'r1', tool: 'read_workspace_file', args: { path: 'a.md' }, tier: 1 }));
      await expect(page.getByTestId('status-badge-read_workspace_file')).toBeVisible();
      await page.waitForTimeout(600); // Entrance animations are over.
      const found = new Set<string>();
      for (const end = Date.now() + 2300; Date.now() < end;) (await lowContrast(page)).forEach((p) => found.add(p));
      expect([...found]).toEqual([]);
      await context.close();
    });

    test('keyboard focus is visible on every control', async ({ page }) => {
      await open(page, { theme, history: [{ role: 'user', content: 'Edit' }, { role: 'assistant', content: 'See [a page](https://images.invalid/a).' }], pending: approval() });
      await openSaved(page);
      await expect(page.getByTestId('approval-card')).toBeVisible();
      const hidden: string[] = [];
      let seen = 0;
      const check = async (scope: string) => {
        for (const control of await page.locator(scope).locator('button:enabled:visible, a:visible, input:visible, textarea:visible, select:visible, [tabindex="0"]:visible').all()) {
          await page.keyboard.press('Shift'); // Keeps the browser in keyboard mode.
          await control.focus();
          seen += 1;
          const problem = await control.evaluate((el) => {
            const name = el.getAttribute('data-testid') || el.getAttribute('aria-label') || el.textContent?.trim().slice(0, 30) || el.tagName;
            const ring = [el, el.closest('[data-focus-ring]')].find((e) => {
              if (!e) return false;
              const s = getComputedStyle(e);
              return s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 2;
            });
            if (!ring) return `${name}: no outline`;
            const style = getComputedStyle(ring);
            const reach = parseFloat(style.outlineOffset) + parseFloat(style.outlineWidth);
            const box = ring.getBoundingClientRect();
            for (let p = ring.parentElement; p && p !== document.body; p = p.parentElement) {
              if (getComputedStyle(p).overflow === 'visible') continue;
              const area = p.getBoundingClientRect();
              // A control larger than its scroll area may lose one side, not more.
              const cut = [area.top - box.top, area.left - box.left, box.right - area.right, box.bottom - area.bottom].filter((v) => v + reach > 0.5);
              if (cut.length > 1) return `${name}: outline cut off`;
            }
            return null;
          });
          if (problem) hidden.push(problem);
        }
      };
      await check('main');
      await page.getByTestId('approval-modify-btn').click();
      await check('[data-testid="approval-card"]');
      await openPersonalization(page);
      await check('[role="dialog"]');
      await page.getByTestId('tab-memories').click();
      await check('[role="dialog"]');
      expect(seen).toBeGreaterThan(25);
      expect([...new Set(hidden)]).toEqual([]);
    });
  });
}

const command = (over: Record<string, unknown> = {}) => ({
  actionId: 'act_1', tool: 'run_terminal_command', tier: 2, rationale: 'Run the tests.', diff: '',
  parameters: { command: `npm test -- ${'src/a/long/path/file.test.ts '.repeat(30)}&& echo LAST_PART` }, ...over,
});
const external = (parameters: Record<string, unknown>, over: Record<string, unknown> = {}) => ({
  actionId: 'act_1', tool: 'send_email', tier: 3, rationale: 'Send the report.', diff: '', parameters, ...over,
});

/** Runs one agent turn that ends with the given approval request. */
async function askFor(page: Page, stream: Awaited<ReturnType<typeof controlStream>>, request: unknown) {
  await page.goto('/chat');
  await send(page, 'Do it', true);
  await stream.feed(sse('approval_required', request));
  await stream.end('interrupted');
  await expect(page.getByTestId('approval-approve-btn')).toBeEnabled();
}

async function expectClickable(page: Page, target: Locator) {
  await expectFullyShown(page, target);
  await expect.poll(() => target.evaluate((el) => {
    const box = el.getBoundingClientRect();
    return [[box.left + 4, box.top + 4], [box.right - 4, box.bottom - 4]].every(([x, y]) => el.contains(document.elementFromPoint(x, y)));
  })).toBe(true);
}

test.describe('several approvals in one reply', () => {
  const first = approval({ parameters: { path: 'first.md', content: 'FIRST' }, diff: '+FIRST' });
  const second = approval({ actionId: 'act_2', parameters: { path: 'second.md', content: 'SECOND' }, diff: '+SECOND' });

  for (const way of ['approve', 'modify', 'reject'] as const) {
    test(`the second card holds only its own values after ${way}`, async ({ page }) => {
      await open(page);
      const stream = await controlStream(page);
      await askFor(page, stream, first);
      if (way === 'approve') {
        await page.getByTestId('approval-approve-btn').click();
      } else if (way === 'modify') {
        await page.getByTestId('approval-modify-btn').click();
        await page.getByRole('textbox', { name: 'New Content' }).fill('EDITED FIRST');
        await page.getByTestId('approval-submit-modify-btn').click();
      } else {
        await page.getByTestId('approval-reject-btn').click();
        await page.getByTestId('approval-card').getByRole('textbox').fill('OLD FEEDBACK');
        await page.getByTestId('approval-confirm-reject-btn').click();
      }
      await stream.feed(sse('action_result', { actionId: 'act_1', tool: 'edit_workspace_file', output: 'ok' }));
      await stream.feed(sse('approval_required', second));
      await expect(page.getByTestId('approval-target')).toHaveText('second.md');
      // The first answer is still open, so a decision could not be sent yet.
      await expect(page.getByTestId('approval-approve-btn')).toBeDisabled();
      await stream.end('interrupted');
      await page.getByTestId('approval-reject-btn').click();
      await expect(page.getByTestId('approval-card').getByRole('textbox')).toHaveValue('');
      await page.getByRole('button', { name: 'Cancel' }).click();
      await page.getByTestId('approval-modify-btn').click();
      await expect(page.getByRole('textbox', { name: 'File Path' })).toHaveValue('second.md');
      await expect(page.getByRole('textbox', { name: 'New Content' })).toHaveValue('SECOND');
      await page.getByTestId('approval-submit-modify-btn').click();
      await expect.poll(async () => (await stream.decisions()).at(-1)).toEqual({
        actionId: 'act_2', decision: 'modify', modifiedParams: { path: 'second.md', content: 'SECOND', mode: 'write' },
      });
    });
  }

  test('no second decision can be made while the first is being sent', async ({ page }) => {
    await open(page);
    const stream = await controlStream(page);
    await askFor(page, stream, first);
    await stream.hold();
    await page.getByTestId('approval-approve-btn').click();
    for (const id of ['approval-approve-btn', 'approval-modify-btn', 'approval-reject-btn']) await expect(page.getByTestId(id)).toBeDisabled();
    expect(await stream.decisions()).toHaveLength(1);
  });

  test('the second card stays when the first answer is cut off', async ({ page }) => {
    await open(page);
    const stream = await controlStream(page);
    await askFor(page, stream, first);
    await page.getByTestId('approval-approve-btn').click();
    await stream.feed(sse('approval_required', second));
    await expect(page.getByTestId('approval-target')).toHaveText('second.md');
    await stream.drop();
    await expect(page.getByTestId('chat-error-banner')).toBeVisible();
    await expect(page.getByTestId('approval-target')).toHaveText('second.md');
    await expect(page.getByTestId('approval-approve-btn')).toBeEnabled();
  });
});

test.describe('at 200% zoom', () => {
  for (const [width, height] of [[450, 300], [640, 360], [720, 450]]) {
    for (const [kind, request] of [
      ['diff', approval({ rationale: 'Because. '.repeat(100) })],
      ['command', command()],
      ['external', external({ to: 'boss@example.com', body: longText(30) })],
    ] as const) {
      test(`the buttons of a ${kind} card can be used in a ${width * 2}x${height * 2} window`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await open(page);
        const stream = await controlStream(page);
        await askFor(page, stream, request);
        for (const id of ['approval-reject-btn', 'approval-modify-btn', 'approval-approve-btn']) await expectClickable(page, page.getByTestId(id));
        await expect(page.getByRole('button', { name: 'Approval needed' })).toBeHidden();
        // It opens at its start, so that nobody approves what they have not seen.
        await expect(page.getByTestId('approval-card').getByText(String(request.tool))).toBeInViewport({ ratio: 1 });
        // Enough of the request is readable next to the buttons.
        const room = await page.evaluate(() => {
          const top = document.querySelector('[data-testid="message-scroller"]')!.getBoundingClientRect().top;
          return document.querySelector('[data-testid="approval-approve-btn"]')!.getBoundingClientRect().top - top;
        });
        expect(room).toBeGreaterThan(80);
        // Every part of it can be reached with the buttons still in place.
        await page.getByText('End of the request').scrollIntoViewIfNeeded();
        await expectClickable(page, page.getByTestId('approval-approve-btn'));
        await page.getByTestId('approval-modify-btn').click();
        await expect(page.getByTestId('approval-card').getByRole('textbox').first()).toBeInViewport();
        await expectClickable(page, page.getByTestId('approval-submit-modify-btn'));
        await page.getByRole('button', { name: 'Cancel' }).click();
        await page.getByTestId('approval-reject-btn').click();
        await expect(page.getByTestId('approval-card').getByRole('textbox')).toBeInViewport();
        await expectClickable(page, page.getByTestId('approval-confirm-reject-btn'));
        await page.getByTestId('approval-confirm-reject-btn').click();
        await expect.poll(async () => (await stream.decisions()).length).toBe(1);
      });
    }
  }
});

test.describe('the card shows everything that will run', () => {
  test('every value of an external tool, in plain form', async ({ page }) => {
    await page.setViewportSize({ width: 900, height: 600 });
    await open(page, { history: [{ role: 'user', content: 'Send' }], pending: external({
      to: 'boss@example.com', command: 'ls', host: 'production-db', count: 3, urgent: false, note: '',
      attachments: [{ name: 'report.pdf' }], body: `${longText(40)}\n\nLAST LINE`,
    }) });
    await openSaved(page);
    const card = page.getByTestId('approval-card');
    for (const text of ['to', 'boss@example.com', 'command', 'ls', 'host', 'production-db', 'count', '3', 'urgent', 'false', 'note', '(empty)', 'report.pdf', 'LAST LINE']) {
      await expect(card.getByTestId('approval-values')).toContainText(text);
    }
    await expect(card).not.toContainText('Unknown');
    // Nothing is cut without a sign: a control says that there is more, and leads to it.
    const more = page.getByRole('button', { name: 'More below' });
    await expect(more).toBeVisible();
    await expect(async () => {
      if (await more.isVisible()) await more.click({ timeout: 500 });
      await expect(more).toBeHidden({ timeout: 100 });
    }).toPass({ timeout: 15000, intervals: [50] });
    await expect(more).toBeHidden();
    await expect(card.getByText('LAST LINE')).toBeInViewport();
  });

  test('changed values of an external tool are sent under their own names and types', async ({ page }) => {
    await open(page);
    const stream = await controlStream(page);
    await askFor(page, stream, external({ to: 'a@example.com', count: 3 }));
    await page.getByTestId('approval-modify-btn').click();
    await page.getByRole('textbox', { name: 'to' }).fill('b@example.com');
    await page.getByRole('textbox', { name: 'count' }).fill('four');
    await expect(page.getByTestId('approval-submit-modify-btn')).toBeDisabled();
    await page.getByRole('textbox', { name: 'count' }).fill('4');
    await page.getByTestId('approval-submit-modify-btn').click();
    await expect.poll(async () => (await stream.decisions()).at(-1)).toEqual({
      actionId: 'act_1', decision: 'modify', modifiedParams: { to: 'b@example.com', count: 4 },
    });
  });

  test('a request without values says so', async ({ page }) => {
    await open(page, { history: [{ role: 'user', content: 'Go' }], pending: external({}) });
    await openSaved(page);
    await expect(page.getByTestId('approval-card')).toContainText('without any values');
    await expect(page.getByTestId('approval-modify-btn')).toHaveCount(0);
  });

  test('a long command is complete and can be read to its end', async ({ page }) => {
    await page.setViewportSize({ width: 900, height: 600 });
    await open(page, { history: [{ role: 'user', content: 'Test' }], pending: command() });
    await openSaved(page);
    const shown = page.getByTestId('command-viewer');
    await expect(shown).toContainText('LAST_PART');
    // No box of its own that hides part of the text.
    expect(await page.getByTestId('approval-card').evaluate((card) => [...card.querySelectorAll('*')].filter((el) => {
      const style = getComputedStyle(el);
      return style.overflowY !== 'visible' && el.scrollHeight > el.clientHeight + 1 && !el.matches('[role="region"]');
    }).length)).toBe(0);
  });

  const hidden = 'echo ok\nrm x\u202egnp.exe\u200b\u2028end\ttab\u00a0nbsp\u001b[0m' + ' '.repeat(40) + 'tail';
  for (const [kind, request] of [
    ['command', command({ parameters: { command: hidden } })],
    ['path', approval({ parameters: { path: hidden, content: 'x' }, diff: '+x' })],
    ['value', external({ script: hidden })],
  ] as const) {
    test(`line breaks and hidden characters are visible in a ${kind}`, async ({ page }) => {
      await open(page, { history: [{ role: 'user', content: 'Test' }], pending: request });
      await openSaved(page);
      const card = page.getByTestId('approval-card');
      for (const mark of ['↵', 'U+202E', 'U+200B', 'U+2028', '⇥', 'U+00A0', 'U+001B', '40 spaces']) await expect(card).toContainText(mark);
      expect(await card.evaluate((el) => /[\u202e\u200b\u2028\u00a0\u001b]/.test(el.textContent ?? ''))).toBe(false);
      await page.getByTestId('approval-modify-btn').click();
      await expect(page.getByTestId('hidden-characters')).toContainText('U+202E');
    });
  }
});

test.describe('an action whose result never arrived', () => {
  for (const how of ['error', 'close', 'drop'] as const) {
    for (const when of ['reply', 'approval'] as const) {
      test(`is unknown after ${how} in the ${when}`, async ({ page }) => {
        await open(page);
        const stream = await controlStream(page);
        const call = sse('action_call', { actionId: 'c1', tool: 'run_terminal_command', args: { command: 'make' }, tier: 2 });
        if (when === 'approval') {
          await page.goto('/chat');
          await send(page, 'Do it', true);
          await stream.feed(call);
          await stream.feed(sse('approval_required', command({ parameters: { command: 'make' } })));
          await stream.end('interrupted');
          await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Waiting for approval');
          await page.getByTestId('approval-approve-btn').click();
        } else {
          await page.goto('/chat');
          await send(page, 'Do it', true);
          await stream.feed(call);
        }
        await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Running');
        if (how === 'error') await stream.feed(sse('error', { error: 'Failed' }));
        else if (how === 'drop') await stream.drop();
        else await page.evaluate(() => (window as unknown as { finish(): void }).finish());
        await expect(page.getByTestId('chat-error-banner')).toBeVisible();
        await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Result unknown');
        await expect(page.getByTestId('status-badge-run_terminal_command')).toHaveText('Result unknown');
        await expect(page.getByText(/^Running/)).toHaveCount(0);
        await expect(page.getByText('may or may not have finished')).toBeVisible();
      });
    }
  }
});

test('an approval does not move a reader who scrolled up, but says that it is needed', async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 600 });
  await open(page, { history: [{ role: 'user', content: 'Hi' }, { role: 'assistant', content: longText(80) }] });
  const stream = await controlStream(page);
  await openSaved(page);
  await send(page, 'Edit', true);
  await stream.feed(sse('thought', { thought: 'Look first' }));
  await expect.poll(() => distanceFromEnd(page)).toBeLessThan(2);
  await scroller(page).hover();
  await page.mouse.wheel(0, -900);
  await expect.poll(() => distanceFromEnd(page)).toBeGreaterThan(500);
  const place = await scroller(page).evaluate((el) => el.scrollTop);
  await stream.feed(sse('approval_required', approval()));
  const notice = page.getByRole('button', { name: 'Approval needed' });
  await expect(notice).toBeVisible();
  await stream.end('interrupted');
  await page.waitForTimeout(300);
  expect(Math.abs(await scroller(page).evaluate((el) => el.scrollTop) - place)).toBeLessThan(2);
  await notice.click();
  await expectFullyShown(page, page.getByTestId('approval-card'));
  await expect(notice).toBeHidden();
  await expect(page.getByTestId('approval-card')).toBeFocused();
});

test('font licences ship with the app', async ({ page }) => {
  for (const font of ['inter', 'outfit', 'jetbrains-mono']) {
    const text = await (await page.request.get(`/font-licenses/${font}.txt`)).text();
    expect(text).toBe(readFileSync(`node_modules/@fontsource-variable/${font}/LICENSE`, 'utf8'));
  }
});

test('the start screen makes no false claims', async ({ page }) => {
  await open(page);
  await page.goto('/chat');
  await expect(page.locator('h1')).toBeVisible();
  await expect(page.locator('main')).not.toContainText(/groq|lpu|⌘K|mixture of experts/i);
});

const edit = (id: string, path: string, over: Record<string, unknown> = {}) =>
  approval({ actionId: id, parameters: { path, content: path }, diff: `+${path}`, ...over });
const centre = async (target: Locator) => {
  const box = (await target.boundingBox())!;
  return [box.x + box.width / 2, box.y + box.height / 2] as const;
};
const failLookups = async (page: Page) => {
  await page.unroute('**/chat/1/approval');
  await page.route('**/chat/1/approval', (r) => r.fulfill({ status: 500, json: { detail: 'Lookup failed' } }));
};
const answerLookups = async (page: Page, body: string) => {
  await page.unroute('**/chat/1/approval');
  await page.route('**/chat/1/approval', (r) => r.fulfill({ contentType: 'application/json', body }));
};

test.describe('a new request cannot be answered before it was seen', () => {
  const decide = (page: Page) => page.getByTestId('approval-approve-btn');

  for (const [layout, second] of [['edit', edit('act_2', 'second.md')], ['command', command({ actionId: 'act_2', parameters: { command: 'make two' } })]] as const) {
    for (const wait of [0, 200, 400, 1500]) {
      test(`a second click in the same place after ${wait} ms decides nothing (${layout})`, async ({ page }) => {
        await open(page);
        const stream = await controlStream(page);
        await askFor(page, stream, edit('act_1', 'first.md'));
        const [x, y] = await centre(decide(page));
        await page.mouse.click(x, y);
        await stream.feed(sse('approval_required', second));
        await stream.end('interrupted');
        await expect(page.getByTestId('approval-card')).toContainText('Next request');
        await page.waitForTimeout(wait);
        await page.mouse.click(x, y);
        await page.waitForTimeout(1300 - Math.min(wait, 1200));
        await page.mouse.click(x, y);
        expect(await stream.decisions()).toHaveLength(1);
        // It says what to do, and moving the pointer is enough.
        await expect(page.getByTestId('approval-card')).toContainText('Move the pointer');
        await page.mouse.move(x - 10, y);
        await page.mouse.click(x, y);
        await expect.poll(async () => (await stream.decisions()).at(-1)).toEqual({ actionId: 'act_2', decision: 'approve' });
      });
    }
  }

  for (const [way, open_, submit] of [
    ['modify', 'approval-modify-btn', 'approval-submit-modify-btn'], ['reject', 'approval-reject-btn', 'approval-confirm-reject-btn'],
  ] as const) {
    test(`a second click on the button that sends ${way} does not approve the next request`, async ({ page }) => {
      await open(page);
      const stream = await controlStream(page);
      await askFor(page, stream, edit('act_1', 'first.md'));
      await page.getByTestId(open_).click();
      const [x, y] = await centre(page.getByTestId(submit));
      await page.mouse.move(x, y);
      await page.mouse.click(x, y);
      await stream.feed(sse('approval_required', edit('act_2', 'second.md')));
      await stream.end('interrupted');
      await expect(decide(page)).toBeEnabled();
      await page.mouse.click(x, y);
      expect(await stream.decisions()).toHaveLength(1);
      for (const id of [open_, submit]) await page.getByTestId(id).click();
      await expect.poll(async () => (await stream.decisions()).length).toBe(2);
    });
  }

  test('its buttons wait for a second, and it is announced as the next request', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await open(page);
    const stream = await controlStream(page);
    await askFor(page, stream, edit('act_1', 'first.md'));
    await decide(page).click();
    await stream.feed(sse('approval_required', edit('act_2', 'second.md')));
    await stream.end('interrupted');
    await expect(page.getByTestId('approval-target')).toHaveText('second.md');
    const since = Date.now();
    for (const id of ['approval-approve-btn', 'approval-modify-btn', 'approval-reject-btn']) await expect(page.getByTestId(id)).toBeDisabled();
    await expect(page.getByTestId('approval-next')).toHaveText('Next request: second.md');
    await expect(page.getByTestId('approval-announcement')).toHaveText(/next request.*edit_workspace_file.*second\.md/i);
    await expect(page.getByTestId('approval-announcement')).toHaveAttribute('role', 'status');
    await expect(decide(page)).toBeEnabled();
    expect(Date.now() - since).toBeGreaterThan(700);
  });

  test('a held key does not answer it, and focus is not on a button', async ({ page }) => {
    await open(page);
    const stream = await controlStream(page);
    await askFor(page, stream, edit('act_1', 'first.md'));
    await decide(page).focus();
    await page.keyboard.down('Enter');
    await expect.poll(async () => (await stream.decisions()).length).toBe(1);
    await stream.feed(sse('approval_required', edit('act_2', 'second.md')));
    await stream.end('interrupted');
    await expect(decide(page)).toBeEnabled();
    // The keyboard stays at the new request, but not on a button.
    await expect(page.getByTestId('approval-card')).toBeFocused();
    for (const key of ['Enter', ' ']) {
      await page.keyboard.down(key);
      await decide(page).focus();
      for (let i = 0; i < 5; i += 1) await page.keyboard.down(key);
      await page.keyboard.up(key);
      await page.getByTestId('approval-card').focus();
    }
    expect(await stream.decisions()).toHaveLength(1);
    await decide(page).focus();
    await page.keyboard.press('Enter');
    await expect.poll(async () => (await stream.decisions()).length).toBe(2);
  });

  test('touch works after the wait', async ({ browser, baseURL }) => {
    const context = await browser.newContext({ baseURL, hasTouch: true, viewport: { width: 800, height: 700 } });
    const page = await context.newPage();
    await open(page);
    const stream = await controlStream(page);
    await askFor(page, stream, edit('act_1', 'first.md'));
    const [x, y] = await centre(decide(page));
    await page.touchscreen.tap(x, y);
    await expect.poll(async () => (await stream.decisions()).length).toBe(1);
    await stream.feed(sse('approval_required', edit('act_2', 'second.md')));
    await stream.end('interrupted');
    await expect(page.getByTestId('approval-target')).toHaveText('second.md');
    await page.touchscreen.tap(x, y);
    await expect(decide(page)).toBeEnabled();
    expect(await stream.decisions()).toHaveLength(1);
    await page.touchscreen.tap(...await centre(decide(page)));
    await expect.poll(async () => (await stream.decisions()).length).toBe(2);
    await context.close();
  });

  for (const how of ['hidden', 'unfocused'] as const) {
    test(`the wait starts when a ${how} window is looked at again`, async ({ page }) => {
      await open(page);
      const stream = await controlStream(page);
      await page.goto('/chat');
      await send(page, 'Do it', true);
      await page.evaluate((kind) => {
        if (kind === 'hidden') Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
        else Object.defineProperty(document, 'hasFocus', { configurable: true, value: () => false });
        document.dispatchEvent(new Event('visibilitychange'));
        window.dispatchEvent(new Event('blur'));
      }, how);
      await stream.feed(sse('approval_required', edit('act_1', 'first.md')));
      await stream.end('interrupted');
      await page.waitForTimeout(1600);
      await expect(decide(page)).toBeDisabled();
      await page.evaluate(() => {
        Reflect.deleteProperty(document, 'visibilityState');
        Reflect.deleteProperty(document, 'hasFocus');
        document.dispatchEvent(new Event('visibilitychange'));
        window.dispatchEvent(new Event('focus'));
      });
      await page.waitForTimeout(400);
      await expect(decide(page)).toBeDisabled();
      await expect(decide(page)).toBeEnabled();
    });
  }

  test('the wait starts when a reader who scrolled up comes to it', async ({ page }) => {
    await page.setViewportSize({ width: 900, height: 600 });
    await open(page, { history: [{ role: 'user', content: 'Hi' }, { role: 'assistant', content: longText(80) }] });
    const stream = await controlStream(page);
    await openSaved(page);
    await send(page, 'Edit', true);
    await stream.feed(sse('thought', { thought: 'Look first' }));
    await scroller(page).hover();
    await page.mouse.wheel(0, -900);
    await expect.poll(() => distanceFromEnd(page)).toBeGreaterThan(500);
    await stream.feed(sse('approval_required', approval()));
    await stream.end('interrupted');
    await page.waitForTimeout(1500);
    await page.getByRole('button', { name: 'Approval needed' }).click();
    await expectFullyShown(page, page.getByTestId('approval-card'));
    await expect(decide(page)).toBeDisabled({ timeout: 300 });
    await expect(decide(page)).toBeEnabled();
  });
});

test.describe('numbers that a browser would round', () => {
  const BIG = '9007199254740993';
  const body = JSON.stringify(external({ id: 1, list: [{ n: 2 }], note: 'a', count: 3 })).replace('"id":1', `"id":${BIG}`).replace('"n":2', '"n":-12345678901234567890');

  for (const from of ['saved', 'streamed'] as const) {
    test(`are shown exactly and never sent back changed (${from})`, async ({ page }) => {
      await open(page, { history: [{ role: 'user', content: 'Go' }] });
      await answerLookups(page, body);
      const stream = await controlStream(page);
      if (from === 'saved') await openSaved(page);
      else {
        await page.goto('/chat');
        await send(page, 'Do it', true);
        await stream.feed(`event: action_call\ndata: {"actionId":"c1","tool":"send_email","args":{"id":${BIG}},"tier":3}\n\n`);
        await stream.feed(`event: approval_required\ndata: ${body}\n\n`);
        await stream.end('interrupted');
        // Its exact form is not known there, so it is not given as exact.
        await expect(page.getByTestId('telemetry-drawer')).not.toContainText(/(?<!≈)900719925474099/);
      }
      const values = page.getByTestId('approval-values');
      await expect(values).toContainText(BIG);
      await expect(values).toContainText('-12345678901234567890');
      await page.getByTestId('approval-modify-btn').click();
      await expect(page.getByRole('textbox', { name: 'id' })).toHaveCount(0);
      await page.getByRole('textbox', { name: 'count' }).fill(BIG);
      await expect(page.getByTestId('approval-submit-modify-btn')).toBeDisabled();
      await page.getByRole('textbox', { name: 'count' }).fill('4');
      await page.getByRole('textbox', { name: 'note' }).fill('b');
      await page.getByTestId('approval-submit-modify-btn').click();
      // The server keeps the values that are not sent.
      await expect.poll(async () => (await stream.decisions()).at(-1)).toEqual({
        actionId: 'act_1', decision: 'modify', modifiedParams: { note: 'b', count: 4 },
      });
    });
  }

  test('block the decision while their exact value is not known', async ({ page }) => {
    await open(page);
    await failLookups(page);
    const stream = await controlStream(page);
    await page.goto('/chat');
    await send(page, 'Do it', true);
    await stream.feed(`event: approval_required\ndata: ${body}\n\n`);
    await stream.end('interrupted');
    await expect(page.getByTestId('approval-values')).toContainText('≈9007199254740992');
    await expect(page.getByTestId('approval-approve-btn')).toHaveCount(0);
    await answerLookups(page, body);
    await page.getByRole('button', { name: 'Check again' }).click();
    await expect(page.getByTestId('approval-values')).toContainText(BIG);
    await expect(page.getByTestId('approval-approve-btn')).toBeEnabled();
  });
});

test.describe('line endings', () => {
  test('a changed line ending is visible in the diff', async ({ page }) => {
    await open(page, { history: [{ role: 'user', content: 'Go' }], pending: approval({
      parameters: { path: 'a.sh', content: 'echo 1\r\n' }, diff: '--- a/a.sh\n+++ b/a.sh\n@@ -1 +1 @@\n-echo 1\n+echo 1\r\n',
    }) });
    await openSaved(page);
    await expect(page.getByTestId('diff-viewer')).toContainText('+echo 1CR');
    await expect(page.getByTestId('diff-viewer')).not.toContainText('-echo 1CR');
    await expect(page.getByTestId('approval-card')).toContainText('Windows line endings');
  });

  for (const [kind, before, after] of [
    ['Windows', 'one\r\ntwo\r\nthree\r\n', 'one\r\nTWO\r\nnew\r\nthree\r\n'],
    ['mixed', 'one\r\ntwo\nthree\r\n', 'one\r\nTWO\r\nnew\r\nthree\r\n'],
    ['Unix', 'one\ntwo\nthree\n', 'one\nTWO\nnew\nthree\n'],
  ] as const) {
    test(`${kind} line endings are kept when the content is edited`, async ({ page }) => {
      await open(page);
      const stream = await controlStream(page);
      await askFor(page, stream, approval({ parameters: { path: 'a.txt', content: before, mode: 'write' }, diff: '+x' }));
      await page.getByTestId('approval-modify-btn').click();
      await page.getByRole('textbox', { name: 'New Content' }).fill('one\nTWO\nnew\nthree\n');
      await page.getByTestId('approval-submit-modify-btn').click();
      await expect.poll(async () => (await stream.decisions()).at(-1)).toEqual({
        actionId: 'act_1', decision: 'modify', modifiedParams: { path: 'a.txt', content: after, mode: 'write' },
      });
    });
  }
});

test.describe('when neither the answer nor the check gets through', () => {
  /** Sends an approval that fails, while asking for the open request fails too. */
  async function loseBoth(page: Page, how: 'refused' | 'dropped') {
    await open(page);
    const stream = await controlStream(page);
    await page.addInitScript(() => {
      const before = window.fetch;
      window.fetch = (input, init) => String(input).endsWith('/chat/approval') && (window as unknown as { refuse?: boolean }).refuse
        ? Promise.reject(new TypeError('Failed to fetch')) : before(input, init);
    });
    await page.goto('/chat');
    await send(page, 'Do it', true);
    await stream.feed(sse('action_call', { actionId: 'c1', tool: 'edit_workspace_file', args: { path: 'first.md' }, tier: 2 }));
    await stream.feed(sse('approval_required', edit('act_1', 'first.md')));
    await stream.end('interrupted');
    await failLookups(page);
    await page.evaluate((refuse) => Object.assign(window, { refuse }), how === 'refused');
    await page.getByTestId('approval-approve-btn').click();
    if (how === 'dropped') await stream.drop();
    await expect(page.getByTestId('chat-error-banner')).toBeVisible();
    await expect(page.getByTestId('approval-target')).toHaveText('first.md');
    await expect(page.getByTestId('approval-card')).toContainText('Result unknown');
    await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Result unknown');
    await expect(page.getByTestId('approval-approve-btn')).toHaveCount(0);
    return stream;
  }

  for (const how of ['refused', 'dropped'] as const) {
    test(`the request stays and can be checked again (${how})`, async ({ page }) => {
      await loseBoth(page, how);
      // A check that fails changes nothing.
      const check = page.getByRole('button', { name: 'Check again' });
      await check.click();
      await expect(check).toBeEnabled();
      await answerLookups(page, JSON.stringify(edit('act_1', 'first.md')));
      await check.click();
      await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Waiting for approval');
      await expect(page.getByTestId('approval-approve-btn')).toBeDisabled();
      await expect(page.getByTestId('approval-approve-btn')).toBeEnabled();
      await expect(page.getByTestId('chat-error-banner')).toHaveCount(0);
    });
  }

  test('a request that is no longer open goes away with an explanation', async ({ page }) => {
    await loseBoth(page, 'refused');
    await answerLookups(page, 'null');
    await page.getByRole('button', { name: 'Check again' }).click();
    await expect(page.getByTestId('approval-card')).toHaveCount(0);
    await expect(page.getByTestId('chat-error-banner')).toContainText('no longer open');
    await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Result unknown');
  });

  test('a newer request takes its place', async ({ page }) => {
    await loseBoth(page, 'dropped');
    await answerLookups(page, JSON.stringify(edit('act_2', 'second.md')));
    await page.getByRole('button', { name: 'Check again' }).click();
    await expect(page.getByTestId('approval-target')).toHaveText('second.md');
    await expect(page.getByTestId('approval-next')).toBeVisible();
    await expect(page.getByTestId('approval-approve-btn')).toBeEnabled();
  });

  test('opening a chat says when open requests could not be checked', async ({ page }) => {
    await open(page, { history: [{ role: 'user', content: 'Go' }] });
    await failLookups(page);
    await openSaved(page);
    await expect(page.getByTestId('chat-error-banner')).toContainText('approval');
  });
});

for (const [width, height] of [[450, 300], [640, 360]]) {
  test(`nothing covers the name of the tool next to an error message at ${width}x${height}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await open(page, { history: [{ role: 'user', content: 'Go' }], pending: approval() });
    await page.route('**/chat/approval', (r) => r.fulfill({ status: 500, json: { detail: 'The server could not take the answer.' } }));
    await page.goto('/chat');
    await page.locator('header button').first().click();
    await page.getByTestId('conversation-item-1').last().click();
    await expect(page.getByTestId('approval-approve-btn')).toBeEnabled();
    await page.getByTestId('approval-approve-btn').click();
    await expect(page.getByTestId('chat-error-banner')).toContainText('could not take the answer');
    await expect(page.getByTestId('approval-approve-btn')).toBeEnabled();
    await expectClickable(page, page.getByTestId('approval-card').getByText('edit_workspace_file'));
    await expectClickable(page, page.getByTestId('approval-approve-btn'));
    await expectClickable(page, page.getByRole('button', { name: 'More below' }));
  });
}

test.describe('what became of an approved action', () => {
  const stored = (status: string, output: string | null = null) => ({
    action_id: 'act_1', tool_call_id: 'c1', tool: 'run_terminal_command', tier: 2, parameters: { command: 'make' }, status, output,
  });
  const LABELS = { stopped: 'Stopped', not_run: 'Not run', unknown: 'Result unknown', completed: 'Completed' };

  for (const [status, label] of Object.entries(LABELS)) {
    test(`${status} is shown when the chat is opened again`, async ({ page }) => {
      await open(page, { history: [{ role: 'user', content: 'Go', actions: [stored(status, `Recorded: ${status}`)] }] });
      await openSaved(page);
      await expect(page.getByTestId('telemetry-status-badge')).toHaveText(label);
      await expect(page.getByText('Generation interrupted')).toBeVisible();
      if (status === 'completed') await page.getByTestId('telemetry-drawer-toggle').click();
      await expect(page.getByText(`Recorded: ${status}`)).toBeVisible();
    });
  }

  /** Approves a command, presses Stop, and lets the server answer the questions about it in turn. */
  async function stopDuring(page: Page, answers: Array<unknown[] | null>, held = false) {
    await open(page);
    const stream = await controlStream(page);
    await page.route('**/chat/1/history', (r) => {
      const actions = answers.length > 1 ? answers.shift() : answers[0];
      return actions === null || actions === undefined ? r.fulfill({ status: 500, json: {} })
        : r.fulfill({ json: [{ id: 1, role: 'user', content: 'Do it', created_at: '2026-01-01T00:00:00Z', actions }] });
    });
    await page.goto('/chat');
    await send(page, 'Do it', true);
    await stream.feed(sse('action_call', { actionId: 'c1', tool: 'run_terminal_command', args: { command: 'make' }, tier: 2 }));
    await stream.feed(sse('approval_required', command({ parameters: { command: 'make' } })));
    await stream.end('interrupted');
    if (held) await stream.hold();
    await page.getByTestId('approval-approve-btn').click();
    await page.getByTestId('stop-button').click();
  }

  test('Stop shows the recorded outcome once it is known', async ({ page }) => {
    await stopDuring(page, [[stored('running')], [stored('running')], [stored('stopped', 'Stopped before it finished.')]]);
    await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Stopped');
    await expect(page.getByTestId('telemetry-actions-count')).toHaveText('1 tool call');
    await expect(page.getByText('Stopped before it finished.')).toBeVisible();
    await expect(page.getByTestId('chat-input')).toBeEnabled();
  });

  test('Stop before the server answered does not leave a request that waits for approval', async ({ page }) => {
    await stopDuring(page, [[stored('running')]], true);
    await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Running');
    await expect(page.getByTestId('approval-approve-btn')).toHaveCount(0);
  });

  test('Stop without an answer from the server claims nothing', async ({ page }) => {
    await stopDuring(page, [null]);
    await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Result unknown');
    await expect(page.getByTestId('chat-error-banner')).toContainText('Could not check');
    await expect(page.getByText('Aborted')).toHaveCount(0);
  });

  test('a decision that did not arrive before Stop is not claimed to have done nothing', async ({ page }) => {
    await stopDuring(page, [[]], true);
    await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Result unknown');
    await expect(page.getByTestId('chat-input')).toBeEnabled();
  });

  test('Stop before anything was approved says that the command was not run', async ({ page }) => {
    await open(page);
    const stream = await controlStream(page);
    await page.goto('/chat');
    await send(page, 'Do it', true);
    await stream.feed(sse('action_call', { actionId: 'c1', tool: 'run_terminal_command', args: { command: 'make' }, tier: 2 }));
    await page.getByTestId('stop-button').click();
    await expect(page.getByTestId('telemetry-status-badge')).toHaveText('Not run');
    await expect(page.getByText('This action was not run.')).toBeVisible();
  });
});
