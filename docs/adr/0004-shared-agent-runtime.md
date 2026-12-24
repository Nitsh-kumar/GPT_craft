# Shared Agent Studio execution

**Status:** Superseded on 24 December 2026 by [ADR 0005](0005-installed-app-instead-of-hosted-service.md) and [ADR 0009](0009-one-permission-broker.md). It was a proposal and was never accepted or built. Only its default-off setting exists: shared installations must still leave `GPTCRAFT_SINGLE_OPERATOR` unset or false.

**Status — Proposed for [#38](https://github.com/Nitsh-kumar/GPT_craft/issues/38).** The local branch implements the default-off host gate only. This proposal requires operator review before selecting a runtime for shared hosting.

## Current boundary

The application identity, quota ledger and LangGraph checkpoint live in the backend. Approval records a user's decision about an action. It cannot isolate a process from other tenants. A shared installation must leave `GPTCRAFT_SINGLE_OPERATOR` unset or false. Existing deployments must restart all workers after changing the setting. Review remote connector permissions separately.

## Proposed runtime

Run a separate execution service with one short-lived microVM for each active user and conversation session. A VM boundary costs more than in-process tools and requires a virtualization-capable worker pool. It lets the operator keep arbitrary workspace processes away from API credentials, the database and other users' files. Local development may use the same service. A serverless API adapter must call the service remotely or leave the tools unavailable.

The API authenticates the user, checks conversation ownership and authorizes each operation. The execution service accepts a short-lived grant scoped to the user, conversation, workspace revision, approved action and deadline. The model never chooses the tenant, grant or host path. An unavailable worker must leave the action unavailable. There is no automatic fallback to host execution.

## Workspace lifecycle

1. Import a versioned snapshot of user-selected files into a private session volume. Exclude credentials, host mounts and external links. Default network access to off.
2. Run read tools within that volume. A mutation requires a matching approval and unchanged base revision. Recheck ownership and the revision on resume. Request a fresh decision if the diff changed.
3. Store the result against the action ID for idempotent retries. Export only approved changes to a new workspace revision. Bound output to 4,000 characters, execution to 30 seconds and CPU, memory, disk and process counts to operator quotas.
4. On cancellation, lease expiry or logout, revoke outstanding grants and stop the worker. Delete the volume and record cleanup. A checkpoint may restore the approved workspace revision in a fresh worker.

## Release evidence

Exercise two accounts using identical file names, concurrent sessions for one user, a stale approval, a replayed decision, worker loss, cancellation and lease expiry. Verify distinct workspaces, exactly-once visible changes, cleanup and correct accounting through HTTP, SSE and browser contracts. Run on the target worker pool before enabling shared execution. Keep the host gate closed throughout validation.
