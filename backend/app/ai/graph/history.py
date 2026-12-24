"""Prepare saved history for a provider. Providers refuse a tool call without its result."""
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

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


def provider_messages(messages: list[BaseMessage], limit: int) -> list[BaseMessage]:
    """Return the newest messages, keeping every tool call together with its results.

    At most `limit` messages are returned, unless the newest group alone is larger.
    """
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

    window: list[BaseMessage] = []
    for group in reversed(groups):
        if window and len(window) + len(group) > limit:
            break
        window = group + window
    return window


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
