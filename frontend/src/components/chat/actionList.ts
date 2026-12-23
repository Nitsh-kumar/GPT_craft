import type { AgentActionTelemetry } from '../../types/index.ts';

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
