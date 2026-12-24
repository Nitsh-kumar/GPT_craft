import React, { useMemo, useState } from 'react';
import {
  ChevronDown,
  Terminal,
  Wrench,
  Bot,
  Check,
  Copy,
  AlertCircle,
  CheckCircle2,
  CircleStop,
  Clock,
  HelpCircle,
  Loader2,
  CornerDownRight,
} from 'lucide-react';
import type { AgentActionTelemetry } from '../../types';
import { cn } from '../../utils/cn';
import { readableJson } from './exactNumbers';
import { joinApprovedResults, openActionState, type OpenActionState } from './actionList';
import {
  formatLatency,
  getToolTierMeta,
  detectActionStatus,
} from '../../utils/telemetry';

export interface TelemetryDrawerProps {
  thoughts?: string[];
  actions?: AgentActionTelemetry[];
  isStreaming?: boolean;
  awaitingApproval?: boolean;
  /** The reply did not reach its end. */
  interrupted?: boolean;
  defaultExpanded?: boolean;
  className?: string;
}

const NO_ACTIONS: AgentActionTelemetry[] = [];

const OPEN_STATE: Record<OpenActionState, { label: string; className: string }> = {
  running: { label: 'Running', className: 'border-accent/30 bg-accent/10 text-accent' },
  waiting: { label: 'Waiting for approval', className: 'border-warn/30 bg-warn/15 text-warn' },
  unknown: { label: 'Result unknown', className: 'border-warn/30 bg-warn/15 text-warn' },
  stopped: { label: 'Stopped', className: 'border-warn/30 bg-warn/15 text-warn' },
  not_run: { label: 'Not run', className: 'border-line bg-sunken text-ink-2' },
};
// What needs the reader's attention first, when actions of one reply ended differently.
const BY_URGENCY = ['unknown', 'running', 'stopped', 'not_run'] as const;

// The dot moves, not the text: fading text would become hard to read.
const LiveDot = () => <span aria-hidden className="mr-1 inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-current align-middle" />;

