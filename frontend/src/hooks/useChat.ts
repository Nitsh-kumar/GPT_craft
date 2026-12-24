import { useState, useCallback, useRef, useEffect } from 'react';
import { ApprovalAnswer, ApprovalRequiredEnvelope, CraftMode, Message, Model, ConversationResponse } from '../types';
import { markUnfinishedUnknown } from '../components/chat/actionList';
import {
  applyStored,
  keepOutcome,
  markStopped,
  messagesFromHistory,
  newestActions,
  type HistoryEntry,
  type StoredAction,
} from '../components/chat/actionOutcome';
import { lookUpApproval } from '../components/chat/approvalLookup';
import { mayBeRounded } from '../components/chat/exactNumbers';
import { chatService } from '../services/chatService';
import {
  appendMessageChunk,
  applyAgentSseEvent,
  markMessageComplete,
  markMessageInterrupted,
} from '../utils/chatReducers';

/** Numbers in a stream may have been rounded; the server can give them exactly. */
async function exactApproval(asked: ApprovalRequiredEnvelope | undefined, conversationId: string | null) {
  if (!asked || !conversationId || !mayBeRounded(asked.parameters)) return undefined;
  const found = await lookUpApproval(conversationId).catch(() => null);
  return found?.actionId === asked.actionId ? found : undefined;
}

const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Asks the server what became of the actions of the newest turn. An action may need a
 * moment to end after Stop, so this waits until none is running. Null: no answer.
 */
async function findOutcomes(
  conversationId: string,
  signal: AbortSignal,
  waitFor?: string
): Promise<StoredAction[] | null> {
  const startedAt = Date.now();
  let actions: StoredAction[] = [];
  while (!signal.aborted) {
    try {
      actions = newestActions(await chatService.getHistory(conversationId) as HistoryEntry[]);
    } catch {
      return null;
    }
    const waited = Date.now() - startedAt;
    const isRunning = actions.some((a) => a.status === 'running');
    // The decision itself may still be on its way to the server.
    const isMissing = waitFor !== undefined && !actions.some((a) => a.action_id === waitFor);
    if (!(isRunning && waited < 90_000) && !(isMissing && waited < 1_500)) break;
    await pause(waited < 3_000 ? 200 : 1_000);
  }
  return actions;
}

interface OpenDecision {
  actionId: string;
  messageId: string;
  conversationId: string;
  /** The server has begun to answer, so the decision was accepted. */
  accepted: boolean;
}

const withApproval = (msg: Message, approval?: ApprovalRequiredEnvelope): Message =>
  approval ? { ...msg, approvalRequired: approval } : msg;

