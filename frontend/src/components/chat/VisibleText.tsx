import React from 'react';
import { splitHidden } from './hiddenCharacters';

interface VisibleTextProps {
  text: string;
  /** Leave line breaks, tabs and spaces as they are, for prose and file content. */
  plain?: boolean;
}

/** Shows text as it really is: hidden characters appear as small marks. */
export const VisibleText = ({ text, plain = false }: VisibleTextProps) => (
  <bdi dir="ltr">
    {splitHidden(text, plain).map((part, i) =>
      'mark' in part ? (
        <React.Fragment key={i}>
          <span title={part.name} className="mx-px rounded border border-warn/40 bg-warn/15 px-1 font-mono text-[0.85em] font-medium not-italic text-warn">
            {part.mark}
          </span>
          {part.newline && '\n'}
        </React.Fragment>
      ) : (
        part.text
      )
    )}
  </bdi>
);
