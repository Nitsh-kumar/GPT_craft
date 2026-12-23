import React, { createContext, memo, useContext } from 'react';
import Markdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Image as ImageIcon, Terminal } from 'lucide-react';
import { cn } from '../../utils/cn';

const plugins = [remarkGfm];
const InsideLink = createContext(false);

const Link: Components['a'] = ({ node: _node, href, children, ...props }) => {
  const samePage = href?.startsWith('#');
  return (
    <InsideLink.Provider value>
      <a title={href} {...props} href={href} {...(samePage ? {} : { target: '_blank', rel: 'noopener noreferrer' })}>
        {children}
      </a>
    </InsideLink.Provider>
  );
};

/**
 * Loading an image tells its server that the message was read, and the address
 * can carry text from the chat. So an image is only ever described, never loaded.
 */
const ImageDescription: Components['img'] = ({ src, alt }) => {
  const insideLink = useContext(InsideLink);
  const address = typeof src === 'string' ? src : '';
  const canOpen = !insideLink && /^(https?:)?\/\//i.test(address);
  return (
    <span className="inline-flex max-w-full items-start gap-1.5 rounded-md border border-line bg-sunken px-2 py-1 align-middle text-[0.85rem] text-ink-2">
      <ImageIcon size={14} className="mt-1 shrink-0 text-ink-3" aria-label="Image, not loaded" role="img" />
      <span className="min-w-0">
        {alt && <span className={cn('mr-1.5 font-medium', insideLink && 'text-accent underline')}>{alt}</span>}
        {canOpen ? (
          <a href={address} target="_blank" rel="noopener noreferrer" className="break-all">{address}</a>
        ) : (
          address && <span className={cn('break-all', insideLink && !alt && 'text-accent underline')}>{address}</span>
        )}
      </span>
    </span>
  );
};

const CodeBlock: Components['pre'] = ({ node: _node, children, ...props }) => (
  <div className="relative group/code my-3 overflow-hidden rounded-xl border border-line bg-sunken">
    <div className="flex items-center justify-between border-b border-line bg-raised/50 px-3 py-1.5 text-[11px] font-mono text-ink-3">
      <span className="flex items-center gap-1.5">
        <Terminal size={12} className="text-accent" />
        Code Snippet
      </span>
    </div>
    <pre {...props} className="p-3.5 overflow-x-auto text-[0.84rem] font-mono">
      {children}
    </pre>
  </div>
);

// Fixed objects: a new one per render would rebuild every link and code block.
const promptComponents: Components = { a: Link, img: ImageDescription };
const replyComponents: Components = { ...promptComponents, pre: CodeBlock };

export const SafeMarkdown = memo(function SafeMarkdown({ text, reply = false }: { text: string; reply?: boolean }) {
  return (
    <div className="prose-craft">
      <Markdown remarkPlugins={plugins} components={reply ? replyComponents : promptComponents}>
        {text}
      </Markdown>
    </div>
  );
});
