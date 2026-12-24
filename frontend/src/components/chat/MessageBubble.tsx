import React, { memo, useState } from 'react';
import { ApprovalAnswer, Message, CraftMode } from '../../types';
import { cn } from '../../utils/cn';
import { Copy, Check, Sparkles, Compass, Code2, Lightbulb, Bot } from 'lucide-react';
import { ApprovalCard } from './ApprovalCard';
import { SafeMarkdown } from './SafeMarkdown';
import { TelemetryDrawer } from './TelemetryDrawer';

interface MessageBubbleProps {
  message: Message;
  modelName?: string;
  modeName?: CraftMode;
  isStreaming?: boolean;
  /** Something is being sent or received, so a decision could not be sent now. */
  isBusy?: boolean;
  /** The approval follows another one in the same turn. */
  isNextRequest?: boolean;
  onApprovalDecision?: (
    actionId: string,
    decision: ApprovalAnswer,
    modifiedParams?: Record<string, unknown>,
    feedback?: string
  ) => void;
}

const getModeMeta = (mode?: CraftMode) => {
  switch (mode) {
    case 'agent':
      return {
        label: 'Agent Studio',
        badge: 'AGENT',
        icon: <Bot size={12} className="text-accent" />,
        pillClass: 'border-accent/35 bg-accent-soft text-accent',
      };
    case 'architect':
      return { label: 'Deep Architect', icon: <Compass size={12} className="text-blue-500" />, pillClass: 'border-line bg-raised text-ink-3' };
    case 'code':
      return { label: 'Code Craft', icon: <Code2 size={12} className="text-emerald-500" />, pillClass: 'border-line bg-raised text-ink-3' };
    case 'brainstorm':
      return { label: 'Brainstorm', icon: <Lightbulb size={12} className="text-amber-500" />, pillClass: 'border-line bg-raised text-ink-3' };
    case 'standard':
    default:
      return { label: 'Standard Craft', icon: <Sparkles size={12} className="text-accent" />, pillClass: 'border-line bg-raised text-ink-3' };
  }
};

// While a reply streams, only its own message changes; the others keep their last render.
export const MessageBubble = memo(function MessageBubble({
  message,
  modelName = 'GPTCraft Engine',
  modeName = 'standard',
  isStreaming = false,
  isBusy = false,
  isNextRequest = false,
  onApprovalDecision,
}: MessageBubbleProps) {
  const isUser = message.role === 'user';
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    navigator.clipboard.writeText(message.content);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const time = new Date(message.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const effectiveMode = message.mode || modeName;
  const modeMeta = getModeMeta(effectiveMode);

  if (isUser) {
    return (
      <div className="group flex w-full animate-in flex-col items-end py-2">
        <div className="flex items-center gap-2 mb-1 px-1">
          <span className="text-[11px] font-mono text-ink-3">Prompt</span>
          <time className="text-[10px] text-ink-3 tabular-nums opacity-0 group-hover:opacity-100 transition-opacity">
            {time}
          </time>
        </div>
        <div className="max-w-[85%] rounded-2xl rounded-tr-sm border border-line-strong bg-raised px-4 py-3 text-[0.95rem] leading-relaxed text-ink shadow-lift sm:max-w-[75%]">
          <SafeMarkdown text={message.content} />
        </div>
      </div>
    );
  }

  const hasThoughts = Boolean(message.thoughts && message.thoughts.length > 0);
  const hasActions = Boolean(message.actions && message.actions.length > 0);
  const hasApproval = Boolean(message.approvalRequired);
  const isInterrupted = message.status === 'interrupted';
  if (!message.content && !hasThoughts && !hasActions && !hasApproval && !isInterrupted) return null;

  return (
    <div className="group flex w-full animate-in flex-col rounded-xl border border-line bg-surface/60 p-4 sm:p-5 shadow-lift transition-colors hover:border-line-strong">
      {/* Assistant Meta Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 pb-3 mb-3 border-b border-line text-xs">
        <div className="flex items-center gap-2.5">
          <div className="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg border border-line bg-raised">
            <img src="/craft_logo.png" alt="GPTCraft" className="h-3.5 w-3.5 object-contain" />
          </div>
          <div className="flex items-center gap-1.5">
            <span className="font-display font-semibold text-ink text-xs">GPTCraft</span>
            <span className="text-line-strong">·</span>
            <span className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-sunken border border-line text-ink-2">
              {modelName}
            </span>
            <span
              data-testid="message-mode-badge"
              className={cn('inline-flex items-center gap-1 text-[11px] font-medium px-1.5 py-0.5 rounded border', modeMeta.pillClass)}
            >
              {modeMeta.icon}
              <span>{modeMeta.label}</span>
              {modeMeta.badge && (
                <span className="rounded bg-accent text-on-accent px-1 py-px font-mono text-[9px] font-semibold tracking-wider">
                  {modeMeta.badge}
                </span>
              )}
            </span>
          </div>
        </div>

        {/* Action controls */}
        <div className="flex items-center gap-2 text-ink-3">
          <button
            onClick={handleCopy}
            className={cn(
              'inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-[11px] font-mono border border-line bg-raised transition-colors hover:text-ink hover:border-line-strong',
              copied && 'text-ok border-ok/40 bg-ok/10'
            )}
            title="Copy message text"
          >
            {copied ? <Check size={12} /> : <Copy size={12} />}
            <span>{copied ? 'Copied' : 'Copy'}</span>
          </button>
          <time className="text-[11px] font-mono tabular-nums">{time}</time>
        </div>
      </div>

      {/* Agent Telemetry Drawer (Thoughts & Workspace Tool Executions) */}
      {(hasThoughts || hasActions) && (
        <TelemetryDrawer
          thoughts={message.thoughts}
          actions={message.actions}
          isStreaming={isStreaming}
          awaitingApproval={hasApproval && !message.approvalRequired?.answerUnknown}
          interrupted={isInterrupted}
          defaultExpanded={isStreaming}
          className="mb-3"
        />
      )}

      {/* Human-In-The-Loop Approval Card */}
      {message.approvalRequired && (
        <ApprovalCard
          // A new card per action: nothing typed for one may be sent for another.
          // It also starts anew when what it shows or offers has changed.
          key={[
            message.approvalRequired.actionId,
            Boolean(message.approvalRequired.answerUnknown),
            Boolean(message.approvalRequired.exactText),
          ].join()}
          approval={message.approvalRequired}
          onDecision={onApprovalDecision || (() => {})}
          disabled={isBusy}
          isNext={isNextRequest}
        />
      )}

      {message.status === 'interrupted' && (
        <p className="mb-3 text-xs text-warn" role="status">Generation interrupted — this response is incomplete.</p>
      )}
      {/* Structured Content Stream */}
      <div className="min-w-0 flex-1">
        <SafeMarkdown text={message.content} reply />
      </div>
    </div>
  );
});
