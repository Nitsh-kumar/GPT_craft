import test from 'node:test';
import assert from 'node:assert/strict';
import { joinApprovedResults, markUnfinishedUnknown, openActionState } from './actionList.ts';
import type { AgentActionTelemetry, Message } from '../../types/index.ts';

const call = (actionId: string, over: Partial<AgentActionTelemetry> = {}): AgentActionTelemetry =>
  ({ actionId, tool: 'edit', args: { path: actionId }, tier: 2, startTime: 1, status: 'running', ...over });
const result = (actionId: string, over: Partial<AgentActionTelemetry> = {}): AgentActionTelemetry =>
  ({ actionId, tool: 'edit', args: {}, tier: 2, output: `done ${actionId}`, status: 'completed', ...over });

test('a result under the approval id finishes the waiting call and keeps its parameters', () => {
  for (const status of ['completed', 'failed', 'rejected'] as const) {
    assert.deepEqual(joinApprovedResults([call('a'), result('approval', { status, exitCode: 3 })]), [
      { ...call('a'), output: 'done approval', status, exitCode: 3 },
    ]);
  }
});

test('results are joined in call order, one each', () => {
  const joined = joinApprovedResults([call('a'), call('b'), result('x'), result('y')]);
  assert.deepEqual(joined.map((a) => [a.actionId, a.output]), [['a', 'done x'], ['b', 'done y']]);
  assert.equal(joinApprovedResults([call('a'), call('b'), result('x')])[1].status, 'running');
});

test('unrelated entries are left alone', () => {
  const lists = [
    [call('a', { tool: 'read' }), result('x')],
    [call('a', { output: 'ok', status: 'completed' }), result('x')],
    [call('a'), call('b', { output: 'ok', status: 'completed' })],
    [result('x')],
  ];
  for (const list of lists) assert.equal(joinApprovedResults(list), list);
});

const message = (over: Partial<Message>): Message => ({ id: 'm', role: 'assistant', content: '', timestamp: '', ...over });

test('after a lost connection only the call that waits for approval stays open', () => {
  const actions = [call('a'), call('b'), call('c', { output: 'ok', status: 'completed' })];
  const states = (m: Message) => m.actions?.map((a) => a.status);
  assert.deepEqual(states(markUnfinishedUnknown(message({ actions }))), ['unknown', 'unknown', 'completed']);
  const approvalRequired = { actionId: 'x', tool: 'edit', tier: 2, parameters: { path: 'a' }, rationale: '' };
  assert.deepEqual(states(markUnfinishedUnknown(message({ actions, approvalRequired }))), ['running', 'unknown', 'completed']);
  // Two equal calls: the first was approved and lost, the second waits.
  const twice = [call('a'), call('b', { args: { path: 'a' } })];
  assert.deepEqual(states(markUnfinishedUnknown(message({ actions: twice, approvalRequired }))), ['unknown', 'running']);
  const done = message({ actions: [actions[2]] });
  assert.equal(markUnfinishedUnknown(done), done);
});

test('an action without a result is running only while the reply is live', () => {
  const state = (live: boolean, awaitingApproval: boolean, action = call('a')) => openActionState(action, { live, awaitingApproval });
  assert.equal(state(true, false), 'running');
  assert.equal(state(false, false), 'unknown');
  assert.equal(state(true, true), 'waiting');
  assert.equal(state(true, false, call('a', { status: 'unknown' })), 'unknown');
  assert.equal(state(true, false, result('a')), null);
});
