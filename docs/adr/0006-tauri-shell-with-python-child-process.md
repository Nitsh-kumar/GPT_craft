# Tauri 2 shell with the Python agent as a child process

**Status:** Accepted, 24 December 2026. Proven in a throwaway test. The app itself is not built yet.

## Context
The app needs a window, access to hardware and processes, and the existing agent. Rewriting the agent in Rust would discard working LangGraph code for little gain: the backend adds about 16 ms to a turn, while the model takes seconds. A local web server for the agent would give other programs and web pages something to connect to.

## Decision
1. Use Tauri 2 for the window and show the existing React interface in it.
2. Write only the system and trust layer in Rust: hardware check, downloads, process control, key storage and permissions.
3. Keep the FastAPI and LangGraph code. The app starts it as a child process and talks to it over stdin and stdout. The agent opens no port and exits when the pipe closes.
4. Ship an ordinary embedded Python with precompiled files. PyInstaller breaks MCP servers that are started with `python`.

## Evidence
A Tauri 2.13 window ran the unmodified backend with a fake model, December 2026. The code is on the branch `spike/desktop-shell` and must not be merged.

| Check | Apple silicon Mac | GitHub Windows Server 2025 |
|---|---|---|
| Messages received during a 10-minute reply | 12,000 of 12,000, in order | 12,000 of 12,000, in order |
| Open ports | None | None |
| Processes left after quit and force-quit | None | None |
| Agent ready, repeat starts | 1.0 s | 3.6 s |
| Agent ready, first start on a fresh machine | Not measured | 10.5 s |

- The window was hidden during the Mac run. The long Windows run did not record this. A 45-second Windows run did, and also passed.
- **Not tested:** a real Windows PC, antivirus programs, graphics cards and a signed build.

## What would change it
- A fault in the window or the pipe on a real Windows PC.
- Repeat starts over 5 seconds there, or antivirus programs that block the agent. Either reopens the choice of Python.
- Signing the embedded Python files proves unreliable. That reopens the packaging only.
