// A text field turns every line ending into \n. These helpers put the original ones back.
const LINE = /([^\r\n]*)(\r\n|\r|\n|$)/g;

const split = (text: string) => {
  const lines = [...text.matchAll(LINE)].map(([, line, ending]) => ({ line, ending }));
  // The pattern also matches the empty rest after a last line without an ending.
  const last = lines.findIndex((l) => l.ending === '');
  return last < 0 ? lines : lines.slice(0, last + 1);
};

/** The text as a text field shows and returns it. */
export const forTextField = (text: string) => text.replace(/\r\n?/g, '\n');

export function describeLineEndings(text: string): string | null {
  if (!text.includes('\r')) return null;
  return new Set(split(text).map((l) => l.ending).filter(Boolean)).size > 1
    ? 'Mixed line endings (some lines end with CR)'
    : text.includes('\r\n') ? 'Windows line endings (CRLF)' : 'Old Mac line endings (CR)';
}

/** Gives edited text the endings of the original: unchanged lines keep their own, new ones get the usual one. */
export function restoreLineEndings(original: string, edited: string): string {
  if (!original.includes('\r')) return edited;
  const before = split(original);
  const after = split(edited);
  const count = new Map<string, number>();
  for (const { ending } of before) if (ending) count.set(ending, (count.get(ending) ?? 0) + 1);
  const usual = [...count].sort((a, b) => b[1] - a[1])[0][0];

  const shorter = Math.min(before.length, after.length);
  let start = 0;
  while (start < shorter && before[start].line === after[start].line) start += 1;
  let end = 0;
  while (end < shorter - start && before[before.length - 1 - end].line === after[after.length - 1 - end].line) end += 1;

  return after.map(({ line, ending }, i) => {
    if (!ending) return line;
    const fromEnd = after.length - i;
    const same = i < start || before.length === after.length ? before[i] : fromEnd <= end ? before[before.length - fromEnd] : undefined;
    return line + (same?.ending || usual);
  }).join('');
}
