import React, { useLayoutEffect, useRef, useState } from 'react';
import {
  ShieldAlert,
  Check,
  X,
  Edit3,
  FileCode,
  Terminal,
  MessageSquare,
  ChevronDown,
  ChevronUp,
  Copy,
} from 'lucide-react';
import { ApprovalRequiredEnvelope } from '../../types';
import { cn } from '../../utils/cn';
import { parseUnifiedDiff } from '../../utils/telemetry';

interface ApprovalCardProps {
  approval: ApprovalRequiredEnvelope;
  onDecision: (
    actionId: string,
    decision: 'approve' | 'modify' | 'reject',
    modifiedParams?: Record<string, unknown>,
    feedback?: string
  ) => void;
  disabled?: boolean;
}

export const ApprovalCard: React.FC<ApprovalCardProps> = ({
  approval,
  onDecision,
  disabled = false,
}) => {
  const isCommand = Boolean(
    approval.tool === 'run_terminal_command' ||
    approval.parameters.command !== undefined
  );
  const initialCommand = String(approval.parameters.command || '');

  const [mode, setMode] = useState<'view' | 'modify' | 'reject'>('view');
  const [modifiedPath, setModifiedPath] = useState(String(approval.parameters.path || ''));
  const [modifiedContent, setModifiedContent] = useState(String(approval.parameters.content || ''));
  const [modifiedCommand, setModifiedCommand] = useState(initialCommand);
  const [feedback, setFeedback] = useState('');
  const [showFullDiff, setShowFullDiff] = useState(true);
  const [commandCopied, setCommandCopied] = useState(false);

  const parsedDiff = parseUnifiedDiff(approval.diff);
  const targetPath = String(approval.parameters.path || 'Unknown');
  const nameStart = Math.max(targetPath.lastIndexOf('/'), targetPath.lastIndexOf('\\')) + 1;

  const cardRef = useRef<HTMLDivElement>(null);
  const detailsRef = useRef<HTMLDivElement>(null);
  const formRef = useRef<HTMLDivElement>(null);
  const targetRef = useRef<HTMLDivElement>(null);

  // Start at the form for changes or feedback; the card may also have grown.
  useLayoutEffect(() => {
    if (mode === 'view') return;
    const details = detailsRef.current;
    const form = formRef.current;
    if (details && form) {
      details.scrollTop += form.getBoundingClientRect().top - details.getBoundingClientRect().top - 12;
    }
    cardRef.current?.scrollIntoView({ block: 'nearest' });
  }, [mode]);

  // A path too long even for several lines scrolls; start at the file name.
  useLayoutEffect(() => {
    if (targetRef.current) targetRef.current.scrollTop = targetRef.current.scrollHeight;
  }, [targetPath]);

  const handleCopyCommand = (cmd: string) => {
    navigator.clipboard.writeText(cmd);
    setCommandCopied(true);
    setTimeout(() => setCommandCopied(false), 2000);
  };

  const handleApprove = () => {
    onDecision(approval.actionId, 'approve');
  };

  const handleConfirmModify = () => {
    if (isCommand) {
      onDecision(
        approval.actionId,
        'modify',
        {
          command: modifiedCommand,
        }
      );
    } else {
      onDecision(
        approval.actionId,
        'modify',
        {
          path: modifiedPath,
          content: modifiedContent,
          mode: approval.parameters.mode || 'write',
        }
      );
    }
    setMode('view');
  };

  const handleConfirmReject = () => {
    onDecision(approval.actionId, 'reject', undefined, feedback.trim() || 'Action rejected by user');
    setMode('view');
  };

  return (
    // Never taller than the message area (100cqh), so the buttons stay in view
    // and only the details in the middle scroll.
    <div
      ref={cardRef}
      data-approval-card
      data-testid="approval-card"
      className="my-3 flex max-h-[max(16rem,calc(100cqh-2rem))] scroll-my-3 flex-col overflow-hidden rounded-xl border border-warn/40 bg-surface/80 shadow-lift"
    >
      {/* Header */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-line bg-warn/10 px-4 py-2.5">
        <div className="flex items-center gap-2">
          <div className="flex h-6 w-6 items-center justify-center rounded-md bg-warn/20 text-warn">
            <ShieldAlert size={14} />
          </div>
          <div className="flex items-center gap-2">
            <span className="font-mono text-xs font-semibold text-ink">
              {approval.tool}
            </span>
            <span className="rounded border border-warn/30 bg-warn/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-warn">
              Tier {approval.tier} HITL
            </span>
          </div>
        </div>
        <span className="font-mono text-[11px] text-warn font-medium">
          Approval Required
        </span>
      </div>

      {/* Target path or command: always in view next to the decision */}
      <div className="mx-4 mt-3 flex shrink-0 items-start gap-2 rounded-lg border border-line bg-sunken/60 px-3 py-1.5 font-mono text-xs">
        {isCommand ? (
          <Terminal size={13} className="mt-0.5 shrink-0 text-accent" />
        ) : (
          <FileCode size={13} className="mt-0.5 shrink-0 text-accent" />
        )}
        <span className="shrink-0 text-ink-3">{isCommand ? 'Command:' : 'Target:'}</span>
        {isCommand ? (
          <div className="max-h-20 min-w-0 flex-1 overflow-y-auto break-all font-medium text-ink">{initialCommand}</div>
        ) : (
          <div ref={targetRef} data-testid="approval-target" className="max-h-20 min-w-0 flex-1 overflow-y-auto break-all text-ink-2">
            {targetPath.slice(0, nameStart)}
            <strong className="font-semibold text-ink">{targetPath.slice(nameStart)}</strong>
          </div>
        )}
      </div>

      {/* Details */}
      <div
        ref={detailsRef}
        role="region"
        aria-label="Details of this request"
        tabIndex={0}
        className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3 text-xs -outline-offset-2"
      >
        {/* Rationale */}
        <div>
          <span className="font-semibold text-ink-3 uppercase text-[10px] tracking-wider block mb-1">
            Rationale
          </span>
          <p className="text-ink text-sm leading-relaxed bg-raised/50 p-2.5 rounded-lg border border-line">
            {approval.rationale || (isCommand ? 'Running terminal command' : 'Mutating workspace file')}
          </p>
        </div>

        {/* Diff Preview / Modification Editor */}
        {mode === 'modify' ? (
          <div ref={formRef} className="space-y-2 border border-line rounded-lg bg-raised p-3">
            <div className="flex items-center justify-between">
              <span className="font-mono font-semibold text-xs text-accent">
                {isCommand ? 'Modify Shell Command' : 'Modify Target Content'}
              </span>
              <span className="text-[11px] text-ink-3">
                {isCommand ? 'Edit command line below' : 'Edit file content below'}
              </span>
            </div>
            {isCommand ? (
              <div>
                <label className="block text-[11px] text-ink-3 mb-1 font-mono">Shell Command:</label>
                <input
                  type="text"
                  value={modifiedCommand}
                  onChange={(e) => setModifiedCommand(e.target.value)}
                  className="w-full rounded border border-line bg-sunken px-2.5 py-1.5 font-mono text-xs text-ink focus:border-accent"
                />
              </div>
            ) : (
              <>
                <div>
                  <label className="block text-[11px] text-ink-3 mb-1 font-mono">File Path:</label>
                  <textarea
                    rows={2}
                    value={modifiedPath}
                    onChange={(e) => setModifiedPath(e.target.value.replace(/[\r\n]+/g, ''))}
                    className="block field-sizing-content w-full resize-none break-all rounded border border-line bg-sunken px-2.5 py-1.5 font-mono text-xs text-ink focus:border-accent"
                  />
                </div>
                <div>
                  <label className="block text-[11px] text-ink-3 mb-1 font-mono">New Content:</label>
                  <textarea
                    value={modifiedContent}
                    onChange={(e) => setModifiedContent(e.target.value)}
                    rows={8}
                    className="w-full rounded border border-line bg-sunken p-2.5 font-mono text-xs text-ink focus:border-accent"
                  />
                </div>
              </>
            )}
          </div>
        ) : mode === 'reject' ? (
          <div ref={formRef} className="space-y-2 border border-danger/30 rounded-lg bg-danger-soft/20 p-3">
            <div className="flex items-center justify-between">
              <span className="font-mono font-semibold text-xs text-danger">Rejection Feedback</span>
              <span className="text-[11px] text-ink-3">Inject feedback into agent to re-plan</span>
            </div>
            <textarea
              value={feedback}
              onChange={(e) => setFeedback(e.target.value)}
              placeholder="Explain why this action is rejected or propose alternate instructions..."
              rows={3}
              className="w-full rounded border border-line bg-sunken p-2.5 text-xs text-ink focus:border-danger"
            />
          </div>
        ) : (
          <div>
            <div className="flex items-center justify-between mb-1">
              <span className="font-semibold text-ink-3 uppercase text-[10px] tracking-wider">
                {isCommand ? 'Execution Plan' : 'Proposed Diff'}
              </span>
              <button
                type="button"
                onClick={() => setShowFullDiff(!showFullDiff)}
                className="flex items-center gap-1 text-[11px] text-ink-3 hover:text-ink font-mono"
              >
                {showFullDiff ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                <span>{showFullDiff ? 'Collapse' : 'Expand'}</span>
              </button>
            </div>
            {showFullDiff && (
              isCommand ? (
                <div
                  data-testid="command-viewer"
                  className="overflow-hidden rounded-lg border border-line bg-sunken font-mono text-xs shadow-sm"
                >
                  <div className="flex items-center justify-between border-b border-line/60 bg-raised/70 px-3 py-1.5 text-[11px] text-ink-3">
                    <div className="flex items-center gap-2">
                      <div className="flex items-center gap-1 select-none">
                        <span className="h-2 w-2 rounded-full bg-danger/50" />
                        <span className="h-2 w-2 rounded-full bg-warn/50" />
                        <span className="h-2 w-2 rounded-full bg-ok/50" />
                      </div>
                      <span className="text-line-strong select-none">|</span>
                      <Terminal size={12} className="text-accent shrink-0" />
                      <span className="font-semibold text-ink-2">Terminal Shell</span>
                      <span className="text-ink-3/70 select-none">· workspace root</span>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleCopyCommand(initialCommand)}
                      data-testid="copy-command-btn"
                      className="flex items-center gap-1 rounded px-2 py-0.5 text-[10px] font-mono text-ink-3 hover:text-ink hover:bg-raised transition-colors border border-transparent hover:border-line"
                    >
                      {commandCopied ? (
                        <>
                          <Check size={11} className="text-ok" />
                          <span className="text-ok font-semibold">Copied</span>
                        </>
                      ) : (
                        <>
                          <Copy size={11} />
                          <span>Copy</span>
                        </>
                      )}
                    </button>
                  </div>
                  <div className="p-3 bg-sunken/90 select-text">
                    <div className="flex items-start gap-2">
                      <span className="select-none font-bold text-accent">$</span>
                      <pre className="text-ok font-medium whitespace-pre-wrap break-all flex-1">{initialCommand}</pre>
                    </div>
                  </div>
                </div>
              ) : (
                <div
                  data-testid="diff-viewer"
                  className="overflow-hidden rounded-lg border border-line bg-sunken font-mono text-[11px] leading-relaxed select-text"
                >
                  <div className="min-w-full divide-y divide-line/20">
                    {parsedDiff.map((line, idx) => {
                      let rowStyle = 'text-ink-2';
                      if (line.type === 'add') {
                        rowStyle = 'bg-ok/15 text-ok';
                      } else if (line.type === 'delete') {
                        rowStyle = 'bg-danger/15 text-danger';
                      } else if (line.type === 'header') {
                        rowStyle = 'bg-accent/10 text-accent font-semibold';
                      } else if (line.type === 'meta') {
                        rowStyle = 'bg-raised/40 text-ink-3 italic';
                      }

                      return (
                        <div
                          key={idx}
                          className={cn('flex items-stretch hover:bg-surface/20 transition-colors', rowStyle)}
                        >
                          {/* Old line number */}
                          <span className="w-9 shrink-0 select-none px-2 py-0.5 text-right font-mono text-[10px] text-ink-3/60 border-r border-line/40">
                            {line.oldLineNumber ?? ''}
                          </span>
                          {/* New line number */}
                          <span className="w-9 shrink-0 select-none px-2 py-0.5 text-right font-mono text-[10px] text-ink-3/60 border-r border-line/40">
                            {line.newLineNumber ?? ''}
                          </span>
                          {/* Line content */}
                          <span className="min-w-0 flex-1 whitespace-pre-wrap px-2 py-0.5 [overflow-wrap:anywhere]">
                            {line.content}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )
            )}
          </div>
        )}
      </div>

      {/* Decision buttons: outside the scrolling part */}
      <div className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-line px-4 py-3">
        {mode === 'modify' ? (
          <>
            <button
              type="button"
              onClick={() => setMode('view')}
              className="rounded-lg border border-line px-3 py-1.5 text-xs text-ink-2 hover:bg-raised"
            >
              Cancel
            </button>
            <button
              type="button"
              data-testid="approval-submit-modify-btn"
              onClick={handleConfirmModify}
              disabled={disabled}
              className="rounded-lg bg-accent px-3 py-1.5 font-medium text-xs text-on-accent hover:bg-accent-hover disabled:opacity-50"
            >
              Submit Modified
            </button>
          </>
        ) : mode === 'reject' ? (
          <>
            <button
              type="button"
              onClick={() => setMode('view')}
              className="rounded-lg border border-line px-3 py-1.5 text-xs text-ink-2 hover:bg-raised"
            >
              Cancel
            </button>
            <button
              type="button"
              data-testid="approval-confirm-reject-btn"
              onClick={handleConfirmReject}
              disabled={disabled}
              className="rounded-lg bg-danger px-3 py-1.5 font-medium text-xs text-white hover:brightness-90 disabled:opacity-50"
            >
              Confirm Rejection
            </button>
          </>
        ) : (
          <>
            <button
              type="button"
              data-testid="approval-reject-btn"
              onClick={() => setMode('reject')}
              disabled={disabled}
              className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-raised px-3 py-1.5 font-medium text-xs text-danger hover:border-danger/40 hover:bg-danger-soft transition-colors disabled:opacity-50"
            >
              <X size={13} />
              <span>Reject with Feedback</span>
            </button>
            <button
              type="button"
              data-testid="approval-modify-btn"
              onClick={() => setMode('modify')}
              disabled={disabled}
              className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-raised px-3 py-1.5 font-medium text-xs text-ink hover:border-line-strong hover:bg-surface transition-colors disabled:opacity-50"
            >
              <Edit3 size={13} />
              <span>{isCommand ? 'Modify Command' : 'Modify Diff'}</span>
            </button>
            <button
              type="button"
              data-testid="approval-approve-btn"
              onClick={handleApprove}
              disabled={disabled}
              className="inline-flex items-center gap-1.5 rounded-lg bg-ok text-white px-3.5 py-1.5 font-medium text-xs hover:brightness-90 shadow-sm transition disabled:opacity-50"
            >
              <Check size={13} />
              <span>Approve & Run</span>
            </button>
          </>
        )}
      </div>
    </div>
  );
};
