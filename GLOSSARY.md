# GPTCraft Glossary

Use these terms in code, issues and documents. Text that users of the app read uses everyday words instead. Terms marked _planned_ have no code yet, see [`docs/PROJECT_STATUS.md`](docs/PROJECT_STATUS.md).

## The product

**Desktop App** (_planned_):
The program that people install on a Mac or Windows PC. It has one user, no login and no plans.
_Avoid_: Client, launcher

**Hosted Version**:
The web application with accounts, plans and quotas. It is kept working and gets no new features.
_Avoid_: SaaS, platform, cloud version

**Agent**:
The Python process that runs the conversation, calls the model and asks for actions.
_Avoid_: Bot, copilot

**First Run** (_planned_):
Everything between opening the installed app for the first time and the first reply.
_Avoid_: Onboarding wizard, installation

## Models

**Local Model**:
A language model that runs on the user's own computer.
_Avoid_: Offline model, edge model

**Cloud Model**:
A language model that runs on another company's servers. The desktop app uses one only after the user chooses it.
_Avoid_: Remote model, API model

**Hardware Profile** (_planned_):
What the app found out about the computer. A value it could not read is marked as unknown, never as zero.
_Avoid_: Specs, fingerprint

**Catalogue** (_planned_):
The list of local models the app may offer, with file, size, licence and test results.
_Avoid_: Registry, model store

**Capability Rank** (_planned_):
The order of models by our own test results.
_Avoid_: Benchmark score

**Fit** (_planned_):
Whether a model's memory needs match a computer: `fits`, `tight`, `offload`, `no` or `unknown`.
_Avoid_: Compatibility

**Advice** (_planned_):
The app's recommendation of one model, with reasons and alternatives.
_Avoid_: Auto-selection

## Actions and permission

**Action**:
One use of a tool that the agent asks for.
_Avoid_: Function run, step

**Approval**:
The user's permission for exactly one shown action. It works once. Today the user answers `approve`, `modify` or `reject` on a card in the chat.
_Avoid_: Confirmation, consent

**Permission Broker** (_planned_):
The one part of the desktop app that decides whether an action may run. It is separate from the agent.
_Avoid_: Permission manager, guard

**Approval Window** (_planned_):
The window, separate from the chat, where the user approves an action of the desktop app.
_Avoid_: Popup, modal

**Sandbox** (_planned_):
Limits set by the operating system on what a command can read, change or contact. An approval is not a sandbox.
_Avoid_: Path check, container

**MCP Server**:
A separate program that offers tools to the agent through the Model Context Protocol.
_Avoid_: Plugin, extension

## Conversation

**Conversation**:
An ordered list of messages that can be continued later.
_Avoid_: Chat session, thread

**Message**:
One entry in a conversation, from the `user`, the `assistant` or the `system`.
_Avoid_: Bubble, prompt

**Event**:
One typed part of a streamed reply, such as a piece of text or a request for approval.
_Avoid_: Packet

## Hosted version and current code

**Plan**:
What an account may use: `free`, `super` or `hyper`.
_Avoid_: Subscription tier, package

**Quota**:
The tokens and requests an account may use in one UTC day.
_Avoid_: Budget, balance

**Mode**:
The `standard`, `architect`, `code`, `brainstorm` and `agent` settings of the current chat. Only `agent`, shown as Agent Studio, uses tools. The desktop app has no modes.
_Avoid_: Persona

**Tier**:
The class of a tool in the current code. Tier 1 only reads and runs at once. Tier 2 changes something and needs an approval. Tier 3 is reserved and has no built-in tools.
_Avoid_: Risk level

## How we work

**Work Package**:
One issue that one agent completes on one branch in one pull request, with a fixed list of files it may change.
_Avoid_: Epic, ticket
