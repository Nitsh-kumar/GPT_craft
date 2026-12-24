import test from 'node:test';
import assert from 'node:assert/strict';
import { readAgentStream, type StreamStart } from './stream.ts';

const START = 'event: start\ndata: {"conversationId":7,"requestId":"r","modelUsed":"test/model","modeUsed":"agent"}\n\n';
const body = (text: string) => new Response(text).body!;

test('an agent reply names its chat before anything else, also when it fails', async () => {
  const starts: StreamStart[] = [];
  const seen: string[] = [];
  await assert.rejects(
    readAgentStream(body(START + 'event: thought\ndata: {"thought":"Hm"}\n\nevent: error\ndata: {"error":"Failed"}\n\n'), {
      onStart: (event) => { starts.push(event); seen.push('start'); },
      onEvent: (event) => seen.push(event.type),
    }),
    /Failed/
  );
  assert.deepEqual(starts, [{ type: 'start', conversation_id: 7, model_used: 'test/model', mode_used: 'agent' }]);
  assert.deepEqual(seen, ['start', 'thought', 'error']);
});

test('a reply without a start event, as after an approval, still completes', async () => {
  const result = await readAgentStream(body('event: done\ndata: {"status":"completed","conversationId":7}\n\n'), {
    onStart: () => assert.fail('there was no start event'),
  });
  assert.equal(result.conversationId, '7');
});
