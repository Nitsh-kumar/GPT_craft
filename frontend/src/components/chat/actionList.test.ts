import test from 'node:test';
import assert from 'node:assert/strict';
import { joinApprovedResults } from './actionList.ts';
import type { AgentActionTelemetry } from '../../types/index.ts';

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
