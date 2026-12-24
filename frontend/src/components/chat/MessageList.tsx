import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ApprovalAnswer, Message, CraftMode } from '../../types';
import { announceApproval } from './approvalTarget';
import { MessageBubble } from './MessageBubble';
import { Compass, Code2, Lightbulb, ShieldAlert, Sparkles, ArrowUpRight, Bot } from 'lucide-react';
import { cn } from '../../utils/cn';

interface MessageListProps {
  messages: Message[];
  isGenerating: boolean;
  userName?: string;
  selectedMode?: CraftMode;
  selectedModelName?: string;
  onQuickPrompt?: (prompt: string, mode?: CraftMode) => void;
  onApprovalDecision?: (
    actionId: string,
    decision: ApprovalAnswer,
    modifiedParams?: Record<string, unknown>,
    feedback?: string
  ) => void;
}

interface WorkbenchCard {
  mode: CraftMode;
  title: string;
  category: string;
  prompt: string;
  tag: string;
  icon: React.ReactNode;
  accentColor: string;
  borderColor: string;
  featured?: boolean;
}

const WORKBENCH_CARDS: WorkbenchCard[] = [
  {
    mode: 'architect',
    title: 'Deep Architect',
    category: 'System & Schema Design',
    prompt: 'Design a fault-tolerant distributed architecture for high-concurrency real-time AI agents.',
    tag: 'Frontier Reasoning',
    icon: <Compass size={18} />,
    accentColor: 'text-blue-500 bg-blue-500/10',
    borderColor: 'hover:border-blue-500/40',
  },
  {
    mode: 'code',
    title: 'Code Craft',
    category: 'Full-Stack Engineering',
    prompt: 'Write a clean, production-grade custom React 19 hook for resilient Server-Sent Events (SSE).',
    tag: 'Typed & Optimized',
    icon: <Code2 size={18} />,
    accentColor: 'text-emerald-500 bg-emerald-500/10',
    borderColor: 'hover:border-emerald-500/40',
  },
  {
    mode: 'brainstorm',
    title: 'Brainstorm',
    category: 'Strategy & Ideation',
    prompt: 'Brainstorm 4 high-leverage wedge features that differentiate an AI developer platform.',
    tag: 'Divergent Synthesis',
    icon: <Lightbulb size={18} />,
    accentColor: 'text-amber-500 bg-amber-500/10',
    borderColor: 'hover:border-amber-500/40',
  },
  {
    mode: 'standard',
    title: 'Standard Craft',
    category: 'Fast Technical Synthesis',
    prompt: 'Break down vector embedding quantization trade-offs: scalar, product, and 1-bit RaBitQ.',
    tag: 'Quick Answers',
    icon: <Sparkles size={18} />,
    accentColor: 'text-accent bg-accent-soft',
    borderColor: 'hover:border-accent/40',
  },
  {
    mode: 'agent',
    title: 'Agent Studio',
    category: 'Autonomous Workspace Agent',
    prompt: 'Inspect the repository architecture and outline the safest next execution steps.',
    tag: 'AGENT STUDIO',
    icon: <Bot size={18} />,
    accentColor: 'text-accent bg-accent-soft',
    borderColor: 'hover:border-accent/50',
    featured: true,
  },
];

const NEAR_END = 48;
const CARD_MARGIN = 12;
const newestCard = (scroller: HTMLElement) =>
  [...scroller.querySelectorAll<HTMLElement>('[data-approval-card]')].at(-1);

