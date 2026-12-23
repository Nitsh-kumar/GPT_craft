# Frontend instructions

React 19, TypeScript, Vite 6, React Router 7 and Tailwind CSS v4. Run `npm ci` from `frontend/`. The desktop app will show this interface in its window ([ADR 0006](../docs/adr/0006-tauri-shell-with-python-child-process.md)).

## Rules

- **Secrets:** This code is readable by anyone who has the app. Provider keys, signing secrets and Supabase service-role keys never belong here or in a `VITE_*` variable. No AI provider SDKs.
- **Requests:** Send backend calls through [`src/services/`](src/services/api.ts), never directly from a component. This keeps one place to switch when the desktop app replaces HTTP.
- **No new outside requests:** Fonts, images and scripts ship with the app. The Google Fonts link in `index.html` is a known exception that the desktop build must drop.
- **Contracts:** Keep [`src/types/index.ts`](src/types/index.ts) equal to the schemas in `backend/app/schemas/`. Field names and casing are in [`docs/OPERATIONS.md`](../docs/OPERATIONS.md#contracts). Avoid `any`.
- **Streaming:** Read replies and agent events through [`src/services/stream.ts`](src/services/stream.ts), which uses [`src/utils/sseParser.ts`](src/utils/sseParser.ts). A stream that ends without `done` was interrupted.
- **Structure:** Pages stay thin, state lives in `src/hooks/`, reusable parts in `src/components/`. Handle loading, empty, error and stopped states.
- **Look:** Use the tokens in [`src/index.css`](src/index.css) as described in [`DESIGN.md`](../DESIGN.md).
- **Wording:** Use everyday words in text that users read. Technical terms belong in advanced settings.

## Checks

The [check command](../AGENTS.md#check-command) with `--only frontend` runs types, lint, unit tests, stream tests and the build. Add `e2e` after changing screens or streaming. It needs `npx playwright install chromium` once and port 3000 free.

## Hosted version only

Sign-in uses Supabase ([`src/context/AuthContext.tsx`](src/context/AuthContext.tsx)). Plans, quotas and the subscription page exist only here. The desktop app has none of them.
