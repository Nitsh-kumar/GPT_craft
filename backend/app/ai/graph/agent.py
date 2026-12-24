"""Async graph: native model chunks propagate through stream_mode='messages' with HITL tools."""
import asyncio
import json
import uuid
from typing import List, Optional
import httpx
from langgraph.graph import StateGraph, END
from langgraph.prebuilt import ToolNode, tools_condition
from langchain_core.messages import BaseMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.utils.function_calling import convert_to_openai_tool
from app.ai.graph.checkpointer import SQLAlchemyCheckpointSaver
from app.ai.graph.history import Window, context_window, message_tokens, without_repeats
from app.ai.graph.state import AgentState
from app.ai.graph.tokens import text_tokens
from app.ai.llm import get_llm, CRAFT_MODES
from app.ai.mcp import mcp_manager
from app.ai.mcp.manager import host_tools_enabled
from app.ai.provider_stream import ReplyWatch
from app.ai.tools.workspace import TIER_1_TOOLS, TIER_2_TOOLS
from app.core.config import get_settings

# Define static built-in tools (Tier 1 read-only + Tier 2 HITL file & terminal mutation tools)
tools = list(TIER_1_TOOLS) + list(TIER_2_TOOLS)


def get_agent_tools():
    """Return built-in workspace tools combined with any healthy MCP tools."""
    try:
        mcp_tools = mcp_manager.get_tools()
    except Exception:
        mcp_tools = []
    seen = {t.name for t in tools}
    builtins = tools if host_tools_enabled() else []
    return builtins + [t for t in mcp_tools if t.name not in seen]

# The most messages in one request to the model, besides the system prompt.
MAX_CONTEXT_MESSAGES = 10
# The most estimated tokens in them, besides the message that the model is answering.
MAX_CONTEXT_TOKENS = 6000
REQUEST_FRAME_TOKENS = 100  # What the provider adds to every request.


def build_personalization_block(
    user_instructions: Optional[str],
    relevant_memories: Optional[List[str]],
) -> str:
    """
    Formats user instructions and retrieved memories from AgentState into a
    markdown personalization section for the system prompt.
    """
    has_instructions = bool(user_instructions and user_instructions.strip())
    has_memories = bool(relevant_memories)
    if not (has_instructions or has_memories):
        return ""

    parts = ["\n\n---\n## User Personalization & Persistent Context"]
    if has_instructions:
        parts.append(user_instructions.strip())
    if has_memories:
        memory_lines = "\n".join(f"- {m}" for m in relevant_memories)
        parts.append(f"### Relevant Long-Term Memories:\n{memory_lines}")

    parts.append(
        "### Behavioral Personalization Rules:\n"
        "- Tailor answers, tone, tech stack choices, and code structure to these preferences.\n"
        "- Do not explicitly state 'According to your memory...' or 'Since you told me...'; "
        "naturally apply this context as an intelligent partner."
    )
    return "\n\n".join(parts)


def left_out_note(window: Window) -> str:
    """Tell the model what it cannot see, so that it neither repeats nor invents it."""
    notes = []
    if window.steps_left_out:
        count = window.steps_left_out
        notes.append(
            f"You already took {count} earlier step{'s' if count > 1 else ''} for the current request that "
            f"{'are' if count > 1 else 'is'} not shown, to save space. The steps you see are the newest ones. "
            "Do not repeat an action only because you cannot see it. If you need an earlier result, read it "
            "again or say that you no longer have it."
        )
    if window.messages_left_out:
        notes.append("Earlier messages of this conversation are not shown, to save space.")
    return "\n\n---\n## Left out\n" + "\n".join(notes) if notes else ""


def model_request(
    messages: List[BaseMessage],
    mode: str,
    user_instructions: Optional[str] = None,
    relevant_memories: Optional[List[str]] = None,
) -> List[BaseMessage]:
    """Return exactly what one call sends to the model: the system prompt and the chosen messages."""
    window = context_window(messages, MAX_CONTEXT_MESSAGES, MAX_CONTEXT_TOKENS)
    prompt = CRAFT_MODES.get(mode, CRAFT_MODES["standard"])
    prompt += build_personalization_block(user_instructions, relevant_memories) + left_out_note(window)
    return [SystemMessage(content=prompt), *window.messages]


