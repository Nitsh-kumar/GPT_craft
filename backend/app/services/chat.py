"""Conversation admission, generation, HITL approval resumption, and durable usage settlement."""
import asyncio
import json
import logging
import re
from contextlib import aclosing
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Optional
from uuid import uuid4

import anyio
from fastapi import HTTPException
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, ToolMessage
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.types import Command, Interrupt
from starlette.concurrency import run_in_threadpool

from app.ai.graph.agent import MAX_CONTEXT_MESSAGES, agent
from app.ai.graph.history import (
    NOT_RUN, STORED_ID, provider_messages, stored_message, tool_note, unanswered_calls, without_repeats,
)
from app.ai.llm import CRAFT_MODES, resolve_model
from app.ai.provider_stream import ReplyBrokeOff
from app.ai.tools import get_tool_tier, truncate_tool_output
from app.ai.tools.outcomes import UNKNOWN, action_outcome
from app.core.config import get_settings
from app.db.crud_chat import RETIRED_BY_UPGRADE, ChatCRUD, lock_conversation
from app.db.crud_token import AssistantReply, TokenUsageCRUD
from app.db.session import SessionLocal
from app.schemas.chat import ActionResponse, MessageResponse
from app.services.actions import ApprovedAction, action_status, explain_decided
from app.services.memory import MemoryService

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PreparedChat:
    conversation_id: int
    thread_id: str
    reservation_id: str
    user_id: int
    user_message: str
    messages: list
    user_instructions: str
    relevant_memories: list[str]
    model: str
    mode: str
    tier: str
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    begun: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(frozen=True)
class PreparedApproval:
    conversation_id: int
    thread_id: str
    reservation_id: str
    user_id: int
    action_id: str
    tool_name: str
    decision: str
    interrupt_id: str
    resume_payload: dict
    model: str
    tier: str
    action: ApprovedAction
    cancel: asyncio.Event
    stored_messages: list = field(default_factory=list)
    begun: asyncio.Event = field(default_factory=asyncio.Event)


def _message_bound_bytes(msg) -> int:
    total = len(str(getattr(msg, "content", "")).encode("utf-8")) + 64
    tool_calls = getattr(msg, "tool_calls", None)
    if tool_calls:
        total += len(json.dumps(tool_calls, default=str).encode("utf-8"))
    return total


def prompt_bound(messages, mode, user_instructions="", relevant_memories=None):
    # Byte-level upper bound with generous per-message framing overhead. Reserve
    # all history + system instructions + personalization + maximum output.
    extra = len((user_instructions or "").encode("utf-8")) + sum(
        len(str(m).encode("utf-8")) for m in (relevant_memories or [])
    )
    return (
        len(CRAFT_MODES[mode].encode("utf-8"))
        + extra
        + 64
        + sum(_message_bound_bytes(m) for m in messages)
        + get_settings().max_output_tokens
    )


def _current_interrupt(state) -> Optional[Interrupt]:
    """Return the action the conversation's latest checkpoint is waiting on."""
    for task in state.tasks:
        for intr in task.interrupts:
            if isinstance(intr.value, dict):
                return intr
    return None


def _persist_approval(
    conversation_id: int,
    thread_id: str,
    user_id: int,
    interrupt_item: dict,
    model_used: Optional[str] = None,
    tool_call_id: Optional[str] = None,
) -> dict:
    action_id = interrupt_item.get("actionId") or f"act_{uuid4().hex[:8]}"
    tool_name = interrupt_item.get("tool") or "edit_workspace_file"
    tier = interrupt_item.get("tier", 2)
    parameters = interrupt_item.get("parameters", {})
    rationale = interrupt_item.get("rationale", "")
    diff = interrupt_item.get("diff", "")

    with SessionLocal() as db:
        ChatCRUD.create_approval(
            db=db,
            action_id=action_id,
            conversation_id=conversation_id,
            thread_id=thread_id,
            user_id=user_id,
            tool_name=tool_name,
            tier=tier,
            parameters=parameters,
            rationale=rationale,
            diff=diff,
            model_used=model_used,
            tool_call_id=tool_call_id,
        )

    return {
        "actionId": action_id,
        "tool": tool_name,
        "toolName": tool_name,
        "tier": tier,
        "parameters": parameters,
        "rationale": rationale,
        "diff": diff,
    }


