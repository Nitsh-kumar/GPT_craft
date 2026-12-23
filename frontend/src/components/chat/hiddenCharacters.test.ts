import test from 'node:test';
import assert from 'node:assert/strict';
import { hasHidden, splitHidden } from './hiddenCharacters.ts';

const marks = (text: string, plain = false) =>
  splitHidden(text, plain).map((part) => ('mark' in part ? `[${part.mark}]` : part.text)).join('');

test('hidden, direction-changing and look-alike characters become marks', () => {
  assert.equal(marks('a\u202eb\u2066c\u200d\ufeff\u00ad'), 'a[U+202E]b[U+2066]c[U+200D][U+FEFF][U+00AD]');
  assert.equal(marks('a\u00a0b\u3000\u2028\u3164\u2800'), 'a[U+00A0]b[U+3000][U+2028][U+3164][U+2800]');
  assert.equal(marks('\0\x1b[0m\x7f\u{e0041}\ud800'), '[U+0000][U+001B][0m[U+007F][U+E0041][U+D800]');
});

test('line breaks, tabs and long gaps are shown, or left alone in ordinary text', () => {
  const text = `a\nb\r\nc\rd\te${' '.repeat(9)}f  g`;
  assert.equal(marks(text), 'a[↵]b[CR ↵]c[U+000D]d[⇥]e[9 spaces]f  g');
  assert.equal(marks(text, true), `a\nb[CR ↵]c[U+000D]d\te${' '.repeat(9)}f  g`);
});

test('ordinary text in any language is unchanged', () => {
  for (const text of ['', 'src/a b.ts', 'नमस्ते', '日本語', 'café', '🙂', 'שלום']) {
    assert.equal(marks(text), text);
    assert.equal(hasHidden(text), false);
  }
  assert.equal(hasHidden('a\n\tb'), false);
  assert.equal(hasHidden('a\u202eb'), true);
});