def request_tokens(request: List[BaseMessage], mode: str) -> int:
    """Estimate the input tokens of one call, including the tool definitions that go with it."""
    definitions = [convert_to_openai_tool(tool) for tool in get_agent_tools()] if mode == "agent" else []
    return (
        REQUEST_FRAME_TOKENS
        + sum(map(message_tokens, request))
        + sum(text_tokens(json.dumps(definition, ensure_ascii=False)) for definition in definitions)
    )


NORMAL_ENDINGS = {"stop", "tool_calls", "function_call"}


class ReplyCut(Exception):
    """A reply ended before it was complete. The message is written for the user."""


def ended_normally(message: BaseMessage) -> bool:
    """A provider that gives no reason, or null, has not said that the reply is complete."""
    return message.response_metadata.get("finish_reason") in NORMAL_ENDINGS


def check_calls(response, from_provider: bool, short_of_quota: bool) -> None:
    """Refuse the tool calls of a reply that was cut.

    The client library closes the brackets of half-written arguments, so a cut command or
    file looks complete. Only the reason why the reply ended shows the difference. Models
    that answer without a request, such as test fakes, may leave the reason out.
    """
    if not (response.tool_calls or response.invalid_tool_calls) or ended_normally(response):
        return
    reason = response.response_metadata.get("finish_reason")
    if reason == "length" and short_of_quota:
        raise ReplyCut("Too little of today's token quota was left to complete the action, so it was not run.")
    if reason == "length":
        raise ReplyCut("The reply reached its maximum length before its action was complete, so that action was "
                       "not run. Try asking for a smaller step.")
    if reason or from_provider:
        raise ReplyCut("The reply ended before its action was complete, so that action was not run. "
                       "Please try again.")


