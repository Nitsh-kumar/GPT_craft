"""Prepare saved history for a provider. Providers refuse a tool call without its result."""
import json
from dataclasses import dataclass
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from app.ai.graph.tokens import text_tokens
from app.ai.tools.outcomes import UNKNOWN

NOT_RUN = "Not run: the user moved on to another message without approving this action."


def tool_note(call: dict, content: str, status: str = "error") -> ToolMessage:
    return ToolMessage(content=content, name=call["name"], tool_call_id=call["id"], status=status)


def unanswered_calls(messages: list[BaseMessage]) -> list[dict]:
    """Return the calls a conversation stopped on, if its last message made any."""
    last = messages[-1] if messages else None
    return list(last.tool_calls) if isinstance(last, AIMessage) else []


def _without_malformed_calls(message: AIMessage) -> AIMessage:
    """Drop calls that could not be parsed. They never ran and cannot be answered."""
    if not message.invalid_tool_calls:
        return message
    extra = {k: v for k, v in message.additional_kwargs.items() if k != "tool_calls"}
    return message.model_copy(update={"invalid_tool_calls": [], "additional_kwargs": extra})


def _result_index(messages: list[BaseMessage], start: int, call_id: str, used: set[int]) -> int | None:
    for index in range(start, len(messages)):
        message = messages[index]
        if isinstance(message, ToolMessage) and message.tool_call_id == call_id and index not in used:
            return index
        if isinstance(message, AIMessage) and any(call["id"] == call_id for call in message.tool_calls):
            return None  # A later turn used the same id, so results from here on belong to it.
    return None


def _with_results(messages: list[BaseMessage]) -> list[list[BaseMessage]]:
    """Group the messages so that every tool call is followed by its results."""
    groups: list[list[BaseMessage]] = []
    used: set[int] = set()
    for index, message in enumerate(messages):
        if isinstance(message, ToolMessage):
            continue  # Added below with its call; a result without a call is dropped.
        if not isinstance(message, AIMessage):
            groups.append([message])
            continue
        message = _without_malformed_calls(message)
        if not message.content and not message.tool_calls:
            continue
        group: list[BaseMessage] = [message]
        for call in message.tool_calls:
            found = _result_index(messages, index + 1, call["id"], used)
            if found is None:
                group.append(tool_note(call, UNKNOWN))
            else:
                used.add(found)
                group.append(messages[found])
        groups.append(group)
    return groups


MESSAGE_FRAME = 8  # Tokens that a provider adds around each message.
SHORTENED = "\n...[shortened to fit; read it again in smaller parts if you need the rest]"


def message_tokens(message: BaseMessage) -> int:
    """Estimate what one message costs, including the tool calls in it."""
    calls = getattr(message, "tool_calls", None)
    called = json.dumps([[c["name"], c["args"]] for c in calls], ensure_ascii=False, default=str) if calls else ""
    return MESSAGE_FRAME + text_tokens(str(message.content)) + text_tokens(called)


