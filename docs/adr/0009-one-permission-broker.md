# One permission broker for all actions

**Status:** Accepted, 24 December 2026. Not built yet. Until it exists, [ADR 0003](0003-hitl-interruption-and-approval-protocol.md) describes the approvals in the code. Supersedes ADR 0002 and ADR 0003 for the desktop app.

## Context
Today the Python process that reads untrusted text also stores the approval, checks it and runs the action. One fault there affects all three. On a personal computer an action can reach everything the person owns.

## Decision
1. One broker in the Rust layer decides about every action that changes files, runs a command or uses a connection. The agent asks, the broker answers. There is no second path, also not for MCP tools.
2. The action that runs is exactly the one that was shown. Each approval works once.
3. Approval happens in a window of its own. Neither the agent nor the chat window can approve.
4. A file that changed after the window opened is not overwritten. Every file edit can be undone.
5. Commands run only inside a sandbox that limits files and network. A system without one gets no commands.
6. No action ships before the broker. The earlier releases contain no edit, command or MCP tools. They read only the folder a person chose, and ask before file contents go to a cloud model.

## Evidence
- In our tests, one good model opened another file because a document told it to. Limits must therefore be enforced by the app and not left to the model.
- The shipped code already runs an approved action once and refuses an edit when the file has changed ([tests](../../backend/tests/test_approval_safety.py)). These rules carry over to the broker.
- **Not known:** whether the network can be blocked reliably for commands on a Mac. No sandbox for Windows has been chosen.

## What would change it
- A system permission service on both platforms that shows and enforces the exact action. It could replace parts of the broker.
- The Rust layer cannot stay separate from the agent, for example because ADR 0006 is reversed.