export const TelemetryDrawer: React.FC<TelemetryDrawerProps> = ({
  thoughts = [],
  actions: reportedActions = NO_ACTIONS,
  isStreaming = false,
  awaitingApproval = false,
  interrupted = false,
  defaultExpanded = false,
  className,
}) => {
  const [openedAtFirst] = useState(defaultExpanded);
  const [readerChoice, setReaderChoice] = useState<boolean | null>(null);
  const [copiedActionId, setCopiedActionId] = useState<string | null>(null);

  const actions = useMemo(() => joinApprovedResults(reportedActions), [reportedActions]);
  const totalActions = actions.length;
  const totalThoughts = thoughts.length;

  if (totalActions === 0 && totalThoughts === 0) {
    return null;
  }

  const openStates = actions.map((a) => openActionState(a, { live: isStreaming, awaitingApproval }));
  const overall: OpenActionState | null = awaitingApproval
    ? 'waiting'
    : isStreaming
      ? 'running'
      : BY_URGENCY.find((state) => openStates.includes(state)) ?? (interrupted && !totalActions ? 'stopped' : null);
  const isRunning = overall === 'running';
  // These need a look, so the details open unless the reader closed them.
  const needsLook = totalActions > 0 && (overall === 'unknown' || overall === 'stopped' || overall === 'not_run');
  const isExpanded = readerChoice ?? (openedAtFirst || needsLook);

  const hasFailures = actions.some(
    (a) => detectActionStatus(a).isError && a.status !== 'aborted'
  );

  const totalDurationMs = actions.reduce<number>((sum, a) => {
    return sum + (typeof a.durationMs === 'number' ? a.durationMs : 0);
  }, 0);

  const handleCopy = (text: string, id: string) => {
    navigator.clipboard.writeText(text);
    setCopiedActionId(id);
    setTimeout(() => {
      setCopiedActionId((current) => (current === id ? null : current));
    }, 2000);
  };

  return (
    <div
      data-testid="telemetry-drawer"
      className={cn(
        'overflow-hidden rounded-xl border border-line bg-surface/90 shadow-sm transition-[border-color,box-shadow]',
        isRunning && 'border-accent/40 shadow-lift',
        className
      )}
    >
      {/* Compact Summary Bar (Always Visible, Click to Toggle) */}
      <button
        type="button"
        data-testid="telemetry-drawer-toggle"
        aria-expanded={isExpanded}
        onClick={() => setReaderChoice(!isExpanded)}
        className="flex w-full items-center justify-between gap-3 bg-sunken/40 px-3.5 py-2.5 text-left -outline-offset-2 transition-colors hover:bg-sunken/70"
      >
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          {/* Status Indicator */}
          <div className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md bg-raised border border-line">
            {isRunning ? (
              <Loader2 size={12} className="animate-spin text-accent" />
            ) : overall === 'stopped' || overall === 'not_run' ? (
              <CircleStop size={12} className="text-warn" />
            ) : overall ? (
              <HelpCircle size={12} className="text-warn" />
            ) : hasFailures ? (
              <AlertCircle size={12} className="text-danger" />
            ) : (
              <CheckCircle2 size={12} className="text-ok" />
            )}
          </div>

          <span className="font-mono text-xs font-semibold text-ink">
            Agent Telemetry
          </span>

          {/* Quick Counter Chips */}
          {totalActions > 0 && (
            <span
              data-testid="telemetry-actions-count"
              className="rounded border border-line bg-raised px-1.5 py-0.5 font-mono text-[10px] text-ink-2"
            >
              {totalActions} {totalActions === 1 ? 'tool call' : 'tool calls'}
            </span>
          )}

          {totalThoughts > 0 && (
            <span
              data-testid="telemetry-thoughts-count"
              className="rounded border border-line bg-raised px-1.5 py-0.5 font-mono text-[10px] text-ink-2"
            >
              {totalThoughts} {totalThoughts === 1 ? 'thought' : 'thoughts'}
            </span>
          )}

          {/* Capability Tier Badges in Summary */}
          {actions.some((a) => a.tier >= 2) && (
            <span className="rounded border border-warn/30 bg-warn/15 px-1.5 py-0.5 font-mono text-[9px] font-semibold text-warn">
              Tier 2 Mutation
            </span>
          )}

          {actions.some((a) => a.tier === 1) && (
            <span className="rounded border border-accent/30 bg-accent/10 px-1.5 py-0.5 font-mono text-[9px] font-semibold text-accent">
              Tier 1 Read-Only
            </span>
          )}

          {/* Latency Timing Badge */}
          {totalDurationMs > 0 && (
            <span
              data-testid="telemetry-total-latency"
              className="inline-flex items-center gap-1 rounded border border-line bg-raised px-1.5 py-0.5 font-mono text-[10px] text-ink-3"
            >
              <Clock size={10} />
              {formatLatency(totalDurationMs)}
            </span>
          )}
        </div>

        {/* Right Controls */}
        <div className="flex shrink-0 items-center gap-2">
          <span
            data-testid="telemetry-status-badge"
            className={cn(
              'rounded-full px-2 py-0.5 font-mono text-[10px] font-medium border',
              overall
                ? OPEN_STATE[overall].className
                : hasFailures
                  ? 'border-danger/30 bg-danger/10 text-danger'
                  : 'border-ok/30 bg-ok/10 text-ok'
            )}
          >
            {isRunning && <LiveDot />}
            {overall ? OPEN_STATE[overall].label : hasFailures ? 'Failed' : 'Completed'}
          </span>

          <span className="flex items-center gap-1 font-mono text-[11px] text-ink-3">
            <span>{isExpanded ? 'Hide' : 'Logs'}</span>
            <ChevronDown
              size={13}
              className={cn(
                'text-ink-3 transition-transform duration-200',
                isExpanded && 'rotate-180 text-ink'
              )}
            />
          </span>
        </div>
      </button>

      {/* Expanded Logs Drawer */}
      {isExpanded && (
        <div className="space-y-3.5 border-t border-line bg-surface p-3.5 text-xs">
          {/* Model Reasoning / Thought Trace */}
          {totalThoughts > 0 && (
            <div data-testid="agent-thought-trace" className="space-y-1.5">
              <div className="flex items-center gap-1.5 font-mono text-[11px] font-semibold uppercase tracking-wider text-accent">
                <Bot size={13} />
                <span>Model Reasoning Trace ({totalThoughts})</span>
              </div>
              <div className="space-y-1.5 rounded-lg border border-line bg-sunken/60 p-2.5 font-mono text-xs text-ink-2">
                {thoughts.map((thought, idx) => (
                  <div key={idx} className="flex items-start gap-2 leading-relaxed">
                    <span className="shrink-0 text-accent select-none font-semibold">
                      #{idx + 1}
                    </span>
                    <CornerDownRight
                      size={12}
                      className="mt-1 shrink-0 text-ink-3"
                    />
                    <span className="flex-1 whitespace-pre-wrap">{thought}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Tool Calls & Execution Results */}
          {totalActions > 0 && (
            <div data-testid="agent-action-telemetry" className="space-y-2.5">
              <div className="flex items-center justify-between font-mono text-[11px] font-semibold uppercase tracking-wider text-accent">
                <span className="flex items-center gap-1.5">
                  <Wrench size={13} />
                  <span>Workspace Tool Executions ({totalActions})</span>
                </span>
                <span className="text-[10px] text-ink-3 normal-case">
                  Detailed stdout / stderr & timing
                </span>
              </div>

              <div className="space-y-2">
                {actions.map((action, idx) => {
                  const statusInfo = detectActionStatus(action);
                  const openState = openStates[idx];
                  const tierMeta = getToolTierMeta(action.tier);
                  const durationStr = formatLatency(action.durationMs);
                  const actionKey = action.actionId || `act_${idx}`;
                  const isCopied = copiedActionId === actionKey;

                  return (
                    <div
                      key={actionKey}
                      data-testid={`action-telemetry-item-${action.tool}`}
                      className="rounded-lg border border-line bg-raised p-3 shadow-xs"
                    >
                      {/* Action Header */}
                      <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-line/60">
                        <div className="flex items-center gap-2">
                          <Terminal size={13} className="text-accent shrink-0" />
                          <span className="font-mono text-xs font-semibold text-ink">
                            {action.tool}
                          </span>
                          {/* Capability Tier Badge */}
                          <span
                            data-testid={`tier-badge-${action.tool}`}
                            className={cn(
                              'rounded px-1.5 py-0.5 font-mono text-[9px] font-semibold border',
                              tierMeta.badgeClass
                            )}
                          >
                            {tierMeta.shortLabel}
                          </span>
                        </div>

                        <div className="flex items-center gap-2">
                          {/* Latency badge */}
                          {durationStr && (
                            <span
                              data-testid={`latency-badge-${action.tool}`}
                              className="inline-flex items-center gap-1 rounded bg-sunken px-1.5 py-0.5 font-mono text-[10px] text-ink-3 border border-line"
                            >
                              <Clock size={10} />
                              {durationStr}
                            </span>
                          )}

                          {/* Status / Exit code badge */}
                          <span
                            data-testid={`status-badge-${action.tool}`}
                            className={cn(
                              'rounded px-1.5 py-0.5 font-mono text-[10px] font-medium border',
                              openState
                                ? OPEN_STATE[openState].className
                                : statusInfo.isError
                                  ? 'border-danger/30 bg-danger/10 text-danger'
                                  : 'border-ok/30 bg-ok/10 text-ok'
                            )}
                          >
                            {openState === 'running' && <LiveDot />}
                            {openState ? OPEN_STATE[openState].label : statusInfo.statusLabel}
                          </span>
                        </div>
                      </div>

                      {/* Parameters */}
                      {action.args && Object.keys(action.args).length > 0 && (
                        <div className="mt-2 text-[11px]">
                          <span className="font-mono font-medium text-ink-3 uppercase text-[9px] tracking-wider block mb-1">
                            Parameters
                          </span>
                          <div className="rounded border border-line bg-sunken/70 p-2 font-mono text-ink-2 overflow-x-auto max-h-32">
                            <pre className="whitespace-pre-wrap [overflow-wrap:anywhere]">
                              {readableJson(action.args)}
                            </pre>
                          </div>
                        </div>
                      )}

                      {openState === 'stopped' && action.output === undefined && (
                        <p className="mt-2 text-xs leading-relaxed text-ink-2">
                          The reply was stopped before a result arrived. This action only reads.
                        </p>
                      )}
                      {openState === 'not_run' && action.output === undefined && (
                        <p className="mt-2 text-xs leading-relaxed text-ink-2">
                          The reply was stopped before you were asked. This action was not run.
                        </p>
                      )}
                      {openState === 'unknown' && action.output === undefined && (
                        <p className="mt-2 text-xs leading-relaxed text-ink-2">
                          The connection ended before the result arrived. This action may or may not have finished. Check before you try it again.
                        </p>
                      )}

                      {/* Tool Result: stdout / stderr / error */}
                      {action.output !== undefined && (
                        <div className="mt-2">
                          <div className="flex items-center justify-between mb-1">
                            <span className="font-mono font-medium text-ink-3 uppercase text-[9px] tracking-wider">
                              Output & Results
                            </span>
                            <button
                              type="button"
                              onClick={() => handleCopy(action.output || '', actionKey)}
                              data-testid={`copy-output-${action.tool}`}
                              className="flex items-center gap-1 rounded px-1.5 py-0.5 font-mono text-[10px] text-ink-3 hover:text-ink hover:bg-sunken border border-transparent hover:border-line transition-colors"
                            >
                              {isCopied ? (
                                <>
                                  <Check size={10} className="text-ok" />
                                  <span className="text-ok font-semibold">Copied</span>
                                </>
                              ) : (
                                <>
                                  <Copy size={10} />
                                  <span>Copy</span>
                                </>
                              )}
                            </button>
                          </div>

                          <div
                            className={cn(
                              'rounded border bg-sunken p-2.5 font-mono text-[11px] leading-relaxed overflow-x-auto max-h-48',
                              statusInfo.isError && !openState
                                ? 'border-danger/30 text-danger/95'
                                : 'border-line text-ink-2'
                            )}
                          >
                            <pre className="whitespace-pre-wrap [overflow-wrap:anywhere]">{action.output}</pre>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