def _shorten_results(group: list[BaseMessage], tokens: int) -> list[BaseMessage]:
    """Give each result in a group an equal part of what the call itself leaves of `tokens`."""
    call, *results = group
    if not results or sum(map(message_tokens, group)) <= tokens:
        return group
    marker = text_tokens(SHORTENED)
    share = max((tokens - message_tokens(call)) // len(results) - MESSAGE_FRAME, marker)
    kept = [call]
    for result in results:
        text = str(result.content)
        cost = text_tokens(text)
        if cost > share:
            while text and cost + marker > share:
                text = text[:len(text) * max(share - marker, 0) // (cost + 1)]
                cost = text_tokens(text)
            result = result.model_copy(update={"content": text + SHORTENED})
        kept.append(result)
    return kept


@dataclass(frozen=True)
class Window:
    """The part of a conversation that one request to the model holds."""
    messages: list[BaseMessage]
    messages_left_out: bool  # Something from before the current request is missing.
    steps_left_out: int  # Steps of the current turn that are missing.


def context_window(messages: list[BaseMessage], limit: int, tokens: int | None = None) -> Window:
    """Choose what the model gets: the current request, then the newest messages that fit.

    The newest user message started the current turn, so it is always there and whole. So
    is the newest step after it, with long results shortened. Everything else is added from
    new to old while at most `limit` messages and, apart from the request, an estimated
    `tokens` are used. Only a newest step with many calls can hold more messages.
    """
    groups = _with_results(messages)
    start = next((i for i in range(len(groups) - 1, -1, -1) if isinstance(groups[i][0], HumanMessage)), None)
    kept: list[list[BaseMessage]] = []
    count, cost = (0 if start is None else 1), 0
    first = len(groups)  # The oldest group that is kept, besides the request.
    for index in range(len(groups) - 1, -1, -1):
        group = groups[index]
        if index == start:
            kept.append(group)
            first = index
            continue
        newest_step = index == len(groups) - 1
        if newest_step and tokens is not None:
            group = _shorten_results(group, tokens)
        size = sum(map(message_tokens, group)) if tokens is not None else 0
        if not newest_step and (count + len(group) > limit or (tokens is not None and cost + size > tokens)):
            break
        kept.append(group)
        first = index
        count, cost = count + len(group), cost + size
    in_turn = 0 if start is None else start + 1
    steps_left_out = max(0, first - in_turn)
    if steps_left_out and start is not None:
        kept.append(groups[start])
    return Window(
        messages=[message for group in reversed(kept) for message in group],
        messages_left_out=first > 0 if start is None else min(first, start) > 0,
        steps_left_out=steps_left_out if start is not None else 0,
    )


def provider_messages(messages: list[BaseMessage], limit: int) -> list[BaseMessage]:
    """Return only the messages of `context_window`, without a limit on their size."""
    return context_window(messages, limit).messages


STORED_ID = "message-"  # The saved state names each user message after its row, so none is added twice.


def stored_message(message) -> BaseMessage:
    """Turn a row of the messages table into a message for the graph."""
    kind = HumanMessage if message.role == "user" else AIMessage
    return kind(content=message.content, id=f"{STORED_ID}{message.id}")


def _was_added_as_input(message: BaseMessage) -> bool:
    """Older releases added stored replies without an id; the graph then gave them a plain UUID."""
    try:
        UUID(message.id or "")
    except ValueError:
        return (message.id or "").startswith(STORED_ID)
    return True


def without_repeats(messages: list[BaseMessage], stored: list) -> list[BaseMessage]:
    """Remove the copies of earlier messages that older releases saved with every turn.

    A turn used to be saved as all stored messages so far, the new user message and then
    what the model produced. `stored` are the rows of the conversation, oldest first.
    State saved by this release is returned unchanged.
    """
    if not stored or all(str(m.id).startswith(STORED_ID) for m in messages if isinstance(m, HumanMessage)):
        return messages
    rows = [stored_message(m) for m in stored]
    contents = [(m.type, m.content) for m in rows]
    questions = [i for i, m in enumerate(rows) if m.type == "human"]
    kept: list[BaseMessage] = []
    covered = 0  # Rows before this one are represented in `kept`.
    index = 0
    while index < len(messages):
        message = messages[index]
        if not isinstance(message, HumanMessage) or str(message.id).startswith(STORED_ID):
            kept.append(message)
            index += 1
            continue
        # A copy cannot begin inside another copy, nor before anything was saved.
        may_repeat = bool(kept) and not (kept[-1].type == "ai" and _was_added_as_input(kept[-1]))
        repeat = next((
            row for row in questions if may_repeat and row >= max(covered, 1)
            and [(m.type, m.content) for m in messages[index:index + row + 1]] == contents[:row + 1]
        ), None)
        if repeat is not None:
            missed = next((row for row in questions if row >= covered), repeat)
            kept += rows[missed:repeat + 1]  # Usually only the new message itself.
            covered = repeat + 1
            index += repeat + 1
            continue
        same = next((row for row in questions if row >= covered and rows[row].content == message.content), None)
        if same is None:
            kept.append(message.model_copy(update={"id": f"{STORED_ID}{uuid4()}"}))
        else:
            kept.append(rows[same])
            covered = same + 1
        index += 1
    return kept