export const MessageList = ({
  messages,
  isGenerating,
  userName,
  selectedMode = 'standard',
  selectedModelName = 'No model selected',
  onQuickPrompt,
  onApprovalDecision,
}: MessageListProps) => {
  const scrollerRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  // False from the moment the reader scrolls up until they return to the end.
  const followRef = useRef(true);
  const lastTopRef = useRef(0);
  const openAtStartRef = useRef(false);

  const isEmpty = messages.length === 0;
  const [cardOutOfView, setCardOutOfView] = useState(false);

  // The buttons decide: a card whose buttons can be used needs no notice.
  const checkCard = useCallback(() => {
    const scroller = scrollerRef.current;
    const buttons = scroller && newestCard(scroller)?.querySelector('[data-approval-actions]');
    if (!scroller || !buttons) return setCardOutOfView(false);
    const area = scroller.getBoundingClientRect();
    const box = buttons.getBoundingClientRect();
    // A few pixels of tolerance: a new message slides in from slightly lower.
    setCardOutOfView(box.top < area.top - 8 || box.bottom > area.bottom + 8);
  }, []);

  const showNewest = useCallback(() => {
    const scroller = scrollerRef.current;
    if (!scroller) return;
    if (followRef.current) {
      const card = newestCard(scroller);
      if (isEmpty) {
        scroller.scrollTop = 0;
      } else if (card) {
        // A decision is needed: keep the card in view, even with text below it.
        const area = scroller.getBoundingClientRect();
        const box = card.getBoundingClientRect();
        const margin = area.height < 200 ? 2 : CARD_MARGIN;
        const above = box.top - margin - area.top;
        const below = box.bottom + margin - area.bottom;
        // A card larger than the area opens at its start, then moves freely.
        const isTall = below > above;
        if (openAtStartRef.current && isTall) scroller.scrollTop += above;
        else if (above > 0 && below > 0) scroller.scrollTop += Math.min(above, below);
        else if (above < 0 && below < 0) scroller.scrollTop += Math.max(above, below);
      } else {
        scroller.scrollTop = scroller.scrollHeight;
      }
      lastTopRef.current = scroller.scrollTop;
    }
    checkCard();
  }, [isEmpty, checkCard]);

  const goToCard = () => {
    const card = scrollerRef.current && newestCard(scrollerRef.current);
    followRef.current = true;
    openAtStartRef.current = true;
    showNewest();
    card?.focus({ preventScroll: true });
  };

  const handleScroll = () => {
    const scroller = scrollerRef.current;
    if (!scroller) return;
    const top = scroller.scrollTop;
    // From the first scroll on, the reader decides which part of a tall card is in view.
    if (top !== lastTopRef.current) openAtStartRef.current = false;
    const toEnd = scroller.scrollHeight - scroller.clientHeight - top;
    if (isEmpty) followRef.current = top === 0;
    else if (top < lastTopRef.current) followRef.current = toEnd < 2;
    else if (toEnd < NEAR_END) followRef.current = true;
    lastTopRef.current = top;
    checkCard();
  };

  // Covers growing text, opening details and window size changes alike.
  useEffect(() => {
    const observer = new ResizeObserver(showNewest);
    if (scrollerRef.current) observer.observe(scrollerRef.current);
    if (contentRef.current) observer.observe(contentRef.current);
    return () => observer.disconnect();
  }, [showNewest]);

  // Opening a chat and sending a message always go to the end.
  const newestFirst = [...messages].reverse();
  const lastPromptId = newestFirst.find((m) => m.role === 'user')?.id;
  useLayoutEffect(() => {
    followRef.current = true;
  }, [lastPromptId, isEmpty]);

  // A request for approval comes into view only for a reader who is at the end.
  const approval = newestFirst.find((m) => m.approvalRequired)?.approvalRequired;
  const approvalId = approval?.actionId;
  useLayoutEffect(() => {
    openAtStartRef.current = Boolean(approvalId);
    showNewest();
  }, [lastPromptId, approvalId, showNewest]);

  // Counts the requests of one turn, so that a new card is not taken for the last one.
  const [request, setRequest] = useState<{ id?: string; promptId?: string; number: number }>({ number: 0 });
  if (approvalId && approvalId !== request.id) {
    setRequest({ id: approvalId, promptId: lastPromptId, number: request.promptId === lastPromptId ? request.number + 1 : 1 });
  }

  const firstName = userName?.split(' ')[0] || userName?.split('@')[0] || 'Maker';
  const lastIsEmptyAssistant =
    messages.length > 0 && messages[messages.length - 1].role === 'assistant' && !messages[messages.length - 1].content;

  return (
    <div className="relative flex min-h-0 flex-1 flex-col">
      <div
        ref={scrollerRef}
        onScroll={handleScroll}
        onAnimationEnd={showNewest}
        data-testid="message-scroller"
        className="min-h-0 flex-1 overflow-y-auto [container-type:size]"
      >
        {/* Otherwise the browser may look up the host of a link before anyone opens it. */}
        <meta httpEquiv="x-dns-prefetch-control" content="off" />
        <div ref={contentRef} className="mx-auto flex min-h-full w-full max-w-4xl flex-col px-4 sm:px-6">
          {isEmpty ? (
            <div className="flex flex-1 flex-col justify-center py-10 sm:py-16">
              {/* Studio Workbench Header */}
              <div className="mb-8">
                <div className="inline-flex items-center gap-2 rounded-full border border-line bg-sunken px-3 py-1 text-[11px] font-medium text-ink-3">
                  <span>Active Model: <strong className="text-ink font-semibold">{selectedModelName}</strong></span>
                </div>

                <h1 className="mt-4 font-display text-3xl sm:text-4xl font-semibold tracking-[-0.03em] text-ink">
                  Studio Workbench, <span className="text-accent">{firstName}</span>.
                </h1>
                <p className="mt-2 text-sm text-ink-3 max-w-xl">
                  Select a specialized Craft Mode below or type directly to begin reasoning.
                </p>
              </div>

              {/* Interactive Craft Mode Workbench Cards */}
              {onQuickPrompt && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
                  {WORKBENCH_CARDS.map((card) => {
                    const isCurrentMode = selectedMode === card.mode;
                    return (
                      <button
                        key={card.mode}
                        type="button"
                        data-testid={`starter-card-${card.mode}`}
                        onClick={() => onQuickPrompt(card.prompt, card.mode)}
                        className={cn(
                          'group relative flex flex-col text-left p-4 rounded-xl border bg-raised transition-all duration-200 shadow-lift',
                          card.featured && 'sm:col-span-2',
                          isCurrentMode ? 'border-accent ring-1 ring-accent/20' : 'border-line',
                          card.borderColor,
                          'hover:shadow-float active:translate-y-px'
                        )}
                      >
                        <div className="flex items-center justify-between w-full mb-2.5">
                          <div className="flex items-center gap-2">
                            <span className={cn('p-1.5 rounded-lg', card.accentColor)}>
                              {card.icon}
                            </span>
                            <div>
                              <span className="text-xs font-semibold text-ink font-display block leading-none">
                                {card.title}
                              </span>
                              <span className="text-[10px] text-ink-3 tracking-tight">
                                {card.category}
                              </span>
                            </div>
                          </div>

                          <span className="text-[10px] font-mono px-2 py-0.5 rounded-md border border-line bg-sunken text-ink-3 group-hover:text-ink transition-colors">
                            {card.tag}
                          </span>
                        </div>

                        <p className="text-xs text-ink-2 leading-relaxed line-clamp-2 mt-1">
                          &ldquo;{card.prompt}&rdquo;
                        </p>

                        <div className="mt-3 flex items-center justify-between pt-2 border-t border-line/60 text-[11px] text-ink-3">
                          <span className="group-hover:text-accent font-medium transition-colors">Launch mode</span>
                          <ArrowUpRight size={14} className="group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:text-accent transition-transform duration-200" />
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          ) : (
            <div className="py-6 sm:py-8 space-y-6">
              {messages.map((message, index) => (
                <MessageBubble
                  key={message.id}
                  message={message}
                  modelName={message.modelUsed || 'Model not recorded'}
                  modeName={message.modeUsed || selectedMode}
                  isStreaming={isGenerating && index === messages.length - 1}
                  isBusy={isGenerating && Boolean(message.approvalRequired)}
                  isNextRequest={request.number > 1 && message.approvalRequired?.actionId === request.id}
                  onApprovalDecision={onApprovalDecision}
                />
              ))}
              {isGenerating && (lastIsEmptyAssistant || messages[messages.length - 1]?.role === 'user') && (
                <div className="flex items-center gap-3 py-4 px-2" role="status" aria-live="polite">
                  <div className="h-6 w-6 rounded-lg border border-line bg-surface flex items-center justify-center">
                    <Sparkles size={13} className="text-accent animate-pulse" />
                  </div>
                  <div className="flex items-center gap-1.5">
                    <span className="text-xs font-mono font-medium text-ink">GPTCraft Engine</span>
                    <span className="text-xs text-ink-3">{selectedMode === 'agent' ? 'is planning Agent Studio execution…' : 'is formulating reasoning response…'}</span>
                  </div>
                </div>
              )}
              <div className="h-4 shrink-0" />
            </div>
          )}
        </div>
      </div>
      <p role="status" data-testid="approval-announcement" className="sr-only">
        {approval && announceApproval(approval, request.number)}
      </p>
      <div role="status" className="pointer-events-none absolute inset-x-0 bottom-2 z-10 flex justify-center">
        {cardOutOfView && (
          <button
            type="button"
            onClick={goToCard}
            className="pointer-events-auto inline-flex items-center gap-2 rounded-full bg-accent px-4 py-2 text-sm font-medium text-on-accent shadow-float transition-colors hover:bg-accent-hover"
          >
            <ShieldAlert size={15} aria-hidden />
            Approval needed
          </button>
        )}
      </div>
    </div>
  );
};
