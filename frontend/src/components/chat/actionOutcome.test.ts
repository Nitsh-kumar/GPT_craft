import test from 'node:test';
import assert from 'node:assert/strict';
import { applyStored, keepOutcome, markStopped, messagesFromHistory, newestActions, type HistoryEntry, type ShownAction, type StoredAction } from './actionOutcome.ts';
import { markUnfinishedUnknown, openActionState } from './actionList.ts';
import { applyAgentSseEvent } from '../../utils/chatReducers.ts';
import type { Message } from '../../types/index.ts';

const message = (over: Partial<Message> = {}): Message => ({ id: '1', role: 'assistant', content: '', timestamp: '', ...over });
const running = (actionId: string, tool = 'run_terminal_command') =>
  ({ actionId, tool, args: { command: 'x' }, tier: 2, startTime: 1, status: 'running' as const });
const stored = (over: Partial<StoredAction> = {}): StoredAction => ({
  action_id: 'act_1', tool_call_id: 'c1', tool: 'run_terminal_command', tier: 2,
  parameters: { command: 'x' }, status: 'stopped', output: 'Stopped before it finished.', ...over,
});
const outcomes = (m: Message) => (m.actions as ShownAction[]).map((a) => [a.actionId, a.outcome, a.output]);
const entry = (id: number, role: 'user' | 'assistant', actions?: StoredAction[]): HistoryEntry =>
  ({ id, role, content: `${role} ${id}`, created_at: 't', actions });

test('the recorded outcome replaces the waiting call once', () => {
  const shown = applyStored(message({ actions: [running('c1')] }), [stored()]);
  assert.deepEqual(outcomes(shown), [['c1', 'stopped', 'Stopped before it finished.']]);
  assert.deepEqual(outcomes(applyStored(shown, [stored()])), outcomes(shown));
  assert.equal(markUnfinishedUnknown(shown), shown);
});

test('a result that was shown under the approval id is not shown twice', () => {
  const live = message({ actions: [running('c1'), { ...running('act_1'), args: {}, startTime: undefined, output: 'ok', status: 'completed' }] });
  assert.deepEqual(outcomes(applyStored(live, [stored({ status: 'completed', output: 'ok' })])), [['c1', 'completed', 'ok']]);
});

test('calls that share an id keep their own outcome', () => {
  const two = [stored({ status: 'completed', output: 'a' }), stored({ action_id: 'act_2', output: 'b' })];
  assert.deepEqual(outcomes(applyStored(message(), two)), [['c1', 'completed', 'a'], ['c1', 'stopped', 'b']]);
});

test('a streamed outcome that the shared reducer does not know is kept', () => {
  for (const status of ['stopped', 'not_run', 'unknown'] as const) {
    const event = { type: 'action_result', actionId: 'act_1', toolCallId: 'c1', tool: 'run_terminal_command', output: 'text', status } as const;
    const shown = keepOutcome(applyAgentSseEvent(message({ actions: [running('c1')] }), event), event);
    assert.equal(openActionState(shown.actions![0], { live: false, awaitingApproval: false }), status);
  }
});

test('Stop without an approved action says only what is certain', () => {
  const actions = [running('a', 'read_workspace_file'), running('b', 'edit_workspace_file'), running('c', 'external')];
  assert.deepEqual(outcomes(markStopped(message({ actions }))).map((o) => o[1]), ['stopped', 'not_run', 'unknown']);
});

test('saved actions appear in their own turn, also without a reply', () => {
  const history = [entry(1, 'user', [stored()]), entry(2, 'user', [stored({ status: 'completed' })]), entry(3, 'assistant'), entry(4, 'user', [])];
  const shown = messagesFromHistory(history);
  assert.deepEqual(shown.map((m) => [m.id, m.status, m.actions?.length]), [
    ['1', 'complete', undefined], ['actions-1', 'interrupted', 1], ['2', 'complete', undefined], ['3', 'complete', 1], ['4', 'complete', undefined],
  ]);
  assert.deepEqual(newestActions(history), []);
  assert.equal(newestActions(history.slice(0, 3)).length, 1);
});