def _thread_id(conversation) -> str:
    if not conversation.thread_id:
        # Never guess: conversations sharing a key would share their saved state.
        logger.error("Conversation has no thread_id. Run python -m app.db.migrate")
        raise HTTPException(503, "This conversation is not available until the database is upgraded.")
    return conversation.thread_id


def _saved_messages(thread_id: str) -> tuple[list, dict]:
    """Return what the next turn continues from, and tool results that are not part of it yet.

    A reply that ends between two steps leaves the results of its last step beside the
    saved state. The graph shows them when asked, but drops them when the next turn begins.
    """
    config = {"configurable": {"thread_id": thread_id}}
    checkpoint = agent.checkpointer.get_tuple(config)
    if checkpoint is None:
        return [], {}
    saved = list(checkpoint.checkpoint["channel_values"].get("messages") or [])
    shown = agent.get_state(config).values.get("messages") or []
    return saved, {m.tool_call_id: m for m in shown[len(saved):] if isinstance(m, ToolMessage)}


def _note_for(call: dict, approval) -> ToolMessage:
    """Tell the model what is known about a call whose result never reached the saved state."""
    if approval is None or approval.tool_call_id not in (None, call["id"]):
        return tool_note(call, UNKNOWN)
    if approval.status in ("pending", "superseded"):
        return tool_note(call, NOT_RUN)
    status = action_status(approval)
    if status == "rejected":
        return tool_note(call, f"Action rejected by user. Feedback: {approval.user_feedback or 'none'}")
    if status == "running" or not approval.result:
        return tool_note(call, UNKNOWN)
    return tool_note(call, approval.result, status="success" if status == "completed" else "error")


def _persist_memories(user_id: int, message: str, conversation_id: int, thread_id: str) -> None:
    if not message:
        return
    with SessionLocal() as db:
        if not lock_conversation(db, conversation_id, user_id, thread_id):
            return  # Deleted while the reply was running.
        MemoryService.persist_extracted_memories(
            db=db,
            user_id=user_id,
            message=message,
            conversation_id=conversation_id,
        )