export const useChat = () => {
  const [messages, setMessages] = useState<Message[]>([]);
  const [isGenerating, setIsGenerating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [models, setModels] = useState<Model[]>([]);
  const [selectedModel, setSelectedModel] = useState<string>('');
  const [selectedMode, setSelectedMode] = useState<CraftMode>('standard');
  const [conversations, setConversations] = useState<ConversationResponse[]>([]);
  const [currentConversationId, setCurrentConversationId] = useState<string | null>(null);
  
  const selectionRef = useRef(0);
  const currentIdRef = useRef(currentConversationId);
  currentIdRef.current = currentConversationId;
  const abortControllerRef = useRef<AbortController | null>(null);
  const watchRef = useRef<AbortController | null>(null);
  const decisionRef = useRef<OpenDecision | null>(null);
  const messagesRef = useRef<Message[]>(messages);
  messagesRef.current = messages;

  useEffect(() => {
    const fetchModels = async () => {
      try {
        const availableModels = await chatService.getModels();
        setModels(availableModels);
        if (availableModels.length > 0) {
          setSelectedModel(availableModels[0].id);
        }
      } catch (err) {
        setError('Unable to load available models. Please reload to retry.');
      }
    };
    fetchModels();
  }, []);

  const loadConversations = useCallback(async () => {
    try {
      const convs = await chatService.getConversations();
      setConversations(convs);
    } catch (err) {
      console.error('Failed to fetch conversations', err);
    }
  }, []);

  useEffect(() => {
    loadConversations();
  }, [loadConversations]);

  const selectConversation = useCallback(async (id: string | null) => {
    const selection = ++selectionRef.current;
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    watchRef.current?.abort();
    decisionRef.current = null;
    setError(null);
    setCurrentConversationId(id);
    setMessages([]);
    if (!id) {
      setIsGenerating(false);
      return;
    }
    setIsGenerating(true);
    try {
      const history = await chatService.getHistory(id);
      if (selectionRef.current !== selection) return;
      const mapped = messagesFromHistory(history as HistoryEntry[]);
      let checkFailed = false;
      try {
        const pending = await lookUpApproval(id);
        const last = mapped.at(-1);
        if (pending && last?.id.startsWith('actions-')) {
          mapped[mapped.length - 1] = { ...last, status: 'complete', approvalRequired: pending };
        } else if (pending) {
          mapped.push({
            id: 'approval-' + pending.actionId,
            role: 'assistant',
            content: '',
            mode: 'agent',
            timestamp: mapped.at(-1)?.timestamp ?? new Date().toISOString(),
            approvalRequired: pending,
          });
        }
      } catch (e) {
        console.warn('Failed to load pending approval', e);
        checkFailed = true;
      }
      if (selectionRef.current === selection) {
        setMessages(mapped);
        if (checkFailed) setError('Could not check whether an approval is waiting in this chat. Open it again to retry.');
        const last = mapped.at(-1);
        if (last && newestActions(history as HistoryEntry[]).some((a) => a.status === 'running')) {
          const watch = new AbortController();
          watchRef.current = watch;
          void findOutcomes(id, watch.signal).then((found) => {
            if (watch.signal.aborted || !found) return;
            setMessages((prev) => prev.map((msg) => (msg.id === last.id ? applyStored(msg, found) : msg)));
          });
        }
      }
    } catch (err) {
      console.error('Failed to load history', err);
      if (selectionRef.current === selection) {
        setCurrentConversationId(null);
        setError('Failed to load conversation history');
      }
    } finally {
      if (selectionRef.current === selection) setIsGenerating(false);
    }
  }, []);

  const deleteConversation = useCallback(async (id: string) => {
    try {
      await chatService.deleteConversation(id);
      setConversations((prev) => prev.filter((c) => c.id.toString() !== id));
      if (currentIdRef.current === id) {
        await selectConversation(null);
      }
    } catch (err: any) {
      setError(err.message || 'Failed to delete conversation');
    }
  }, [selectConversation]);

  const sendMessage = useCallback(async (content: string, modeOverride?: CraftMode) => {
    if (!content.trim() || !selectedModel || isGenerating || abortControllerRef.current) return;

    const activeMode = modeOverride ?? selectedMode;

    const newUserMessage: Message = {
      id: Date.now().toString(),
      role: 'user',
      content,
      timestamp: new Date().toISOString(),
      mode: activeMode,
    };

    setMessages((prev) => [...prev, newUserMessage]);
    setIsGenerating(true);
    setError(null);

    const assistantMessageId = (Date.now() + 1).toString();
    const newAssistantMessage: Message = {
      id: assistantMessageId,
      role: 'assistant',
      content: '',
      status: 'streaming',
      modelUsed: selectedModel,
      modeUsed: activeMode,
      timestamp: new Date().toISOString(),
      mode: activeMode,
      thoughts: [],
      actions: [],
    };

    setMessages((prev) => [...prev, newAssistantMessage]);

    const controller = new AbortController();
    abortControllerRef.current = controller;

    try {
      const history = [...messages, newUserMessage];
      let asked: ApprovalRequiredEnvelope | undefined;

      const result = await chatService.streamMessage(
        currentConversationId,
        selectedModel,
        history,
        (chunk) => {
          if (controller.signal.aborted) return;
          setMessages((prev) =>
            prev.map((msg) => (msg.id === assistantMessageId ? appendMessageChunk(msg, chunk) : msg))
          );
        },
        controller.signal,
        activeMode,
        (event) => {
          if (controller.signal.aborted) return;
          if (event.type === 'approval_required') asked = event;
          setMessages((prev) =>
            prev.map((msg) => (msg.id === assistantMessageId ? keepOutcome(applyAgentSseEvent(msg, event), event) : msg))
          );
        },
        (event) => {
          if (controller.signal.aborted) return;
          setCurrentConversationId(String(event.conversation_id));
          loadConversations();
        }
      );

      if (controller.signal.aborted) return;
      const exact = await exactApproval(asked, result.conversationId || currentConversationId);
      if (controller.signal.aborted) return;
      setMessages((prev) =>
        prev.map((msg) => {
          if (msg.id === assistantMessageId) return withApproval(markMessageComplete(msg, result), exact);
          // The server withdraws an open approval when a new message is accepted.
          return msg.approvalRequired ? { ...msg, approvalRequired: undefined } : msg;
        })
      );
      if (!currentConversationId && result.conversationId) {
        setCurrentConversationId(result.conversationId);
        loadConversations();
      }
      
    } catch (err: unknown) {
      setMessages((prev) =>
        prev.map((msg) => (msg.id === assistantMessageId ? markUnfinishedUnknown(markMessageInterrupted(msg)) : msg))
      );
      if (err instanceof Error && err.name === 'AbortError') {
        console.log('Stream aborted by user');
      } else {
        setError(err instanceof Error ? err.message : 'Generation failed.');
      }
    } finally {
      if (abortControllerRef.current === controller) {
        setIsGenerating(false);
        abortControllerRef.current = null;
      }
    }
  }, [messages, selectedModel, selectedMode, currentConversationId, loadConversations, isGenerating]);

  /** After Stop: show what became of the action, which may have finished in the meantime. */
  const settleDecision = useCallback(async (decision: OpenDecision, signal: AbortSignal) => {
    const { actionId, conversationId, messageId } = decision;
    const update = (change: (msg: Message) => Message) =>
      setMessages((prev) => prev.map((msg) => (msg.id === messageId ? change(msg) : msg)));
    const found = await findOutcomes(conversationId, signal, decision.accepted ? undefined : actionId);
    let checkFailed = found === null;
    const open = await lookUpApproval(conversationId).catch(() => {
      checkFailed = true;
      return null;
    });
    if (signal.aborted) return;
    const isDecided = decision.accepted || Boolean(found?.some((a) => a.action_id === actionId));
    update((msg) => {
      // Still open here: the decision was not received so far, but it may yet arrive.
      const kept = !isDecided && (open?.actionId === actionId || (checkFailed && msg.approvalRequired))
        ? { ...(open ?? msg.approvalRequired!), answerUnknown: true } : undefined;
      const newer = open && open.actionId !== actionId ? open : undefined;
      return markUnfinishedUnknown({ ...applyStored(msg, found ?? []), status: 'interrupted', approvalRequired: newer ?? kept });
    });
    if (checkFailed) setError('Could not check what the stopped action did. Open the chat again to see it.');
  }, []);

  const stopGeneration = useCallback(() => {
    const stopped = abortControllerRef.current;
    if (!stopped) return;
    const decision = decisionRef.current;
    decisionRef.current = null;
    if (!decision) {
      const last = messagesRef.current.at(-1);
      setMessages((prev) => prev.map((msg) => (msg.id === last?.id && msg.role === 'assistant' ? markStopped(msg) : msg)));
      abortControllerRef.current = null;
      stopped.abort();
      setIsGenerating(false);
      return;
    }
    const check = new AbortController();
    abortControllerRef.current = check;
    stopped.abort();
    // The answer was sent, so this is no longer a request that waits for one.
    setMessages((prev) => prev.map((msg) => (msg.approvalRequired?.actionId === decision.actionId
      ? { ...msg, approvalRequired: { ...msg.approvalRequired, answerUnknown: true } } : msg)));
    void settleDecision(decision, check.signal).finally(() => {
      if (abortControllerRef.current !== check) return;
      abortControllerRef.current = null;
      setIsGenerating(false);
    });
  }, [settleDecision]);

  /** After a lost answer: is the request still open? */
  const checkApproval = useCallback(async (actionId: string) => {
    if (abortControllerRef.current) return;
    const controller = new AbortController();
    abortControllerRef.current = controller;
    setIsGenerating(true);
    try {
      if (!currentConversationId) throw new Error('This chat has no number yet.');
      const open = await lookUpApproval(currentConversationId);
      const found = open ? null : await findOutcomes(currentConversationId, controller.signal);
      if (controller.signal.aborted) return;
      const isKnown = found?.some((a) => a.action_id === actionId);
      setMessages((prev) =>
        prev.map((msg) => {
          if (msg.approvalRequired?.actionId !== actionId) return msg;
          return markUnfinishedUnknown({ ...applyStored(msg, found ?? []), approvalRequired: open ?? undefined });
        })
      );
      setError(open || isKnown ? null : 'The request is no longer open, and its result is unknown. Open the chat again to see what happened.');
    } catch (err) {
      if (controller.signal.aborted) return;
      console.warn('Failed to check approval', err);
      setError('Could not check the request. Try again, or open the chat again from the list.');
    } finally {
      if (abortControllerRef.current === controller) {
        setIsGenerating(false);
        abortControllerRef.current = null;
      }
    }
  }, [currentConversationId]);

  const handleApprovalDecision = useCallback(
    async (
      actionId: string,
      decision: ApprovalAnswer,
      modifiedParams?: Record<string, unknown>,
      feedback?: string
    ) => {
      if (decision === 'check') return checkApproval(actionId);
      if (abortControllerRef.current) return;

      const targetMessage = messagesRef.current.find(
        (msg) => msg.approvalRequired?.actionId === actionId
      );
      const targetMessageId = targetMessage?.id ?? null;
      const pendingApproval = targetMessage?.approvalRequired;

      setIsGenerating(true);
      setError(null);
      const controller = new AbortController();
      abortControllerRef.current = controller;
      let streamStarted = false;
      const open: OpenDecision | null = targetMessageId && currentConversationId
        ? { actionId, messageId: targetMessageId, conversationId: currentConversationId, accepted: false } : null;
      decisionRef.current = open;
      let asked: ApprovalRequiredEnvelope | undefined;

      try {
        const result = await chatService.submitApproval(
          actionId,
          decision,
          modifiedParams,
          feedback,
          (chunk) => {
            if (controller.signal.aborted || !targetMessageId) return;
            setMessages((prev) =>
              prev.map((msg) => (msg.id === targetMessageId ? appendMessageChunk(msg, chunk) : msg))
            );
          },
          (event) => {
            if (controller.signal.aborted || !targetMessageId) return;
            if (event.type === 'approval_required') asked = event;
            const defaultActionTier =
              pendingApproval && 'actionId' in event && event.actionId === pendingApproval.actionId
                ? pendingApproval.tier
                : 1;
            setMessages((prev) =>
              prev.map((msg) =>
                msg.id === targetMessageId
                  ? keepOutcome(applyAgentSseEvent(msg, event, { defaultActionTier }), event)
                  : msg
              )
            );
          },
          controller.signal,
          () => {
            if (controller.signal.aborted) return;
            streamStarted = true;
            if (open) open.accepted = true;
            if (!targetMessageId) return;
            setMessages((prev) =>
              prev.map((msg) =>
                msg.id === targetMessageId
                  ? { ...msg, approvalRequired: undefined, status: 'streaming' }
                  : msg
              )
            );
          }
        );

        const exact = await exactApproval(asked, result.conversationId || currentConversationId);
        if (controller.signal.aborted || !targetMessageId) return;
        setMessages((prev) =>
          prev.map((msg) => (msg.id === targetMessageId ? withApproval(markMessageComplete(msg, result), exact) : msg))
        );
      } catch (err: unknown) {
        if (controller.signal.aborted) return;
        // The server keeps what the action did, also when the connection or the reply failed.
        const found = currentConversationId ? await findOutcomes(currentConversationId, controller.signal) : null;
        if (controller.signal.aborted) return;
        // After the stream has started, only a different, newer request can be open.
        let pending: ApprovalRequiredEnvelope | null = null;
        let checkFailed = !currentConversationId;
        if (currentConversationId && pendingApproval) {
          try {
            pending = await lookUpApproval(currentConversationId);
          } catch {
            checkFailed = true;
          }
        }
        if (controller.signal.aborted) return;
        if (targetMessageId) {
          setMessages((prev) =>
            prev.map((msg) => {
              if (msg.id !== targetMessageId) return msg;
              const newer = [pending, msg.approvalRequired].find((a) => a && a.actionId !== actionId);
              // Without an answer from the server the request may still be open, so it stays.
              const unknown = checkFailed && pendingApproval ? { ...pendingApproval, answerUnknown: true } : undefined;
              const stillOpen = newer ?? unknown ?? (!streamStarted && pending ? pending : undefined);
              return markUnfinishedUnknown(
                markMessageInterrupted({ ...applyStored(msg, found ?? []), approvalRequired: stillOpen })
              );
            })
          );
        }
        if (err instanceof Error && err.name === 'AbortError') {
          console.log('Approval stream aborted');
        } else {
          setError(err instanceof Error ? err.message : 'Error executing approval decision');
        }
      } finally {
        if (abortControllerRef.current === controller) {
          setIsGenerating(false);
          abortControllerRef.current = null;
          decisionRef.current = null;
        }
      }
    },
    [currentConversationId, checkApproval]
  );

  const clearChat = useCallback(() => {
    ++selectionRef.current;
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    watchRef.current?.abort();
    decisionRef.current = null;
    setMessages([]);
    setError(null);
    setCurrentConversationId(null);
    setIsGenerating(false);
  }, []);

  useEffect(() => () => { abortControllerRef.current?.abort(); watchRef.current?.abort(); }, []);

  return {
    messages,
    isGenerating,
    isStreaming: isGenerating,
    error,
    models,
    selectedModel,
    selectedMode,
    conversations,
    currentConversationId,
    setSelectedModel,
    setSelectedMode,
    sendMessage,
    handleApprovalDecision,
    stopGeneration,
    clearChat,
    selectConversation,
    deleteConversation,
  };
};
