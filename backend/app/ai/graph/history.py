"""Prepare saved history for a provider. Providers refuse a tool call without its result."""
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

NOT_RUN = "Not run: the user moved on to another message without approving this action."
NO_RESULT = (
    "No result was recorded for this call. It may not have run. "
    "Check the current state before relying on it or repeating it."
)


def tool_note(call: dict, content: str) -> ToolMessage:
    return ToolMessage(content=content, name=call["name"], tool_call_id=call["id"], status="error")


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
                group.append(tool_note(call, NO_RESULT))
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
