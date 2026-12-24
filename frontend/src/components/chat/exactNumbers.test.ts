import test from 'node:test';
import assert from 'node:assert/strict';
import { hasInexactNumber, mayBeRounded, parseApproval, readableJson } from './exactNumbers.ts';

test('finds numbers that reading would change, but not digits inside text', () => {
  for (const json of ['9007199254740993', '-12345678901234567890', '[1,{"a":9007199254740993}]', '0.1000000000000000055', '1e400', '1e-400']) {
    assert.equal(hasInexactNumber(json), true, json);
  }
  for (const json of ['0', '-1', '9007199254740991', '0.1', '1.50', '15e-1', '0.30000000000000004', '5e-324', '"9007199254740993"', '"\\"9007199254740993"', 'true']) {
    assert.equal(hasInexactNumber(json), false, json);
  }
});

test('an approval keeps the exact text of each rounded value', () => {
  const json = '{"actionId":"a","parameters":{"id":9007199254740993,"deep":[{"n":-9007199254740995,"t":"9007199254740993"}],"n":3,"__proto__":9007199254740993}}';
  const approval = parseApproval(json)!;
  assert.deepEqual(Object.entries(approval.exactText!), [
    ['id', '9007199254740993'],
    ['deep', '[\n  {\n    "n": -9007199254740995,\n    "t": "9007199254740993"\n  }\n]'],
    ['__proto__', '9007199254740993'],
  ]);
  assert.equal(approval.parameters.n, 3);
  assert.equal(parseApproval('{"actionId":"a","parameters":{"n":3}}')!.exactText, undefined);
  assert.equal(parseApproval('null'), null);
  assert.throws(() => parseApproval('<html>'));
  assert.throws(() => parseApproval('{}'));
});

test('a number that may have been rounded is not given as exact', () => {
  const value = JSON.parse('{"id":9007199254740993,"n":3,"t":"x"}') as unknown;
  assert.equal(mayBeRounded(value), true);
  assert.equal(readableJson(value), '{\n  "id": ≈9007199254740992,\n  "n": 3,\n  "t": "x"\n}');
  assert.equal(readableJson({ n: 3 }), '{\n  "n": 3\n}');
});
