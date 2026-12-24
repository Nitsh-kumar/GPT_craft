import type { ApprovalRequiredEnvelope } from '../../types/index.ts';

// A browser keeps about 17 digits of a number. These helpers find the numbers
// that would be changed by that, and keep their text as the server sent it.
const TOKEN = /"[^"\\]*(?:\\.[^"\\]*)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g;

const isUnsafe = (value: number) => !Number.isFinite(value) || (Number.isInteger(value) && !Number.isSafeInteger(value));

/** One spelling for equal numbers: 1.50 and 15e-1 become the same text. */
function canonical(number: string): string {
  const match = /^(-?)(\d+)(?:\.(\d+))?(?:[eE]([+-]?\d+))?$/.exec(number);
  if (!match) return number;
  const [, sign, whole, fraction = '', exponent = '0'] = match;
  const digits = (whole + fraction).replace(/^0+/, '');
  const short = digits.replace(/0+$/, '');
  return short ? `${sign}${short}e${Number(exponent) - fraction.length + digits.length - short.length}` : '0';
}

const isInexact = (token: string) =>
  token[0] !== '"' && (isUnsafe(Number(token)) || canonical(token) !== canonical(String(Number(token))));

/** True when reading this JSON text would change one of its numbers. */
export const hasInexactNumber = (json: string) => (json.match(TOKEN) ?? []).some(isInexact);

/** True when a value that was already read may hold a changed number. */
export function mayBeRounded(value: unknown): boolean {
  if (typeof value === 'number') return isUnsafe(value);
  return typeof value === 'object' && value !== null && Object.values(value).some(mayBeRounded);
}

function newMark(json: string): string {
  let mark: string;
  do mark = `#${crypto.randomUUID()}#`;
  while (json.includes(mark));
  return mark;
}

const unquote = (json: string, mark: string, sign = '') => json.replace(new RegExp(`"${mark}([^"]*)"`, 'g'), `${sign}$1`);

/** JSON text for reading, with ≈ before every number that may have been rounded. */
export function readableJson(value: unknown): string {
  if (!mayBeRounded(value)) return JSON.stringify(value, null, 2) ?? '';
  const mark = newMark(JSON.stringify(value));
  return unquote(JSON.stringify(value, (_, v: unknown) => (typeof v === 'number' && isUnsafe(v) ? mark + v : v), 2), mark, '≈');
}

/** Reads an approval request and keeps the exact text of values the browser would round. */
export function parseApproval(json: string): ApprovalRequiredEnvelope | null {
  const approval = JSON.parse(json) as ApprovalRequiredEnvelope | null;
  if (approval === null) return null;
  if (typeof approval !== 'object' || typeof approval.actionId !== 'string' || typeof approval.parameters !== 'object') {
    throw new Error('The answer about open approvals could not be read.');
  }
  const mark = newMark(json);
  const marked = JSON.parse(json.replace(TOKEN, (token) => (isInexact(token) ? `"${mark}${token}"` : token))) as ApprovalRequiredEnvelope;
  const exact = Object.entries(marked.parameters ?? {})
    .map(([name, value]) => [name, JSON.stringify(value, null, 2)] as const)
    .filter(([, text]) => text.includes(mark))
    .map(([name, text]) => [name, unquote(text, mark)] as const);
  return exact.length ? { ...approval, exactText: Object.fromEntries(exact) } : approval;
}
