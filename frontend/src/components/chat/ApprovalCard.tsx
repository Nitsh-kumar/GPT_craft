import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  ArrowDown,
  Check,
  ChevronDown,
  ChevronUp,
  Clock,
  Copy,
  Edit3,
  FileCode,
  Loader2,
  RotateCw,
  ShieldAlert,
  Terminal,
  X,
} from 'lucide-react';
import { ApprovalAnswer, ApprovalRequiredEnvelope } from '../../types';
import { cn } from '../../utils/cn';
import { parseUnifiedDiff } from '../../utils/telemetry';
import { approvalKind, shortTarget } from './approvalTarget';
import { hasInexactNumber, mayBeRounded, readableJson } from './exactNumbers';
import { hasHidden } from './hiddenCharacters';
import { describeLineEndings, forTextField, restoreLineEndings } from './lineEndings';
import { useAnswerGuard } from './useAnswerGuard';
import { VisibleText } from './VisibleText';

interface ApprovalCardProps {
  approval: ApprovalRequiredEnvelope;
  onDecision: (
    actionId: string,
    decision: ApprovalAnswer,
    modifiedParams?: Record<string, unknown>,
    feedback?: string
  ) => void;
  disabled?: boolean;
  /** Another request of the same turn came before this one. */
  isNext?: boolean;
}

const asText = (value: unknown) => (typeof value === 'string' ? value : readableJson(value));

/** Reads an edited value back in its original type. */
const fromText = (text: string, original: unknown): { value: unknown } | { problem: string } => {
  if (typeof original === 'string') return { value: text };
  if (hasInexactNumber(text)) return { problem: 'This number has more digits than can be sent exactly' };
  try {
    return { value: JSON.parse(text) as unknown };
  } catch {
    return { problem: `Use the same form as before, for example ${asText(original).slice(0, 40)}` };
  }
};

const label = 'mb-1 block text-[10px] font-semibold uppercase tracking-wider text-ink-3';
const field = 'block field-sizing-content w-full resize-none rounded border border-line bg-sunken px-2.5 py-1.5 font-mono text-xs text-ink [overflow-wrap:anywhere] focus:border-accent';
const wrapped = 'whitespace-pre-wrap [overflow-wrap:anywhere]';

const EditField = ({ name, value, onChange, rows = 1, problem }: {
  name: string;
  value: string;
  onChange: (value: string) => void;
  rows?: number;
  problem?: string;
}) => (
  <div>
    <label className="block">
      <span className="mb-1 block font-mono text-[11px] text-ink-3"><VisibleText text={name} /></span>
      <textarea
        rows={rows}
        value={forTextField(value)}
        onChange={(e) => onChange(e.target.value)}
        spellCheck={false}
        aria-invalid={Boolean(problem)}
        className={field}
      />
    </label>
    {problem && <p role="alert" className="mt-1 text-xs text-danger">{problem}</p>}
    {hasHidden(value) && (
      <p data-testid="hidden-characters" className={cn('mt-1 font-mono text-xs text-ink-2', wrapped)}>
        <span className="font-sans text-warn">Contains hidden characters: </span>
        <VisibleText text={value} />
      </p>
    )}
  </div>
);

let answeredByKey = false;

/**
 * Asks for one decision about one action. What is typed here belongs to that
 * action, so render it with the action id as its key.
 */
