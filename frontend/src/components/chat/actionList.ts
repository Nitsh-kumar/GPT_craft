import type { AgentActionTelemetry, ApprovalRequiredEnvelope, Message } from '../../types/index.ts';

/**
 * After an approval, a server may report the result under the approval's own id
 * instead of the id of the call that was waiting. The result then has no start
 * time or parameters. Show it on the waiting call, so each call appears once.
 */
export function joinApprovedResults(actions: AgentActionTelemetry[]): AgentActionTelemetry[] {
  const joined: AgentActionTelemetry[] = [];
  let changed = false;
  for (const action of actions) {
    const isLoneResult =
      action.output !== undefined && action.startTime === undefined && Object.keys(action.args).length === 0;
    const waiting = isLoneResult
      ? joined.findIndex((a) => a.output === undefined && a.status === 'running' && a.tool === action.tool)
      : -1;
    if (waiting < 0) {
      joined.push(action);
      continue;
    }
    const call = joined[waiting];
    joined[waiting] = { ...action, actionId: call.actionId, args: call.args, tier: call.tier, startTime: call.startTime };
    changed = true;
  }
  return changed ? joined : actions;
}

const isUnfinished = (action: AgentActionTelemetry) => action.output === undefined && action.status === 'running';

/** The unfinished call that an approval request is about. The two have different ids. */
function awaitedCall(actions: AgentActionTelemetry[], approval?: ApprovalRequiredEnvelope): number {
  let best = -1;
  let bestScore = -1;
  actions.forEach((action, i) => {
    if (!approval || !isUnfinished(action) || action.tool !== approval.tool) return;
    const score = Object.keys(action.args).filter(
      (key) => key in approval.parameters && JSON.stringify(action.args[key]) === JSON.stringify(approval.parameters[key])
    ).length;
    // On a tie, the later call: an earlier one may have been approved already.
    if (score >= bestScore) [best, bestScore] = [i, score];
  });
  return best;
}

/** After a lost connection nobody knows how a started action ended, so say that. */
export function markUnfinishedUnknown(message: Message): Message {
  if (!message.actions?.some(isUnfinished)) return message;
  const waiting = awaitedCall(message.actions, message.approvalRequired);
  return {
    ...message,
    actions: message.actions.map((action, i) =>
      isUnfinished(action) && i !== waiting ? { ...action, status: 'unknown' as const } : action
    ),
  };
}

export type OpenActionState = 'running' | 'waiting' | 'unknown' | 'stopped' | 'not_run';

/** State of an action that did not simply finish, or null when it did. */
export function openActionState(
  action: AgentActionTelemetry & { outcome?: string },
  { live, awaitingApproval }: { live: boolean; awaitingApproval: boolean }
): OpenActionState | null {
  if (action.status === 'unknown') return 'unknown';
  if (action.outcome === 'stopped' || action.outcome === 'not_run') return action.outcome;
  if (action.outcome === 'running') return 'running';
  if (!isUnfinished(action)) return null;
  if (awaitingApproval) return 'waiting';
  return live ? 'running' : 'unknown';
}
