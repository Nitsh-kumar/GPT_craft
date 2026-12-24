import type { AgentActionTelemetry, HistoryMessage, Message, SseEventEnvelope } from '../../types/index.ts';
import { joinApprovedResults } from './actionList.ts';

/** What the server knows about an action the user decided about. */
export type ActionOutcome = 'running' | 'completed' | 'failed' | 'rejected' | 'stopped' | 'not_run' | 'unknown';

/** Part of the history answer, on the user message that led to the action. */
export interface StoredAction {
  action_id: string;
  tool_call_id?: string | null;
  tool: string;
  tier: number;
  parameters: Record<string, unknown>;
  status: ActionOutcome;
  output?: string | null;
}

export type HistoryEntry = HistoryMessage & { actions?: StoredAction[] };

/** 'stopped' and 'not_run' say more than the shared status 'aborted' can. */
export type ShownAction = AgentActionTelemetry & { outcome?: ActionOutcome };

const STATUS: Record<ActionOutcome, AgentActionTelemetry['status']> = {
  running: 'running', completed: 'completed', failed: 'failed', rejected: 'rejected',
  stopped: 'aborted', not_run: 'aborted', unknown: 'unknown',
};

const withOutcome = (action: AgentActionTelemetry, outcome: ActionOutcome): ShownAction =>
  ({ ...action, outcome, status: STATUS[outcome] });

function fromStored(stored: StoredAction): ShownAction {
  return withOutcome({
    actionId: stored.tool_call_id || stored.action_id,
    tool: stored.tool,
    args: stored.parameters,
    tier: stored.tier,
    ...(stored.output ? { output: stored.output } : {}),
  }, stored.status);
}

/** Puts what the server recorded in place of what the screen had seen so far. */
export function applyStored(message: Message, stored: StoredAction[]): Message {
  if (!stored.length) return message;
  const actions = [...joinApprovedResults(message.actions ?? [])];
  const used = new Set<number>();
  for (const entry of stored) {
    const at = actions.findIndex((a, i) =>
      !used.has(i) && a.tool === entry.tool && (a.actionId === entry.tool_call_id || a.actionId === entry.action_id));
    const shown = fromStored(entry);
    used.add(at < 0 ? actions.length : at);
    if (at < 0) actions.push(shown);
    else actions[at] = { ...actions[at], ...shown, actionId: actions[at].actionId };
  }
  return { ...message, actions };
}

/** The shared reducer only knows some outcomes, so the others are added here. */
export function keepOutcome(message: Message, event: SseEventEnvelope): Message {
  if (event.type !== 'action_result') return message;
  const outcome = event.status;
  if (outcome !== 'stopped' && outcome !== 'not_run' && outcome !== 'unknown') return message;
  const id = message.actions?.some((a) => a.actionId === event.toolCallId) ? event.toolCallId : event.actionId;
  return { ...message, actions: message.actions?.map((a) => (a.actionId === id ? withOutcome(a, outcome) : a)) };
}

const ONLY_READS = ['read_workspace_file', 'list_workspace_directory', 'search_workspace_symbols'];
const NEEDS_APPROVAL = ['edit_workspace_file', 'run_terminal_command'];

/** After Stop, while no approved action was being carried out. */
export function markStopped(message: Message): Message {
  return {
    ...message,
    status: 'interrupted',
    actions: message.actions?.map((action) => {
      if (action.output !== undefined || action.status !== 'running') return action;
      if (ONLY_READS.includes(action.tool)) return withOutcome(action, 'stopped');
      return withOutcome(action, NEEDS_APPROVAL.includes(action.tool) ? 'not_run' : 'unknown');
    }),
  };
}

/** Saved messages as the screen shows them, with each action in the turn it belongs to. */
export function messagesFromHistory(history: HistoryEntry[]): Message[] {
  const messages: Message[] = [];
  history.forEach((entry, i) => {
    const before = history[i - 1];
    const message: Message = {
      id: entry.id.toString(),
      role: entry.role,
      content: entry.content,
      timestamp: entry.created_at,
      modelUsed: entry.model_used || undefined,
      modeUsed: entry.mode_used || undefined,
      status: 'complete',
    };
    messages.push(entry.role === 'assistant' && before?.actions ? applyStored(message, before.actions) : message);
    if (entry.role === 'user' && entry.actions?.length && history[i + 1]?.role !== 'assistant') {
      // The turn ended without a reply, but what it did must not disappear.
      messages.push(applyStored({
        id: `actions-${entry.id}`, role: 'assistant', content: '', mode: 'agent',
        timestamp: entry.created_at, status: 'interrupted',
      }, entry.actions));
    }
  });
  return messages;
}

/** The decided actions of the newest turn. */
export function newestActions(history: HistoryEntry[]): StoredAction[] {
  return [...history].reverse().find((entry) => entry.role === 'user')?.actions ?? [];
}
