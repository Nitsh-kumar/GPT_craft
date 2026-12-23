import test from 'node:test';
import assert from 'node:assert/strict';
import { describeLineEndings, forTextField, restoreLineEndings } from './lineEndings.ts';

test('text that was not changed comes back exactly', () => {
  for (const text of ['', 'a', 'a\n', 'a\r\n', 'a\r\nb\nc\rd', '\r\n\r\n', 'a\n\r\nb', '\ra']) {
    assert.equal(restoreLineEndings(text, forTextField(text)), text, JSON.stringify(text));
  }
});

test('only changed lines get the usual ending', () => {
  assert.equal(restoreLineEndings('a\r\nb\r\n', 'a\nx\nb\n'), 'a\r\nx\r\nb\r\n');
  assert.equal(restoreLineEndings('a\r\nb\nc\r\n', 'a\nB\nc\n'), 'a\r\nB\nc\r\n');
  assert.equal(restoreLineEndings('a\nb\r\nc\r\n', 'a\nc\n'), 'a\nc\r\n');
  assert.equal(restoreLineEndings('a\r\nb', 'a\nb\nc'), 'a\r\nb\r\nc');
  assert.equal(restoreLineEndings('a\nb', 'a\nc\n'), 'a\nc\n');
  assert.equal(restoreLineEndings('a\r\n', ''), '');
});

test('line endings other than \\n are named', () => {
  assert.equal(describeLineEndings('a\nb'), null);
  assert.match(describeLineEndings('a\r\nb')!, /Windows/);
  assert.match(describeLineEndings('a\r\nb\n')!, /Mixed/);
});