export const ApprovalCard: React.FC<ApprovalCardProps> = ({ approval, onDecision, disabled = false, isNext = false }) => {
  const values = approval.parameters ?? {};
  const kind = approvalKind(approval);
  const isCommand = kind === 'command';
  const command = asText(values.command ?? '');
  const targetPath = asText(values.path ?? '');
  const nameStart = Math.max(targetPath.lastIndexOf('/'), targetPath.lastIndexOf('\\')) + 1;
  const hasDiff = Boolean(approval.diff?.trim());

  // The server sends the limit only when it is not the normal one. Changing the command keeps it.
  const secondsLimit = isCommand && typeof values.timeout === 'number' ? values.timeout : null;

  // Values that the special view does not already show in full.
  const listed = Object.entries(values).filter(([name]) => {
    if (isCommand) return name !== 'command' && !(name === 'timeout' && secondsLimit !== null);
    if (kind === 'edit') return name !== 'path' && !(name === 'content' && hasDiff);
    return true;
  });

  // Long numbers are shown as the server sent them. They cannot be edited here, and are
  // left out of a changed request, so that the server keeps its own exact values.
  const exactText = (name: string) =>
    approval.exactText && Object.hasOwn(approval.exactText, name) ? approval.exactText[name] : undefined;
  const isLocked = (name: string) => exactText(name) !== undefined || mayBeRounded(values[name]);
  const isExact = Object.keys(values).every((name) => exactText(name) !== undefined || !mayBeRounded(values[name]));
  const locked = kind === 'other' ? Object.keys(values).filter(isLocked) : [];
  const lineEndings = kind === 'edit' ? describeLineEndings(asText(values.content ?? '')) : null;
  const mustCheck = Boolean(approval.answerUnknown) || !isExact;

  const editable: string[] = isCommand ? ['command'] : kind === 'edit' ? ['path', 'content'] : Object.keys(values).filter((name) => !isLocked(name));
  const [mode, setMode] = useState<'view' | 'modify' | 'reject'>('view');
  const [edited, setEdited] = useState<Record<string, string>>(() =>
    Object.fromEntries(editable.map((name) => [name, asText(values[name] ?? (kind === 'edit' ? '' : values[name]))]))
  );
  const [feedback, setFeedback] = useState('');
  const [showFullDiff, setShowFullDiff] = useState(true);
  const [commandCopied, setCommandCopied] = useState(false);
  const [hasMore, setHasMore] = useState(false);

  const read = editable.map((name) => [name, fromText(edited[name], kind === 'other' ? values[name] : '')] as const);
  const isValid = read.every(([, result]) => 'value' in result);

  const cardRef = useRef<HTMLDivElement>(null);
  const detailsRef = useRef<HTMLDivElement>(null);
  const formRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLParagraphElement>(null);
  const actionsRef = useRef<HTMLDivElement>(null);
  const { isReady, wasRefused, mayAnswer } = useAnswerGuard(actionsRef);
  const isInactive = disabled || !isReady;

  // Someone who answered the last request with a key would lose their place with it.
  // They go to the new card, never to one of its buttons.
  useEffect(() => {
    if (answeredByKey && (!document.activeElement || document.activeElement === document.body)) {
      cardRef.current?.focus({ preventScroll: true });
    }
    answeredByKey = false;
  }, []);

  // Nothing may be cut off without a sign, whichever part scrolls.
  const checkMore = useCallback(() => {
    if (!endRef.current || !actionsRef.current) return;
    setHasMore(endRef.current.getBoundingClientRect().bottom > actionsRef.current.getBoundingClientRect().top + 2);
  }, []);

  useEffect(() => {
    const observer = new ResizeObserver(checkMore);
    for (const el of [cardRef.current, detailsRef.current]) if (el) observer.observe(el);
    // Scroll events do not bubble, but they can be captured from any scrolling part.
    window.addEventListener('scroll', checkMore, true);
    return () => {
      observer.disconnect();
      window.removeEventListener('scroll', checkMore, true);
    };
  }, [checkMore]);
  useLayoutEffect(checkMore);

  const showMore = () => {
    const details = detailsRef.current;
    if (!details) return;
    const ownScroll = details.scrollHeight > details.clientHeight + 1 && getComputedStyle(details).overflowY !== 'visible';
    const scroller = ownScroll ? details : cardRef.current?.closest('[data-testid="message-scroller"]');
    const hidden = actionsRef.current?.offsetHeight ?? 0;
    scroller?.scrollBy({ top: Math.max(40, scroller.clientHeight - (ownScroll ? 0 : hidden) - 40) });
    details.focus({ preventScroll: true });
  };

  // Start at the form for changes or feedback.
  useLayoutEffect(() => {
    if (mode === 'view') return;
    const details = detailsRef.current;
    const form = formRef.current;
    if (!details || !form) return;
    if (getComputedStyle(details).overflowY === 'visible') {
      form.scrollIntoView({ block: 'start' });
    } else {
      details.scrollTop += form.getBoundingClientRect().top - details.getBoundingClientRect().top - 12;
      cardRef.current?.scrollIntoView({ block: 'nearest' });
    }
  }, [mode]);

  const handleCopyCommand = () => {
    navigator.clipboard.writeText(command);
    setCommandCopied(true);
    setTimeout(() => setCommandCopied(false), 2000);
  };

  const answer = (click: React.MouseEvent, ...decision: Parameters<ApprovalCardProps['onDecision']>) => {
    if (!mayAnswer(click)) return;
    answeredByKey = click.detail === 0;
    onDecision(...decision);
    setMode('view');
  };

  const openForm = (click: React.MouseEvent, form: 'modify' | 'reject') => {
    if (mayAnswer(click)) setMode(form);
  };

  const handleConfirmModify = (click: React.MouseEvent) => {
    const changed = Object.fromEntries(read.flatMap(([name, result]) => ('value' in result ? [[name, result.value]] : [])));
    answer(click, approval.actionId, 'modify', kind === 'edit' ? { ...changed, mode: values.mode || 'write' } : changed);
  };

  const handleConfirmReject = (click: React.MouseEvent) => {
    answer(click, approval.actionId, 'reject', undefined, feedback.trim() || 'Action rejected by user');
  };

  return (
    <div
      ref={cardRef}
      data-approval-card
      data-testid="approval-card"
      role="group"
      aria-label="Approval needed"
      tabIndex={-1}
      className="approval-card my-3 flex scroll-my-3 flex-col overflow-clip rounded-xl border border-warn/40 bg-surface shadow-lift"
    >
      {isNext && (
        <p data-testid="approval-next" className="shrink-0 truncate bg-accent px-4 py-0.5 text-[11px] font-semibold text-on-accent">
          Next request: <VisibleText plain text={shortTarget(approval)} />
        </p>
      )}
      {/* Header */}
      <div className="approval-header flex shrink-0 flex-wrap items-center justify-between gap-x-2 gap-y-1 border-b border-line bg-warn/10 px-4 py-2.5">
        <div className="flex min-w-0 items-center gap-2">
          <div className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-warn/20 text-warn">
            <ShieldAlert size={14} />
          </div>
          <span className="min-w-0 font-mono text-xs font-semibold text-ink [overflow-wrap:anywhere]">
            <VisibleText text={approval.tool} />
          </span>
          <span className="shrink-0 rounded border border-warn/30 bg-warn/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-warn">
            Tier {approval.tier} HITL
          </span>
        </div>
        <span className="font-mono text-[11px] font-medium text-warn @max-lg:hidden">Approval Required</span>
      </div>

      {mustCheck && (
        <p role="status" className="shrink-0 border-b border-line bg-warn/10 px-4 py-1.5 text-xs text-ink">
          {approval.answerUnknown ? (
            <><strong className="font-semibold">Result unknown.</strong> Your answer may or may not have arrived.</>
          ) : (
            <><strong className="font-semibold">Not complete.</strong> A long number (≈) could not be loaded exactly.</>
          )}
        </p>
      )}

      {/* Details: everything that will run, in full */}
      <div
        ref={detailsRef}
        role="region"
        aria-label="Details of this request"
        tabIndex={0}
        className="approval-details flex-1 space-y-3 px-4 py-3 text-xs -outline-offset-2"
      >
        {isCommand && (
          <div data-testid="command-viewer" className="overflow-clip rounded-lg border border-line bg-sunken font-mono text-xs shadow-sm">
            <div className="flex items-center justify-between border-b border-line/60 bg-raised/70 px-3 py-1.5 text-[11px] text-ink-3">
              <span className="flex items-center gap-2 font-semibold text-ink-2">
                <Terminal size={12} className="shrink-0 text-accent" />
                Command to run
              </span>
              <button
                type="button"
                onClick={handleCopyCommand}
                data-testid="copy-command-btn"
                className="flex items-center gap-1 rounded border border-transparent px-2 py-0.5 font-mono text-[10px] text-ink-3 -outline-offset-1 transition-colors hover:border-line hover:bg-raised hover:text-ink"
              >
                {commandCopied ? <Check size={11} className="text-ok" /> : <Copy size={11} />}
                <span className={cn(commandCopied && 'font-semibold text-ok')}>{commandCopied ? 'Copied' : 'Copy'}</span>
              </button>
            </div>
            <div className="flex items-start gap-2 p-3">
              <span className="select-none font-bold text-accent">$</span>
              <pre className={cn('min-w-0 flex-1 font-medium text-ink', wrapped)}><VisibleText text={command} /></pre>
            </div>
          </div>
        )}

        {secondsLimit !== null && (
          <p data-testid="command-limit" className="text-ink-2">
            This command is stopped after{' '}
            <strong className="font-semibold text-ink">{secondsLimit} {secondsLimit === 1 ? 'second' : 'seconds'}</strong>.
          </p>
        )}

        {kind === 'edit' && (
          <div className="flex items-start gap-2 rounded-lg border border-line bg-sunken/60 px-3 py-1.5 font-mono text-xs">
            <FileCode size={13} className="mt-0.5 shrink-0 text-accent" />
            <span className="shrink-0 text-ink-3">Target:</span>
            <div data-testid="approval-target" className={cn('min-w-0 flex-1 text-ink-2', wrapped)}>
              <VisibleText text={targetPath.slice(0, nameStart)} />
              <strong className="font-semibold text-ink"><VisibleText text={targetPath.slice(nameStart)} /></strong>
            </div>
          </div>
        )}

        {lineEndings && (
          <p className="text-ink-2">The new content has <strong className="font-semibold text-ink">{lineEndings}</strong>.</p>
        )}

        {listed.length > 0 && (
          <div>
            <span className={label}>{kind === 'other' ? 'Values that will be sent' : 'Other values'}</span>
            <dl data-testid="approval-values" className="divide-y divide-line rounded-lg border border-line bg-sunken/60">
              {listed.map(([name, value]) => (
                <div key={name} className="grid gap-x-3 gap-y-0.5 px-3 py-1.5 font-mono text-xs @lg:grid-cols-[minmax(5rem,10rem)_1fr]">
                  <dt className={cn('text-ink-3', wrapped)}><VisibleText text={name} /></dt>
                  <dd className={cn('min-w-0 text-ink', wrapped)}>
                    {value === '' ? <span className="text-ink-3">(empty)</span> : <VisibleText plain={typeof value !== 'string'} text={exactText(name) ?? asText(value)} />}
                  </dd>
                </div>
              ))}
            </dl>
          </div>
        )}
        {kind === 'other' && listed.length === 0 && (
          <p className="text-sm text-ink-2">This action will run without any values.</p>
        )}

        <div>
          <span className={label}>Rationale</span>
          <p className={cn('rounded-lg border border-line bg-raised/50 p-2.5 text-sm leading-relaxed text-ink', wrapped)}>
            <VisibleText plain text={approval.rationale || (isCommand ? 'Running terminal command' : 'No reason was given')} />
          </p>
        </div>

        {mode === 'modify' && (
          <div ref={formRef} className="scroll-mt-2 space-y-2 rounded-lg border border-line bg-raised p-3">
            <span className="block font-mono text-xs font-semibold text-accent">
              {isCommand ? 'Modify Shell Command' : kind === 'edit' ? 'Modify Target Content' : 'Modify Values'}
            </span>
            {read.map(([name, result]) => (
              <EditField
                key={name}
                name={kind === 'other' ? name : { command: 'Shell Command', path: 'File Path', content: 'New Content' }[name]!}
                rows={name === 'content' && kind === 'edit' ? 8 : 2}
                value={edited[name]}
                onChange={(text) => setEdited((all) => ({
                  ...all,
                  [name]: typeof values[name] === 'string' ? restoreLineEndings(values[name], text) : text,
                }))}
                problem={'problem' in result ? result.problem : undefined}
              />
            ))}
            {locked.length > 0 && (
              <p className="text-xs text-ink-2">
                Stays as it is, because its number is too long to edit here:{' '}
                <span className="font-mono"><VisibleText text={locked.join(', ')} /></span>
              </p>
            )}
          </div>
        )}

        {mode === 'reject' && (
          <div ref={formRef} className="scroll-mt-2 space-y-2 rounded-lg border border-danger/30 bg-danger-soft/20 p-3">
            <label className="block">
              <span className="mb-2 block font-mono text-xs font-semibold text-danger">Rejection Feedback</span>
              <textarea
                value={feedback}
                onChange={(e) => setFeedback(e.target.value)}
                placeholder="Explain why, or say what to do instead…"
                rows={3}
                className="block w-full rounded border border-line bg-sunken p-2.5 text-xs text-ink focus:border-danger"
              />
            </label>
          </div>
        )}

        {mode === 'view' && hasDiff && (
          <div>
            <div className="mb-1 flex items-center justify-between">
              <span className={cn(label, 'mb-0')}>Proposed Diff</span>
              <button
                type="button"
                onClick={() => setShowFullDiff(!showFullDiff)}
                className="flex items-center gap-1 font-mono text-[11px] text-ink-3 hover:text-ink"
              >
                {showFullDiff ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                <span>{showFullDiff ? 'Collapse' : 'Expand'}</span>
              </button>
            </div>
            {showFullDiff && (
              <div
                data-testid="diff-viewer"
                className="select-text divide-y divide-line/20 overflow-clip rounded-lg border border-line bg-sunken font-mono text-[11px] leading-relaxed"
              >
                {parseUnifiedDiff(
                  // The parser takes one CR from each line end; the second one stays visible.
                  approval.diff?.replaceAll('\r\n', '\r\r\n')
                ).map((line, idx) => (
                  <div
                    key={idx}
                    className={cn(
                      'flex items-stretch text-ink-2 transition-colors hover:bg-surface/20',
                      line.type === 'add' && 'bg-ok/15 text-ok',
                      line.type === 'delete' && 'bg-danger/15 text-danger',
                      line.type === 'header' && 'bg-accent/10 font-semibold text-accent',
                      line.type === 'meta' && 'bg-raised/40 italic text-ink-3'
                    )}
                  >
                    {[line.oldLineNumber, line.newLineNumber].map((number, column) => (
                      <span key={column} className="w-9 shrink-0 select-none border-r border-line/40 px-2 py-0.5 text-right text-[10px] text-ink-3/60">
                        {number ?? ''}
                      </span>
                    ))}
                    <span className={cn('min-w-0 flex-1 px-2 py-0.5', wrapped)}><VisibleText plain text={line.content} /></span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        <p ref={endRef} className="text-center text-[11px] text-ink-3">End of the request</p>
      </div>

      {/* Decision buttons: always in view, see .approval-actions */}
      <div
        ref={actionsRef}
        data-approval-actions
        className="approval-actions flex shrink-0 flex-wrap items-center justify-end gap-2 rounded-b-xl border-t border-line bg-surface px-4 py-2.5"
      >
        {wasRefused && (
          // Above the row, because buttons that shift would be missed by the next click.
          <p role="status" className="pointer-events-none absolute right-4 bottom-full mb-1 rounded-md bg-ink px-2 py-1 text-xs font-medium text-canvas">
            This request is new. Move the pointer, then click again.
          </p>
        )}
        <div className="mr-auto flex items-center gap-2">
          {hasMore && (
            // Beside the buttons, so that it never covers what it leads to.
            <button
              type="button"
              onClick={showMore}
              aria-label="More below"
              className="inline-flex items-center gap-1 rounded-full bg-ink px-2 py-1 text-[11px] font-medium text-canvas"
            >
              <ArrowDown size={12} aria-hidden />
              <span className="@max-md:hidden">More<span className="@max-lg:hidden"> below</span></span>
            </button>
          )}
          {isInactive && !mustCheck && <span className="text-xs text-ink-2 @max-lg:hidden">Wait…</span>}
        </div>
        {mustCheck ? (
          <button
            type="button"
            onClick={() => onDecision(approval.actionId, 'check')}
            disabled={disabled}
            className="inline-flex items-center gap-1.5 rounded-lg bg-accent px-3 py-1.5 text-xs font-medium text-on-accent hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-50"
          >
            {disabled ? <Loader2 size={13} aria-hidden className="animate-spin" /> : <RotateCw size={13} aria-hidden />}
            Check again
          </button>
        ) : mode === 'view' ? (
          <>
            <button
              type="button"
              data-testid="approval-reject-btn"
              onClick={(e) => openForm(e, 'reject')}
              disabled={isInactive}
              className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-raised px-3 py-1.5 text-xs font-medium text-danger transition-colors hover:border-danger/40 hover:bg-danger-soft disabled:cursor-not-allowed disabled:opacity-50"
            >
              <X size={13} />
              <span>Reject<span className="@max-2xl:hidden"> with Feedback</span></span>
            </button>
            {editable.length > 0 && (
              <button
                type="button"
                data-testid="approval-modify-btn"
                onClick={(e) => openForm(e, 'modify')}
                disabled={isInactive}
                className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-raised px-3 py-1.5 text-xs font-medium text-ink transition-colors hover:border-line-strong hover:bg-surface disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Edit3 size={13} />
                <span>Modify<span className="@max-2xl:hidden">{isCommand ? ' Command' : kind === 'edit' ? ' Diff' : ' Values'}</span></span>
              </button>
            )}
            <button
              type="button"
              data-testid="approval-approve-btn"
              onClick={(e) => answer(e, approval.actionId, 'approve')}
              disabled={isInactive}
              className="inline-flex items-center gap-1.5 rounded-lg bg-ok px-3.5 py-1.5 text-xs font-medium text-white shadow-sm transition hover:brightness-90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {isInactive ? <Clock size={13} aria-hidden /> : <Check size={13} aria-hidden />}
              <span>Approve<span className="@max-2xl:hidden"> & Run</span></span>
            </button>
          </>
        ) : (
          <>
            <button
              type="button"
              onClick={() => setMode('view')}
              className="rounded-lg border border-line px-3 py-1.5 text-xs text-ink-2 hover:bg-raised"
            >
              Cancel
            </button>
            {mode === 'modify' ? (
              <button
                type="button"
                data-testid="approval-submit-modify-btn"
                onClick={handleConfirmModify}
                disabled={isInactive || !isValid}
                className="rounded-lg bg-accent px-3 py-1.5 text-xs font-medium text-on-accent hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-50"
              >
                Submit Modified
              </button>
            ) : (
              <button
                type="button"
                data-testid="approval-confirm-reject-btn"
                onClick={handleConfirmReject}
                disabled={isInactive}
                className="rounded-lg bg-danger px-3 py-1.5 text-xs font-medium text-white hover:brightness-90 disabled:cursor-not-allowed disabled:opacity-50"
              >
                Confirm Rejection
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
};
