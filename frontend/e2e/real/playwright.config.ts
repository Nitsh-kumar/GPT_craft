import { randomUUID } from 'node:crypto';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig, devices } from '@playwright/test';

/**
 * The real screen against the real backend, with a scripted model and a temporary
 * database and workspace. From frontend/: npx playwright test -c e2e/real
 */
const here = path.dirname(fileURLToPath(import.meta.url));
const first = Number(process.env.REAL_E2E_PORT ?? 3471);
const [model, api, web] = [first, first + 1, first + 2].map((port) => `http://127.0.0.1:${port}`);
const data = (process.env.REAL_E2E_DIR ??= mkdtempSync(path.join(tmpdir(), 'gptcraft-real-')));
process.env.REAL_E2E_API = api;
mkdirSync(path.join(data, 'workspace'), { recursive: true });
const python = 'uv run --locked python';

export default defineConfig({
  testDir: here,
  testMatch: '*.real.ts',
  outputDir: path.join(data, 'results'),
  timeout: 45000,
  expect: { timeout: 10000 },
  workers: 1,
  reporter: 'list',
  use: { baseURL: web, launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE } },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: [
    {
      command: `${python} "${path.join(here, 'model.py')}" ${first} "${path.join(data, 'requests.log')}"`,
      cwd: path.join(here, '../../../backend'), port: first, reuseExistingServer: false,
    },
    {
      command: `${python} -m app.db.migrate && ${python} -m uvicorn app.main:app --host 127.0.0.1 --port ${first + 1}`,
      cwd: path.join(here, '../../../backend'), url: `${api}/health`, reuseExistingServer: false,
      env: {
        DATABASE_URL: `sqlite:///${path.join(data, 'app.db')}`, SECRET_KEY: randomUUID(),
        GROQ_API_KEY: 'example', GROQ_BASE_URL: model, NO_PROXY: '127.0.0.1', FRONTEND_URL: web,
        GPTCRAFT_SINGLE_OPERATOR: 'true', GPTCRAFT_WORKSPACE_ROOT: path.join(data, 'workspace'),
        GENERATION_TIMEOUT_SECONDS: '6', CHAT_BURST_LIMIT: '100', GOOGLE_CLIENT_ID: '', SUPABASE_URL: '',
      },
    },
    {
      command: `npx vite --port=${first + 2} --host=127.0.0.1 --strictPort`,
      cwd: path.join(here, '../..'), url: web, reuseExistingServer: false,
      env: {
        DISABLE_HMR: 'true', VITE_API_BASE_URL: api,
        VITE_SUPABASE_URL: 'https://offline.invalid', VITE_SUPABASE_ANON_KEY: 'offline-public-test-key',
      },
    },
  ],
});
