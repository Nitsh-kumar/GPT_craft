export type TextPart = { text: string } | { mark: string; name: string; newline?: boolean };

// Characters that take no space, change the reading direction, or look like a
// normal space but are not one, plus long runs of spaces that push text away.
const HIDDEN =
  /\r\n|[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Zl}\p{Zp}\p{Default_Ignorable_Code_Point}\u2800]|(?! )\p{Zs}| {9,}/gu;

const codePoint = (char: string) => `U+${char.codePointAt(0)!.toString(16).toUpperCase().padStart(4, '0')}`;

/** Splits text so that every hidden character can be drawn as a visible mark. */
export function splitHidden(text: string, layoutIsPlain = false): TextPart[] {
  const parts: TextPart[] = [];
  let from = 0;
  for (const match of text.matchAll(HIDDEN)) {
    const found = match[0];
    if (layoutIsPlain && (found === '\n' || found === '\t' || found.startsWith('  '))) continue;
    if (match.index > from) parts.push({ text: text.slice(from, match.index) });
    from = match.index + found.length;
    if (found === '\n') parts.push({ mark: '↵', name: 'Line break', newline: true });
    else if (found === '\r\n') parts.push({ mark: 'CR ↵', name: 'Windows line break', newline: true });
    else if (found === '\r') parts.push({ mark: 'CR', name: 'Carriage return' });
    else if (found === '\t') parts.push({ mark: '⇥', name: 'Tab' });
    else if (found.startsWith('  ')) parts.push({ mark: `${found.length} spaces`, name: 'Long run of spaces' });
    else parts.push({ mark: codePoint(found), name: 'Hidden character' });
  }
  if (from < text.length) parts.push({ text: text.slice(from) });
  return parts;
}

/** True when a text field could not show the text as it really is. */
export const hasHidden = (text: string) => splitHidden(text, true).some((part) => 'mark' in part);