async def chatbot_node(state: AgentState, config: RunnableConfig):
    """
    Async reasoning node:
    - Merges Craft Mode master prompts with active user personalization & memory context.
    - Sends the current request and the newest messages that fit (see context_window).
    - Pays for each call from the user's quota before making it.
    - Binds workspace tools in 'agent' mode and honors cancellation events.
    """
    options = config.get("configurable", {})
    user_tier = options.get("user_tier", "free")
    model_id = options.get("model_id")
    mode = (options.get("mode") or "standard").lower()

    # Stored messages are only passed when continuing a turn; prepare() cleans new ones.
    saved = without_repeats(list(state.get("messages", [])), options.get("stored_messages") or [])
    messages = model_request(saved, mode, state.get("user_instructions"), state.get("relevant_memories"))

    budget = options.get("budget")
    output_limit = await budget.before_call(request_tokens(messages, mode)) if budget else None
    if output_limit is not None:
        messages[0].content += f"\n\nKeep this answer brief. There is room for about {output_limit // 2} words."

    timeout_seconds = get_settings().generation_timeout_seconds
    cancel_event = options.get("cancel_event")

    # Request-scoped transport closes sockets even when the graph is cancelled.
    watch = ReplyWatch()
    answers = []

    async def note_answer(answer):
        answers.append(answer.status_code)

    def accept(response):
        watch.check(response)
        if budget:
            budget.after_call(response)
        check_calls(response, from_provider=bool(answers), short_of_quota=output_limit is not None)
        return {"messages": [response]}

    hooks = {"response": [*watch.hooks["response"], note_answer]}
    async with httpx.AsyncClient(timeout=timeout_seconds, event_hooks=hooks) as transport:
        llm = get_llm(
            tier=user_tier,
            model_id=model_id,
            mode=mode,
            http_async_client=transport,
        )
        active_tools = get_agent_tools() if mode == "agent" else []
        llm_with_tools = llm.bind_tools(active_tools) if active_tools else llm
        if output_limit is not None:
            llm_with_tools = llm_with_tools.bind(max_tokens=output_limit)

        if cancel_event is None:
            return accept(await llm_with_tools.ainvoke(messages, config=config))

        generation = asyncio.create_task(llm_with_tools.ainvoke(messages, config=config))
        cancelled = asyncio.create_task(cancel_event.wait())
        try:
            done, _ = await asyncio.wait(
                [generation, cancelled],
                timeout=timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancelled in done:
                raise asyncio.CancelledError
            if generation not in done:
                raise TimeoutError("Generation deadline exceeded")
            return accept(generation.result())
        finally:
            generation.cancel()
            cancelled.cancel()
            await asyncio.gather(generation, cancelled, return_exceptions=True)


def needs_approval(tool) -> bool:
    """Read the tier from the tool itself; names in the shared table can collide."""
    if any(tool is builtin for builtin in tools):
        return not any(tool is builtin for builtin in TIER_1_TOOLS)
    return (tool.metadata or {}).get("capability_tier") != 1


async def tools_node(state: AgentState, config: RunnableConfig):
    """Execute built-in workspace tools alongside active MCP server tools.

    Calls in one reply share this node, and an approval resumes the whole node.
    A gated call therefore only runs when it is the only call in the reply.
    """
    active_tools = get_agent_tools()
    calls = state["messages"][-1].tool_calls
    gated = {tool.name for tool in active_tools if needs_approval(tool)}
    if len(calls) > 1 and any(call["name"] in gated for call in calls):
        return {"messages": [
            ToolMessage(
                content=(
                    "Error: Nothing was run. This reply contained several tool calls and at least one "
                    "needs the user's approval. Issue the tool calls one at a time, each in its own reply."
                ),
                name=call["name"],
                tool_call_id=call["id"],
                status="error",
            )
            for call in calls
        ]}
    tool_node = ToolNode(active_tools)
    action = config.get("configurable", {}).get("approved_action")
    if action is not None and not action.taken:
        # After a decision the graph continues here first, so this is the decided action.
        return await action.run(lambda: tool_node.ainvoke(state, config=config))
    return await tool_node.ainvoke(state, config=config)


graph_builder = StateGraph(AgentState)
graph_builder.add_node("chatbot", chatbot_node)
graph_builder.add_node("tools", tools_node)
graph_builder.set_entry_point("chatbot")
graph_builder.add_conditional_edges("chatbot", tools_condition)
graph_builder.add_edge("tools", "chatbot")

checkpointer = SQLAlchemyCheckpointSaver()
compiled_graph = graph_builder.compile(checkpointer=checkpointer)


class CheckpointedAgentWrapper:
    """
    Transparent proxy for CompiledStateGraph that ensures a thread_id
    is always present in configurable, allowing both thread-bound conversation
    sessions and direct standalone test invocations.
    """
    def __init__(self, inner):
        self._inner = inner

    def _ensure_config(self, config):
        c = dict(config or {})
        configurable = dict(c.get("configurable", {}))
        if "thread_id" not in configurable:
            configurable["thread_id"] = f"thread_{uuid.uuid4().hex[:8]}"
        c["configurable"] = configurable
        return c

    def invoke(self, input, config=None, **kwargs):
        return self._inner.invoke(input, config=self._ensure_config(config), **kwargs)

    async def ainvoke(self, input, config=None, **kwargs):
        return await self._inner.ainvoke(input, config=self._ensure_config(config), **kwargs)

    def stream(self, input, config=None, **kwargs):
        return self._inner.stream(input, config=self._ensure_config(config), **kwargs)

    def astream(self, input, config=None, **kwargs):
        return self._inner.astream(input, config=self._ensure_config(config), **kwargs)

    def get_state(self, config=None, **kwargs):
        return self._inner.get_state(self._ensure_config(config), **kwargs)

    def update_state(self, config=None, *args, **kwargs):
        return self._inner.update_state(self._ensure_config(config), *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._inner, name)


agent = CheckpointedAgentWrapper(compiled_graph)
