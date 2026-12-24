# Project status

Updated: 24 December 2026

GPTCraft is becoming an app that people install on a Mac or Windows PC ([ADR 0005](adr/0005-installed-app-instead-of-hosted-service.md)). **There is no app to install yet.** This repository holds the web version, and the desktop app will reuse its code.

| State | Meaning |
|---|---|
| Works today | In this repository, with tests |
| Being built or tested | Work has started. Nothing in this list can be used yet |
| Planned | Decided, not started |

## Works today: the web version

**Chat**
- Replies appear as they are written and can be stopped. A reply that breaks off is marked as interrupted, also when the provider closes the connection without an error but never says that the reply is complete. The text of an interrupted reply is not saved. An answer that was cut, for example at its maximum length, is saved with a note that says why. Actions in a reply that was cut are never run or offered for approval.
- Each message reaches the model once and in order. The model always gets the message it is answering, then the newest messages and steps that fit: 10 messages in total and about 6,000 estimated tokens besides that message. Only a newest step with many tool calls can hold more messages. Long results are shortened, and the model is told when something was left out.
- Conversations are saved, can be continued and deleted. Deleting one also deletes its saved agent state and approvals.
- Two models through Groq, GPT-OSS 20B and 120B. A provider error is shown as an error, never as an invented reply.
- Custom instructions and remembered facts, stored in the database and matched with fixed rules.

**Agent Studio** (the `agent` mode)
- Tools to read, list and search files, to edit a file and to run a command, for one folder. The folder limit covers the file tools. A command gets only a path check, not a sandbox, so its approval matters most.
- Edits and commands wait for approval. An approved action runs once. An edit is refused if the file changed after it was shown.
- Stop ends a running command and the programs it started, as far as they can be found (see the known problems). The screen then says whether the action was stopped, had already finished, or has an unknown result. The outcome is saved, shown again after a reload and told to the model. This also holds for a lost connection and for the time limit. It is tested on a Mac and on Linux. The Windows part has only been tested with stand-ins for the Windows functions.
- MCP servers over `stdio` and `sse`. Their tools need approval unless configured otherwise.
- The built-in tools and local `stdio` MCP servers are **off by default**. `GPTCRAFT_SINGLE_OPERATOR=true` turns them on, for a trusted person on their own computer only.

**Data and accounts**
- The backend runs on SQLite or PostgreSQL. One command creates or upgrades either.
- Accounts with email and password or Google, and daily quotas for the `free`, `super` and `hyper` plans. Public plan changes are disabled, because there is no billing.

**Development**
- One check command, `scripts/verify.py`, runs on Mac, Windows and Linux and in CI.
- `scripts/dev_podman.py` builds and starts the web app, backend and database in containers.

### Known problems

- The page stays blank if `VITE_SUPABASE_URL` is empty or not a valid address.
- The sign-in and sign-up forms work only with a Supabase project. For development, `scripts/dev_podman.py open` signs in without one.
- On a Mac and on Linux, a program that a command starts separately can go on running after Stop, after the time limit and after the command has finished. The app cannot always see it. After a stop it says that this is possible, and if it does see such a program it shows the result as unknown. This stays a limit until commands run in a sandbox.
- Stop cannot take back a request that an MCP server already received. The result is unknown until the server answers.
- After a reload, actions that needed no approval, such as reading a file, are missing from the conversation ([#37](https://github.com/Nitsh-kumar/GPT_craft/issues/37)).
- An approved action has been seen twice on the screen, once as still running ([#40](https://github.com/Nitsh-kumar/GPT_craft/issues/40)).
- Opening another conversation stops the reply that is being written ([#41](https://github.com/Nitsh-kumar/GPT_craft/issues/41)).
- The hosted version is not ready for many untrusted users. The application connects as the database owner, which row-level security does not restrict. See the [readiness review](PRODUCTION_READINESS_2026-12-18.md).

## Being built or tested

- **App window with the Python agent inside:** a throwaway test passed on a Mac and on GitHub's Windows machine ([results](adr/0006-tauri-shell-with-python-child-process.md#evidence)). A real Windows PC is still missing.
- **Which local models are good enough:** tests have started. No model has been chosen.
- **First run:** a clickable mock-up exists. Nobody outside the project has tried it yet.
- **Chat screen:** fixes for display defects.

The desktop app itself starts only when the window test passes on a real Windows PC, a local model passes the tests, and people can finish the mock-up without help.

## Planned

In this order. Each step is a release of its own.

1. **An assistant that sets itself up:** checks the computer, recommends and downloads a model, then chats privately. Guided cloud setup for weaker computers. Signed installers for Mac and Windows.
2. **Questions about my files:** read-only, in one folder that the user picks.
3. **Changes to my files:** through one [permission broker](adr/0009-one-permission-broker.md), with an approval window and undo. Automatic updates.
4. **Commands and MCP servers:** in a sandbox on the Mac. On Windows only when a real sandbox exists.

**Not part of this plan:** separate sandboxes for users of a hosted service, billing, and new hosted features.