class ChatService:
    @staticmethod
    def _load_personalization(db, user_id: int, query: str) -> tuple[str, list]:
        prefs = MemoryService.get_preferences(db, user_id)
        user_instructions = MemoryService.format_user_instructions(prefs)
        relevant_memories = (
            MemoryService.get_relevant_memories(db, user_id, query, limit=5)
            if prefs.memory_enabled and query
            else []
        )
        return user_instructions, relevant_memories

    @staticmethod
    def history(db, conversation_id: int) -> list[MessageResponse]:
        """Stored messages, with the decided actions on the user message that led to them."""
        actions: dict[int, list[ActionResponse]] = {}
        for row in ChatCRUD.get_decided_actions(db, conversation_id):
            output = row.result
            if row.status == "reject":
                output = f"Action rejected by user. Feedback: {row.user_feedback or 'none'}"
            actions.setdefault(row.message_id, []).append(ActionResponse(
                action_id=row.id,
                tool_call_id=row.tool_call_id,
                tool=row.tool_name,
                tier=row.tier,
                parameters=json.loads(row.run_parameters or row.parameters),
                status=action_status(row),
                output=output,
            ))
        messages = []
        for row in ChatCRUD.get_messages_for_conversation(db, conversation_id):
            message = MessageResponse.model_validate(row)
            message.actions = actions.get(row.id, [])
            messages.append(message)
        return messages

    @staticmethod
    def prepare(
        message,
        conversation_id,
        user_id,
        user_tier,
        db,
        model_id=None,
        mode="standard",
        request_id=None,
    ):
        model = resolve_model(user_tier, model_id)
        mode = (mode or "standard").lower()
        if mode not in CRAFT_MODES:
            raise HTTPException(422, "Unknown Craft Mode")
        stored, saved, unsaved, thread_id = [], [], {}, None
        if conversation_id is not None:
            conversation = ChatCRUD.get_conversation(db, conversation_id)
            if not conversation or conversation.user_id != user_id:
                raise HTTPException(404, "Conversation not found")
            thread_id = _thread_id(conversation)
            stored = [SimpleNamespace(id=m.id, role=m.role, content=m.content)
                      for m in ChatCRUD.get_messages_for_conversation(db, conversation_id)]
            saved, unsaved = _saved_messages(thread_id)
        clean = without_repeats(saved, stored)
        # The saved state already holds the conversation, so only what it lacks is added.
        known = {m.id for m in clean}
        added = [m for m in map(stored_message, stored)
                 if not clean or (m.type == "human" and m.id not in known)]
        open_calls = unanswered_calls(clean)

        user_instructions, relevant_memories = ChatService._load_personalization(
            db, user_id, message
        )

        # Answer the calls the conversation stopped on, before anything else is added.
        approval = ChatCRUD.get_newest_approval(db, conversation_id) if open_calls else None
        notes = [unsaved.get(call["id"]) or _note_for(call, approval) for call in open_calls]
        window = provider_messages([*clean, *notes, *added, HumanMessage(content=message)], MAX_CONTEXT_MESSAGES)
        reservation = TokenUsageCRUD.reserve(
            db,
            user_id,
            user_tier,
            prompt_bound(window, mode, user_instructions, relevant_memories),
            request_id or str(uuid4()),
        )
        try:
            turn = ChatCRUD.start_turn(db, user_id, message, conversation_id, thread_id)
            if turn is None:
                raise HTTPException(404, "Conversation not found")
        except Exception:
            db.rollback()
            TokenUsageCRUD.finish(db, reservation, outcome="failed", tokens_used=0)
            raise
        conversation_id, thread_id, card_retired, message_id = turn
        if card_retired and len(open_calls) == 1:
            notes = [tool_note(open_calls[0], NOT_RUN)]
        replaced = [] if clean is saved else [RemoveMessage(id=REMOVE_ALL_MESSAGES), *clean]
        question = HumanMessage(content=message, id=f"{STORED_ID}{message_id}")
        return PreparedChat(
            conversation_id=conversation_id,
            thread_id=thread_id,
            reservation_id=reservation,
            user_id=user_id,
            user_message=message,
            messages=[*replaced, *notes, *added, question],
            user_instructions=user_instructions,
            relevant_memories=relevant_memories,
            model=model,
            mode=mode,
            tier=user_tier,
        )

    @staticmethod
    def prepare_approval(
        db,
        user_id: int,
        user_tier: str,
        action_id: str,
        decision: str,
        modified_params: Optional[dict] = None,
        feedback: Optional[str] = None,
    ) -> PreparedApproval:
        approval = ChatCRUD.get_approval_by_id(db, action_id, user_id=user_id)
        if not approval:
            raise HTTPException(404, "Approval request not found or unauthorized.")
        if approval.status == RETIRED_BY_UPGRADE:
            raise HTTPException(409, "The app was updated while this approval was open. The action was not run. "
                                     "Please ask for it again.")
        if approval.status != "pending":
            raise HTTPException(409, explain_decided(approval))
        # Read now: the rows may be deleted while the decision is being prepared.
        conversation_id, tool_name, model_used = approval.conversation_id, approval.tool_name, approval.model_used
        conversation = ChatCRUD.get_conversation(db, conversation_id)
        if conversation is None or conversation.user_id != user_id:
            raise HTTPException(404, "Approval request not found or unauthorized.")
        thread_id = _thread_id(conversation)

        state = agent.get_state({"configurable": {"thread_id": thread_id}})
        current = _current_interrupt(state)
        if current is None or current.value.get("actionId") != action_id:
            ChatCRUD.claim_approval(db, action_id, "superseded")
            db.commit()
            raise HTTPException(409, "This approval request was already used or is no longer current.")
        model = resolve_model(user_tier, model_used)
        state_values = getattr(state, "values", None) or {}
        stored = [SimpleNamespace(id=m.id, role=m.role, content=m.content)
                  for m in ChatCRUD.get_messages_for_conversation(db, conversation_id)]
        saved = list(state_values.get("messages") or [])
        messages = without_repeats(saved, stored) or [stored_message(m) for m in stored]

        user_instructions = state_values.get("user_instructions")
        relevant_memories = state_values.get("relevant_memories")
        if user_instructions is None and relevant_memories is None:
            last_user = next(
                (str(m.content) for m in reversed(messages) if isinstance(m, HumanMessage)),
                "",
            )
            user_instructions, relevant_memories = ChatService._load_personalization(
                db, user_id, last_user
            )

        resume_extra = len((feedback or "").encode("utf-8")) + (
            len(json.dumps(modified_params, default=str).encode("utf-8")) if modified_params else 0
        )
        bound = prompt_bound(
            provider_messages(messages, MAX_CONTEXT_MESSAGES),
            "agent",
            user_instructions or "",
            relevant_memories or [],
        ) + resume_extra
        # One transaction: reserve() commits the claim with the reservation, or rolls
        # both back so the card stays open when the quota does not allow it.
        try:
            changed = {**current.value.get("parameters", {}), **(modified_params or {})}
            if not ChatCRUD.claim_approval(
                    db, action_id, decision, feedback, changed if decision == "modify" else None):
                raise HTTPException(409, "This approval request was already used or is no longer current.")
            reservation = TokenUsageCRUD.reserve(db, user_id, user_tier, bound, str(uuid4()))
        except Exception:
            db.rollback()
            raise

        resume_payload = {
            "decision": decision,
            "modifiedParams": modified_params or {},
            "feedback": feedback or "",
            # What the card was based on, so the tool can detect a later change.
            "shownFile": current.value.get("shownFile"),
        }
        cancel = asyncio.Event()
        return PreparedApproval(
            conversation_id=conversation_id,
            thread_id=thread_id,
            reservation_id=reservation,
            user_id=user_id,
            action_id=action_id,
            tool_name=tool_name,
            decision=decision,
            interrupt_id=current.id,
            resume_payload=resume_payload,
            model=model,
            tier=user_tier,
            action=ApprovedAction(action_id, cancel),
            cancel=cancel,
            stored_messages=[] if messages is saved else stored,
        )

    @staticmethod
    async def close(prepared) -> None:
        """Settle a request whose answer never began, for example because the user had left."""
        if prepared.begun.is_set():
            return
        prepared.begun.set()
        if isinstance(prepared, PreparedApproval):
            await prepared.action.wait()
        await run_in_threadpool(ChatService._settle, prepared, "failed", 0)

    @staticmethod
    def _settle(prepared, outcome, tokens_used=None, text=None):
        with SessionLocal() as db:
            result = TokenUsageCRUD.finish(
                db,
                prepared.reservation_id,
                outcome=outcome,
                tokens_used=tokens_used,
                assistant=AssistantReply(
                    prepared.conversation_id,
                    prepared.thread_id,
                    text,
                    prepared.model,
                    getattr(prepared, "mode", "agent"),
                )
                if outcome == "succeeded" and text is not None
                else None,
            )
            ChatCRUD.purge_if_deleted(db, prepared.thread_id)
            return result

    @staticmethod
    async def _run_graph_stream(
        *,
        prepared,
        graph_input,
        config: dict,
        is_agent_mode: bool,
        approval_fallback: Optional[dict] = None,
    ):
        text = ""
        usage_by_step: dict[object, int | None] = {}
        total_usage = None
        settled = False
        emitted_tool_call_ids: set[str] = set()
        step_count = 0
        last_tool_output = ""
        approval_result_emitted = False
        mode = getattr(prepared, "mode", "agent")
        action = getattr(prepared, "action", None)
        prepared.begun.set()

        def action_result(message, action_id=None, tool=None):
            output = truncate_tool_output(str(message.content))
            exit_match = re.match(r"Exit code: (-?\d+)", output) if message.name == "run_terminal_command" else None
            return {
                "_sse_event": "action_result",
                "actionId": action_id or message.tool_call_id,
                "tool": tool or message.name or "workspace_tool",
                "toolCallId": message.tool_call_id,
                "status": action_outcome(message),
                **({"exitCode": int(exit_match[1])} if exit_match else {}),
                "output": output,
            }

        try:
            if is_agent_mode and approval_fallback is None:
                yield {
                    "_sse_event": "thought",
                    "thought": f"Analyzing goal in Agent Studio mode ({prepared.model})...",
                }
            elif not is_agent_mode:
                yield {
                    "type": "start",
                    "conversation_id": prepared.conversation_id,
                    "request_id": prepared.reservation_id,
                    "model_used": prepared.model,
                    "mode_used": mode,
                }

            async with asyncio.timeout(get_settings().generation_timeout_seconds):
                async with aclosing(
                    agent.astream(graph_input, config=config, stream_mode="messages")
                ) as chunks:
                    async for item in chunks:
                        msg_obj = item[0] if isinstance(item, tuple) else item

                        if isinstance(msg_obj, AIMessage):
                            # One cumulative report per graph model invocation. A tool
                            # round trip starts a new step even if the model is unchanged.
                            meta = item[1] if isinstance(item, tuple) else {}
                            step = meta.get("langgraph_step", msg_obj.id)
                            usage = msg_obj.usage_metadata or {}
                            reported = usage.get("total_tokens")
                            if reported is None:
                                reported = (msg_obj.response_metadata.get("token_usage") or {}).get("total_tokens")
                            usage_by_step.setdefault(step, None)
                            if reported is not None:
                                usage_by_step[step] = int(reported)
                            total_usage = (
                                None if None in usage_by_step.values()
                                else sum(n for n in usage_by_step.values() if n is not None)
                            )

                        tool_calls = getattr(msg_obj, "tool_calls", None)
                        if is_agent_mode and tool_calls:
                            if getattr(msg_obj, "content", None) and isinstance(msg_obj, AIMessage):
                                yield {"_sse_event": "thought", "thought": str(msg_obj.content)}
                            for tc in tool_calls:
                                tc_id = tc.get("id") or f"act_{step_count + 1}"
                                tc_name = tc.get("name") or ""
                                if tc_name and tc_id not in emitted_tool_call_ids:
                                    emitted_tool_call_ids.add(tc_id)
                                    step_count += 1
                                    yield {
                                        "_sse_event": "action_call",
                                        "actionId": tc_id,
                                        "tool": tc_name,
                                        "args": tc.get("args", {}),
                                        "tier": get_tool_tier(tc_name),
                                    }
                            continue

                        if isinstance(msg_obj, ToolMessage):
                            if is_agent_mode:
                                last_tool_output = truncate_tool_output(str(msg_obj.content))
                                if (
                                    approval_fallback
                                    and not approval_result_emitted
                                    and msg_obj.tool_call_id not in emitted_tool_call_ids
                                ):
                                    approval_result_emitted = True
                                    yield action_result(
                                        msg_obj, approval_fallback["actionId"], approval_fallback["toolName"])
                                else:
                                    yield action_result(msg_obj)
                            continue

                        content = getattr(msg_obj, "content", "")
                        if isinstance(content, str) and content:
                            text += content
                            if is_agent_mode:
                                yield {"_sse_event": "token", "token": content}
                            else:
                                yield {"type": "chunk", "content": content}

            if is_agent_mode:
                state = await run_in_threadpool(agent.get_state, config)
                current = _current_interrupt(state)
                if current:
                    waiting = unanswered_calls(state.values.get("messages") or [])
                    approval_payload = await run_in_threadpool(
                        _persist_approval,
                        prepared.conversation_id,
                        prepared.thread_id,
                        prepared.user_id,
                        current.value,
                        prepared.model,
                        waiting[0]["id"] if waiting else None,
                    )
                    result = await run_in_threadpool(
                        ChatService._settle,
                        prepared,
                        "succeeded",
                        total_usage,
                        None,
                    )
                    if result is None:
                        raise RuntimeError("Reservation already settled or expired")
                    settled = True
                    charged, remaining = result
                    yield {"_sse_event": "approval_required", **approval_payload}
                    yield {
                        "_sse_event": "done",
                        "status": "interrupted",
                        "actionId": approval_payload["actionId"],
                        "totalSteps": max(1, step_count),
                        "conversationId": prepared.conversation_id,
                        "tokensUsed": charged,
                        "usage_estimated": total_usage is None,
                        "tokensRemaining": remaining,
                        "modelUsed": prepared.model,
                        "modeUsed": mode,
                    }
                    return

                if not text.strip() and approval_fallback:
                    text = f"Action '{approval_fallback['toolName']}' {approval_fallback['decision']}ed: {last_tool_output}"
                    yield {"_sse_event": "token", "token": text}

            if not text:
                raise RuntimeError("Provider returned no assistant text")

            result = await run_in_threadpool(
                ChatService._settle, prepared, "succeeded", total_usage, text
            )
            if result is None:
                raise RuntimeError("Reservation already settled or expired")
            settled = True
            charged, remaining = result

            user_message = getattr(prepared, "user_message", "")
            if user_message:
                await run_in_threadpool(
                    _persist_memories, prepared.user_id, user_message, prepared.conversation_id, prepared.thread_id
                )

            if is_agent_mode:
                yield {
                    "_sse_event": "done",
                    "status": "completed",
                    "totalSteps": max(1, step_count + 1),
                    "conversationId": prepared.conversation_id,
                    "tokensUsed": charged,
                    "tokensRemaining": remaining,
                    "modelUsed": prepared.model,
                    "modeUsed": mode,
                    "usage_estimated": total_usage is None,
                }
            else:
                yield {
                    "type": "done",
                    "conversation_id": prepared.conversation_id,
                    "tokens_used": charged,
                    "tokens_remaining": remaining,
                    "model_used": prepared.model,
                    "mode_used": mode,
                    "usage_estimated": total_usage is None,
                }
        except (asyncio.CancelledError, GeneratorExit):
            raise
        except Exception as exc:
            # Never expose provider exceptions, request headers, keys, or stack traces.
            logger.warning("Generation failed (%s)", type(exc).__name__)
            configured_error = isinstance(exc, HTTPException) and exc.status_code == 503
            if configured_error:
                error_msg = "AI provider is not configured. Please try again later."
            elif isinstance(exc, ReplyBrokeOff):
                error_msg = "The reply broke off before it was complete. Please try again."
            elif isinstance(exc, TimeoutError):
                error_msg = "The reply took too long and was stopped."
            else:
                error_msg = "AI generation failed. Please try again."
            if action and action.taken and not approval_result_emitted:
                await action.wait()
                if action.message is not None:
                    yield action_result(action.message, action.action_id, prepared.tool_name)
            error_status = 503 if configured_error else 502
            if is_agent_mode:
                yield {
                    "_sse_event": "error",
                    "status": error_status,
                    "error": error_msg,
                    "conversationId": prepared.conversation_id,
                }
            else:
                yield {
                    "type": "error",
                    "status": error_status,
                    "error": error_msg,
                    "conversation_id": prepared.conversation_id,
                }
        finally:
            prepared.cancel.set()
            if not settled:
                # ASGI disconnects cancel the surrounding task group. Shield only
                # bounded durable settlement; never shield the upstream generation.
                with anyio.CancelScope(shield=True):
                    if action:
                        await action.wait()
                    await run_in_threadpool(
                        ChatService._settle,
                        prepared,
                        "cancelled" if text else "failed",
                        total_usage if total_usage is not None else (None if text else 0),
                    )

    @staticmethod
    async def events(prepared: PreparedChat):
        config = {
            "configurable": {
                "user_id": prepared.user_id,
                "user_tier": prepared.tier,
                "model_id": prepared.model,
                "mode": prepared.mode,
                "thread_id": prepared.thread_id,
                "cancel_event": prepared.cancel,
            }
        }
        input_state = {
            "messages": prepared.messages,
            "user_instructions": prepared.user_instructions,
            "relevant_memories": prepared.relevant_memories,
        }
        async with aclosing(
            ChatService._run_graph_stream(
                prepared=prepared,
                graph_input=input_state,
                config=config,
                is_agent_mode=(prepared.mode == "agent"),
            )
        ) as stream:
            async for event in stream:
                yield event

    @staticmethod
    async def approval_events(prepared: PreparedApproval):
        config = {
            "configurable": {
                "thread_id": prepared.thread_id,
                "user_id": prepared.user_id,
                "user_tier": prepared.tier,
                "model_id": prepared.model,
                "mode": "agent",
                "cancel_event": prepared.cancel,
                "approved_action": prepared.action,
                "stored_messages": prepared.stored_messages,
            }
        }
        async with aclosing(
            ChatService._run_graph_stream(
                prepared=prepared,
                # Addressed by id: if the conversation has since stopped on another
                # action, this decision does not apply to it.
                graph_input=Command(resume={prepared.interrupt_id: prepared.resume_payload}),
                config=config,
                is_agent_mode=True,
                approval_fallback={
                    "actionId": prepared.action_id,
                    "toolName": prepared.tool_name,
                    "decision": prepared.decision,
                },
            )
        ) as stream:
            async for event in stream:
                yield event