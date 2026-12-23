# An installed app for Mac and Windows instead of a hosted service

**Status:** Accepted, 24 December 2026. Not built yet. Supersedes the hosted direction in ADR 0002 and the proposal in ADR 0004.

## Context
The goal is a personal assistant that works with a person's own files. A hosted service would need a separate sandbox per user, tenant isolation enforced by the database, and verified billing before it could do that for strangers. None of these exists. An installed app keeps the files on the person's own computer and has one user.

## Decision
1. Build an app that people install on Apple silicon Macs and Windows x64 PCs. Intel Macs are out, because macOS 27 no longer supports them. Windows ARM waits for demand, but dependencies must not rule it out.
2. Setup comes before features: install, open, press one button, chat. Local use needs no account, key, terminal or second program.
3. Add abilities in this order, each in its own release: private chat, read-only questions about a chosen folder, file changes with approval and undo, then commands and MCP servers.
4. Keep the hosted version working and secure, and add no features to it. Plans, quotas, login and PostgreSQL belong to that version only.

## Evidence
- The technical base works in a throwaway test, see [ADR 0006](0006-tauri-shell-with-python-child-process.md).
- **Not known:** whether people prefer this to existing local model apps. A clickable mock-up is ready, but the trial with five people has not taken place.

## What would change it
- Fewer than four of the five testers finish the first run without help, or they say they would not use it.
- The owner decides to invest in the hosted version again. ADR 0004 is then the starting point.
