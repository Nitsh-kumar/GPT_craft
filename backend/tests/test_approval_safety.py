"""Only the action shown on a card may run, once, against the state that was shown."""
import asyncio
import importlib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from unittest.mock import MagicMock

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from app.ai.mcp.adapter import mcp_tool_to_structured_tool
from app.ai.tools.workspace import TOOL_CAPABILITY_TIERS, edit_workspace_file
from app.db.crud_chat import ChatCRUD
from app.db.crud_token import TokenUsageCRUD
from app.db.migrate import migrate
from app.db.models import (
    AgentApproval,
    AgentCheckpoint,
    AgentCheckpointBlob,
    AgentCheckpointWrite,
    Conversation,
    DailyQuota,
    GenerationDetails,
    Message,
    QuotaReservation,
    UserMemory,
)
from app.db.session import SessionLocal, engine
from app.services.chat import ChatService
from tests.database import downgrade_conversations

CHECKPOINT_MODELS = (AgentCheckpoint, AgentCheckpointBlob, AgentCheckpointWrite)


class ScriptedModel(BaseChatModel):
    """Plays one scripted reply per call: a list of tool calls, text or an exception."""
    script: list[Any] = Field(default_factory=list)
    seen: list[Any] = Field(default_factory=list)

    @property
    def _llm_type(self):
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(list(messages))
        step = self.script.pop(0) if self.script else "finished"
        if isinstance(step, Exception):
            raise step
        message = AIMessage(content=step) if isinstance(step, str) else AIMessage(content="", tool_calls=step)
        message.usage_metadata = {"input_tokens": 5, "output_tokens": 5, "total_tokens": 10}
        return ChatResult(generations=[ChatGeneration(message=message)])


class StrictModel(ScriptedModel):
    """Refuses history the way providers do: every tool call needs its results right after it."""

    def _generate(self, messages, *args, **kwargs):
        waiting = []
        for message in messages:
            if message.type == "tool":
                assert message.tool_call_id in waiting, "result without its call"
                waiting.remove(message.tool_call_id)
                continue
            assert not waiting, f"calls without results: {waiting}"
            if message.type == "ai":
                assert not message.invalid_tool_calls, "call that cannot be answered"
                waiting = [c["id"] for c in message.tool_calls]
        assert not waiting, f"calls without results: {waiting}"
        return super()._generate(messages, *args, **kwargs)


class HookedModel(ScriptedModel):
    """Runs a callback once, while the reply is being generated."""
    hook: Any = None

    def _generate(self, *args, **kwargs):
        hook, self.hook = self.hook, None
        if hook:
            hook()
        return super()._generate(*args, **kwargs)


def call(call_id, tool, **args):
    return {"name": tool, "args": args, "id": call_id, "type": "tool_call"}


def edit(call_id, path, content, **args):
    return call(call_id, "edit_workspace_file", path=path, content=content, **args)


def append_line(call_id, name):
    """A command whose every execution leaves one more line behind."""
    return call(call_id, "run_terminal_command",
                command=f'"{sys.executable}" -c "open(\'{name}\', \'a\').write(\'ran;\')"')


def runs(root, name):
    path = root / name
    return path.read_text().count("ran;") if path.exists() else 0


def parse(response):
    assert response.status_code == 200, response.text
    events = []
    for block in response.text.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            events.append((lines["event"], json.loads(lines["data"])))
    return events


def pick(events, name):
    return [data for event, data in events if event == name]


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setenv("GPTCRAFT_WORKSPACE_ROOT", str(root))
    return root


@pytest.fixture
def model(monkeypatch):
    fake = ScriptedModel()
    monkeypatch.setattr(importlib.import_module("app.ai.graph.agent"), "get_llm", lambda **kwargs: fake)
    return fake


def use_model(monkeypatch, fake):
    monkeypatch.setattr(importlib.import_module("app.ai.graph.agent"), "get_llm", lambda **kwargs: fake)
    return fake


@pytest.fixture
def strict(chat, monkeypatch):
    return use_model(monkeypatch, StrictModel())


def refill(chat):
    """Keep quota limits out of tests that send many messages."""
    with SessionLocal() as db:
        db.query(DailyQuota).filter_by(user_id=chat.user_id).update(
            {"burst_count": 0, "requests_used": 0, "tokens_remaining": 1_000_000})
        db.commit()


class Session:
    def __init__(self, client, headers, user_id):
        self.client, self.headers, self.user_id = client, headers, user_id
        self.conversation_id = None

    def post(self, message="go", mode="agent"):
        return self.client.post("/chat/stream", headers=self.headers, json={
            "message": message, "mode": mode, "conversation_id": self.conversation_id})

    def send(self, message="go"):
        events = parse(self.post(message))
        for data in pick(events, "done"):
            self.conversation_id = data["conversationId"]
        return events

    def card(self, message="go"):
        cards = pick(self.send(message), "approval_required")
        assert len(cards) == 1
        return cards[0]

    def decide(self, card, decision="approve", **body):
        return self.client.post("/chat/approval", headers=self.headers,
                                json={"actionId": card["actionId"], "decision": decision, **body})

    def pending(self):
        response = self.client.get(f"/chat/{self.conversation_id}/approval", headers=self.headers)
        assert response.status_code == 200
        return response.json()


@pytest.fixture
def chat(client, registered, workspace, model):
    data, headers = registered()
    return Session(client, headers, data["user"]["id"])


# Only the action shown can run


@pytest.mark.parametrize("calls", [
    [append_line("c1", "a.log"), append_line("c2", "b.log")],
    [edit("c1", "a.txt", "new\n"), append_line("c2", "b.log")],
    [call("c1", "list_workspace_directory", path="."), append_line("c2", "b.log")],
], ids=["two-commands", "edit-and-command", "read-and-command"])
def test_reply_mixing_a_gated_call_with_others_runs_nothing(chat, model, workspace, calls):
    model.script = [calls]
    events = chat.send()

    assert pick(events, "approval_required") == []
    results = pick(events, "action_result")
    assert [r["toolCallId"] for r in results] == ["c1", "c2"]
    assert all(r["status"] == "failed" and "one at a time" in r["output"] for r in results)
    assert list(workspace.iterdir()) == []
    assert chat.pending() is None
    # The model is told why, once per call, so it can continue.
    assert [m.tool_call_id for m in model.seen[-1] if m.type == "tool"] == ["c1", "c2"]


def test_gated_action_proceeds_when_reissued_alone(chat, model, workspace):
    model.script = [[append_line("c1", "a.log"), append_line("c2", "b.log")], [append_line("c3", "a.log")]]
    card = chat.card()
    assert "a.log" in card["parameters"]["command"]
    parse(chat.decide(card))
    assert (runs(workspace, "a.log"), runs(workspace, "b.log")) == (1, 0)


def test_read_only_calls_still_run_together(chat, model, workspace):
    (workspace / "one.txt").write_text("first")
    (workspace / "two.txt").write_text("second")
    model.script = [[call("c1", "read_workspace_file", path="one.txt"),
                     call("c2", "read_workspace_file", path="two.txt")]]
    results = pick(chat.send(), "action_result")
    assert [r["output"] for r in results] == ["1: first", "1: second"]


def test_grouping_rule_does_not_depend_on_the_shared_tier_table(chat, model, workspace, monkeypatch):
    # An external server may register a tool under a built-in name.
    monkeypatch.setitem(TOOL_CAPABILITY_TIERS, "run_terminal_command", 1)
    model.script = [[append_line("c1", "a.log"), append_line("c2", "b.log")]]
    events = chat.send()
    assert pick(events, "approval_required") == []
    assert list(workspace.iterdir()) == []


@pytest.mark.parametrize("tier,expected_calls", [(1, 2), (2, 0)])
def test_grouping_rule_covers_external_tools(chat, model, monkeypatch, tier, expected_calls):
    monkeypatch.delitem(TOOL_CAPABILITY_TIERS, "external_tool", raising=False)
    server = MagicMock()
    server.call_tool.return_value = "ok"
    tool = mcp_tool_to_structured_tool(server, {"name": "external_tool"}, "srv", capability_tier=tier)
    agent_module = importlib.import_module("app.ai.graph.agent")
    monkeypatch.setattr(agent_module.mcp_manager, "get_tools", lambda: [tool])
    model.script = [[call("c1", "external_tool"), call("c2", "external_tool")]]
    chat.send()
    assert server.call_tool.call_count == expected_calls


# The decision endpoint


@pytest.mark.parametrize("decision", ["deny", "", "Approve", "approved", None, 1])
def test_unknown_decision_is_rejected_and_card_stays_open(chat, model, workspace, decision):
    model.script = [[append_line("c1", "a.log")]]
    card = chat.card()
    assert chat.decide(card, decision).status_code == 422
    assert runs(workspace, "a.log") == 0
    assert chat.pending()["actionId"] == card["actionId"]


@pytest.mark.parametrize("first,expected_runs", [("approve", 1), ("modify", 1), ("reject", 0)])
def test_card_can_be_used_once(chat, model, workspace, first, expected_runs):
    model.script = [[append_line("c1", "a.log")]]
    card = chat.card()
    parse(chat.decide(card, first))
    for decision in ("approve", "modify", "reject"):
        assert chat.decide(card, decision).status_code == 409
    assert runs(workspace, "a.log") == expected_runs


def test_simultaneous_approvals_run_the_action_once(chat, model, workspace):
    model.script = [[append_line("c1", "a.log")]]
    card = chat.card()
    barrier = Barrier(4)

    def approve(_):
        barrier.wait(timeout=10)
        return chat.decide(card).status_code

    with ThreadPoolExecutor(4) as pool:
        statuses = sorted(pool.map(approve, range(4)))
    assert statuses == [200, 409, 409, 409]
    assert runs(workspace, "a.log") == 1


def test_new_message_retires_the_open_card(chat, model, workspace):
    model.script = [[append_line("c1", "a.log")]]
    card = chat.card()
    chat.send("never mind")
    assert chat.pending() is None
    assert chat.decide(card).status_code == 409
    assert runs(workspace, "a.log") == 0


def test_old_card_cannot_release_a_newer_action(chat, model, workspace):
    model.script = [[append_line("c1", "a.log")], [append_line("c2", "b.log")]]
    old, new = chat.card(), chat.card("something else")
    assert chat.decide(old).status_code == 409
    assert (runs(workspace, "a.log"), runs(workspace, "b.log")) == (0, 0)
    assert chat.pending()["actionId"] == new["actionId"]
    parse(chat.decide(new))
    assert (runs(workspace, "a.log"), runs(workspace, "b.log")) == (0, 1)


def test_card_must_match_the_action_the_conversation_is_waiting_on(chat, model, workspace):
    model.script = [[append_line("c1", "a.log")], [append_line("c2", "b.log")]]
    old, new = chat.card(), chat.card("something else")
    with SessionLocal() as db:  # A row left open, for example by an older release.
        db.get(AgentApproval, old["actionId"]).status = "pending"
        db.commit()
    assert chat.decide(old).status_code == 409
    assert (runs(workspace, "a.log"), runs(workspace, "b.log")) == (0, 0)
    assert chat.pending()["actionId"] == new["actionId"]


def test_accepted_decision_does_not_carry_over_to_a_later_action(chat, model, workspace):
    model.script = [[append_line("c1", "a.log")], [append_line("c2", "b.log")]]
    old = chat.card()
    with SessionLocal() as db:
        prepared = ChatService.prepare_approval(db, chat.user_id, "free", old["actionId"], "approve")
    chat.card("something else")  # The conversation moves on before the decision is carried out.

    async def drain():
        return [event async for event in ChatService.approval_events(prepared)]

    asyncio.run(drain())
    assert runs(workspace, "b.log") == 0


def test_action_is_not_repeated_after_a_failed_continuation(chat, model, workspace):
    model.script = [[append_line("c1", "a.log")], RuntimeError("offline")]
    card = chat.card()
    assert pick(parse(chat.decide(card)), "error")
    assert runs(workspace, "a.log") == 1
    assert chat.decide(card).status_code == 409
    chat.send("continue")
    assert runs(workspace, "a.log") == 1


def test_another_user_cannot_decide(chat, model, workspace, registered):
    model.script = [[append_line("c1", "a.log")]]
    card = chat.card()
    _, headers = registered("bob@example.com")
    response = chat.client.post("/chat/approval", headers=headers,
                                json={"actionId": card["actionId"], "decision": "approve"})
    assert response.status_code == 404
    assert runs(workspace, "a.log") == 0


def test_resolved_approval_cannot_be_reopened(chat, model, workspace):
    model.script = [[append_line("c1", "a.log")]]
    card = chat.card()
    parse(chat.decide(card, "reject"))
    with SessionLocal() as db, pytest.raises(Exception):
        ChatCRUD.create_approval(
            db, action_id=card["actionId"], conversation_id=chat.conversation_id, user_id=chat.user_id,
            thread_id=db.get(Conversation, chat.conversation_id).thread_id,
            tool_name="run_terminal_command", tier=2, parameters={}, rationale="")
    with SessionLocal() as db:
        assert db.get(AgentApproval, card["actionId"]).status == "reject"


# Approved edits


def test_edit_applies_when_the_file_is_unchanged(chat, model, workspace):
    (workspace / "n.txt").write_text("one\n")
    model.script = [[edit("c1", "n.txt", "two\n")]]
    result = pick(parse(chat.decide(chat.card())), "action_result")[0]
    assert result["status"] == "completed"
    assert (workspace / "n.txt").read_text() == "two\n"


def test_append_applies_when_the_file_is_unchanged(chat, model, workspace):
    (workspace / "n.txt").write_text("one\n")
    model.script = [[edit("c1", "n.txt", "two\n", mode="append")]]
    parse(chat.decide(chat.card()))
    assert (workspace / "n.txt").read_text() == "one\ntwo\n"


@pytest.mark.parametrize("before,after", [
    ("one\n", "one\nsaved meanwhile\n"), ("one\n", None), (None, "created meanwhile\n"), ("one\n", ""),
], ids=["changed", "deleted", "created", "emptied"])
@pytest.mark.parametrize("mode", ["write", "append"])
@pytest.mark.parametrize("decision", ["approve", "modify"])
def test_edit_is_refused_when_the_file_changed_after_the_card(chat, model, workspace, before, after, mode, decision):
    target = workspace / "n.txt"
    if before is not None:
        target.write_text(before)
    model.script = [[edit("c1", "n.txt", "two\n", mode=mode)]]
    card = chat.card()
    if after is None:
        target.unlink()
    else:
        target.write_text(after)

    result = pick(parse(chat.decide(card, decision, modifiedParams={"content": "three\n"})), "action_result")[0]
    assert result["status"] == "failed"
    assert "changed after this edit was shown" in result["output"]
    assert (target.read_text() if target.exists() else None) == after


def test_edit_is_refused_when_the_path_leads_to_another_file(chat, model, workspace):
    for folder in ("docs", "other"):
        (workspace / folder).mkdir()
        (workspace / folder / "n.txt").write_text("same\n")
    model.script = [[edit("c1", "docs/n.txt", "new\n")]]
    card = chat.card()
    (workspace / "docs").rename(workspace / "docs_old")
    try:
        (workspace / "docs").symlink_to(workspace / "other", target_is_directory=True)
    except OSError:
        pytest.skip("This account cannot create symbolic links")
    assert pick(parse(chat.decide(card)), "action_result")[0]["status"] == "failed"
    assert (workspace / "other" / "n.txt").read_text() == "same\n"


def test_modified_path_may_create_but_not_overwrite_an_unseen_file(chat, model, workspace):
    (workspace / "existing.txt").write_text("keep\n")
    model.script = [[edit("c1", "n.txt", "new\n")], "ok", [edit("c2", "n.txt", "new\n")]]
    result = pick(parse(chat.decide(chat.card(), "modify", modifiedParams={"path": "existing.txt"})), "action_result")[0]
    assert result["status"] == "failed"
    assert (workspace / "existing.txt").read_text() == "keep\n"
    parse(chat.decide(chat.card("again"), "modify", modifiedParams={"path": "sub/fresh.txt"}))
    assert (workspace / "sub" / "fresh.txt").read_text() == "new\n"
    assert not (workspace / "n.txt").exists()


def test_edit_without_a_record_of_the_shown_file_is_refused(workspace, monkeypatch):
    (workspace / "n.txt").write_text("one\n")
    monkeypatch.setattr("app.ai.tools.workspace.interrupt", lambda payload: {"decision": "approve"})
    assert edit_workspace_file.invoke({"path": "n.txt", "content": "two\n"}).startswith("Error:")
    assert (workspace / "n.txt").read_text() == "one\n"


# Deleting a conversation


def stored(conversation_id):
    with SessionLocal() as db:
        conversation = db.get(Conversation, conversation_id)
        if conversation is None:  # Count state that no longer belongs to any conversation.
            owned = db.query(Conversation.thread_id)
            rows = [db.query(m).filter(m.thread_id.not_in(owned)).count() for m in CHECKPOINT_MODELS]
        else:
            rows = [db.query(m).filter_by(thread_id=conversation.thread_id).count() for m in CHECKPOINT_MODELS]
        return rows + [db.query(AgentApproval).filter_by(conversation_id=conversation_id).count()]


def delete(chat, conversation_id):
    return chat.client.delete(f"/chat/{conversation_id}", headers=chat.headers).status_code


def test_delete_removes_checkpoints_and_approvals_only_for_that_conversation(chat, model):
    model.script = [[append_line("c1", "a.log")], [append_line("c2", "b.log")]]
    chat.card()
    first = chat.conversation_id
    chat.conversation_id = None
    chat.card()
    second = chat.conversation_id
    assert first != second and all(stored(first)) and all(stored(second))

    assert delete(chat, first) == 204
    assert stored(first) == [0, 0, 0, 0]
    assert all(stored(second))


def test_delete_keeps_memories_learned_in_the_conversation(chat):
    chat.send()
    with SessionLocal() as db:
        db.add(UserMemory(user_id=chat.user_id, content="Prefers tabs", source_conversation_id=chat.conversation_id))
        db.commit()
    assert delete(chat, chat.conversation_id) == 204
    with SessionLocal() as db:
        memory = db.query(UserMemory).filter_by(content="Prefers tabs").one()
        assert memory.source_conversation_id is None


def test_reused_conversation_id_starts_empty(chat, model, registered):
    model.script = [[append_line("c1", "old-text.log")]]
    old = chat.card("old-text")
    reused = chat.conversation_id
    assert delete(chat, reused) == 204

    data, headers = registered("bob@example.com")
    with SessionLocal() as db:
        db.add(Conversation(id=reused, user_id=data["user"]["id"], title="New"))
        db.commit()
    bob = Session(chat.client, headers, data["user"]["id"])
    bob.conversation_id = reused
    assert bob.pending() is None
    assert bob.decide(old).status_code == 404
    assert chat.decide(old).status_code == 404
    model.seen.clear()
    bob.send("hello")
    assert "old-text" not in str(model.seen)


def test_new_conversation_ignores_state_left_under_its_id(chat, model):
    chat.send("old-text")
    next_id = chat.conversation_id + 1
    with SessionLocal() as db:  # An older release could leave checkpoints behind.
        for row_model in CHECKPOINT_MODELS:
            for row in db.query(row_model).all():
                values = {c.name: getattr(row, c.name) for c in row_model.__table__.columns}
                db.add(row_model(**{**values, "thread_id": str(next_id)}))
        db.commit()
    model.seen.clear()
    chat.conversation_id = None
    chat.send("hello")
    assert chat.conversation_id == next_id
    assert "old-text" not in str(model.seen)


def test_deleted_conversation_id_is_not_given_out_again(chat):
    chat.send()
    first = chat.conversation_id
    assert delete(chat, first) == 204
    chat.conversation_id = None
    chat.send()
    assert chat.conversation_id > first


def delete_newest(chat):
    with SessionLocal() as db:
        chat.conversation_id = db.query(Conversation).order_by(Conversation.id.desc()).first().id
        assert ChatCRUD.delete_conversation(db, chat.conversation_id, chat.user_id)


@pytest.mark.parametrize("step", ["finished", RuntimeError("offline"), [append_line("c1", "a.log")]],
                         ids=["reply", "error", "card"])
@pytest.mark.parametrize("mode", ["standard", "agent"])
def test_reply_finishing_after_delete_leaves_nothing_behind(chat, monkeypatch, mode, step):
    fake = use_model(monkeypatch, HookedModel(script=[step], hook=lambda: delete_newest(chat)))
    response = chat.post(mode=mode)
    assert response.status_code == 200 and len(fake.seen) == 1
    assert "approval_required" not in response.text
    assert stored(chat.conversation_id) == [0, 0, 0, 0]
    with SessionLocal() as db:
        assert db.query(Message).count() == 0


@pytest.mark.parametrize("same_user", [True, False])
@pytest.mark.parametrize("mode,step", [
    ("standard", "old-reply"), ("agent", "old-reply"), ("agent", [append_line("c1", "old-reply.log")]),
], ids=["standard", "agent", "card"])
def test_reply_never_reaches_a_conversation_that_took_over_its_id(
    chat, registered, monkeypatch, mode, step, same_user
):
    owner, headers = (chat.user_id, chat.headers)
    if not same_user:
        data, headers = registered("bob@example.com")
        owner = data["user"]["id"]

    def replace():
        delete_newest(chat)
        with SessionLocal() as db:
            db.add(Conversation(id=chat.conversation_id, user_id=owner, title="New"))
            db.commit()

    fake = use_model(monkeypatch, HookedModel(script=[step], hook=replace))
    assert chat.post("I prefer old-question in Python", mode).status_code == 200
    replacement = Session(chat.client, headers, owner)
    replacement.conversation_id = chat.conversation_id
    history = f"/chat/{chat.conversation_id}/history"
    assert chat.client.get(history, headers=headers).json() == []
    assert replacement.pending() is None
    assert stored(chat.conversation_id) == [0, 0, 0, 0]
    with SessionLocal() as db:
        assert db.query(UserMemory).filter_by(source_conversation_id=chat.conversation_id).count() == 0

    fake.seen.clear()
    replacement.send("hello")
    assert "old-" not in str(fake.seen)


def test_conversation_deleted_while_a_message_is_accepted_is_not_found(chat, monkeypatch):
    chat.send()
    reserve = TokenUsageCRUD.reserve

    def reserve_then_delete(*args, **kwargs):
        reservation = reserve(*args, **kwargs)
        delete_newest(chat)
        return reservation

    monkeypatch.setattr(TokenUsageCRUD, "reserve", staticmethod(reserve_then_delete))
    response = chat.post("too late")
    assert (response.status_code, response.json()["detail"]) == (404, "Conversation not found")
    with SessionLocal() as db:
        assert db.query(QuotaReservation).filter_by(status="pending").count() == 0


def test_conversation_deleted_while_a_card_is_decided_is_refused(chat, model, workspace, monkeypatch):
    model.script = [[append_line("c1", "a.log")]]
    card = chat.card()
    monkeypatch.setattr("app.services.chat.prompt_bound", lambda *args: delete_newest(chat) or 100)
    assert chat.decide(card).status_code in (404, 409)
    assert runs(workspace, "a.log") == 0


def test_parallel_delete_and_message_give_clear_answers(chat, monkeypatch):
    for attempt in range(12):
        chat.conversation_id = None
        chat.send()
        refill(chat)
        use_model(monkeypatch, HookedModel(script=[[append_line("c1", "a.log")]], hook=lambda: time.sleep(0.02)))
        with ThreadPoolExecutor(2) as pool:
            message = pool.submit(chat.post)
            time.sleep(attempt * 0.004)
            assert delete(chat, chat.conversation_id) == 204
            assert message.result().status_code in (200, 404)
        assert stored(chat.conversation_id) == [0, 0, 0, 0]


# Races between decisions and messages


def test_mixed_simultaneous_decisions_accept_exactly_one(chat, model, workspace):
    for attempt in range(6):
        refill(chat)
        name = f"{attempt}.log"
        model.script = [[append_line("c1", name)]]
        card = chat.card()
        barrier = Barrier(3)

        def decide(decision):
            barrier.wait(timeout=10)
            return decision, chat.decide(card, decision).status_code

        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(decide, ["approve", "approve", "reject"]))
        assert sorted(status for _, status in results) == [200, 409, 409]
        accepted = next(decision for decision, status in results if status == 200)
        assert runs(workspace, name) == (accepted == "approve")


def test_approval_racing_a_new_message(chat, strict, workspace):
    for attempt in range(8):
        refill(chat)
        name = f"{attempt}.log"
        strict.script = [[append_line(f"c{attempt}", name)]]
        card = chat.card()
        barrier = Barrier(2)

        def run(action):
            barrier.wait(timeout=10)
            return action().status_code

        with ThreadPoolExecutor(2) as pool:
            approval = pool.submit(run, lambda: chat.decide(card))
            message = pool.submit(run, lambda: chat.post("something else"))
            approved, sent = approval.result(), message.result()
        assert approved in (200, 409) and sent == 200
        assert runs(workspace, name) <= (approved == 200)
        assert chat.decide(card).status_code == 409
        refill(chat)
        assert pick(chat.send("and then?"), "error") == []


# History sent to the provider


@pytest.mark.parametrize("mode", ["agent", "standard"])
def test_conversation_continues_after_an_ignored_card(chat, strict, workspace, mode):
    strict.script = [[append_line("c1", "a.log")]]
    chat.card()
    strict.seen.clear()
    response = chat.post("something else", mode)
    assert "AI generation failed" not in response.text
    assert "action_result" not in response.text  # The note is history, not a step of this turn.
    prompt = strict.seen[0]
    position = next(i for i, m in enumerate(prompt) if getattr(m, "tool_calls", None))
    note = prompt[position + 1]
    assert note.tool_call_id == "c1" and "not run" in note.content.lower() and "moved on" in note.content
    for number in range(12):
        refill(chat)
        assert pick(chat.send(f"message {number}"), "error") == []
    assert runs(workspace, "a.log") == 0


def test_window_keeps_tool_calls_with_their_results(chat, strict, workspace):
    (workspace / "n.txt").write_text("text")
    for turn in range(6):
        refill(chat)
        strict.script = [
            [call(f"t{turn}s{step}c{n}", "read_workspace_file", path="n.txt") for n in range(1 + step % 3)]
            for step in range(turn + 1)
        ]
        assert pick(chat.send(f"turn {turn}"), "error") == []
    assert max(len(prompt) for prompt in strict.seen) <= 11  # Ten messages and the system prompt.


def test_a_reply_larger_than_the_window_stays_whole(chat, strict, workspace):
    (workspace / "n.txt").write_text("text")
    strict.script = [[call(f"c{n}", "read_workspace_file", path="n.txt") for n in range(14)]]
    assert pick(chat.send(), "error") == []
    assert sum(m.type == "tool" for m in strict.seen[-1]) == 14


def test_conversation_already_holding_an_unanswered_call_recovers(chat, strict):
    from app.ai.graph.agent import agent

    strict.script = [[append_line("c1", "a.log")]]
    chat.card()
    with SessionLocal() as db:
        config = {"configurable": {"thread_id": db.get(Conversation, chat.conversation_id).thread_id}}
        db.query(AgentApproval).update({"status": "superseded"})
        db.commit()
    agent.update_state(config, {"messages": [HumanMessage("sent on an older release")]}, as_node="chatbot")
    strict.seen.clear()
    assert pick(chat.send("hello"), "error") == []
    note = next(m for m in strict.seen[0] if m.type == "tool")
    assert "No result was recorded" in note.content


def test_conversation_recovers_after_a_malformed_call(chat, monkeypatch):
    class Malformed(StrictModel):
        def _generate(self, *args, **kwargs):
            result = super()._generate(*args, **kwargs)
            if len(self.seen) == 1:
                result.generations[0].message = AIMessage(content="Let me look.", invalid_tool_calls=[
                    {"name": "read_workspace_file", "args": "{", "id": "c1", "error": "bad", "type": "invalid_tool_call"}])
            return result

    use_model(monkeypatch, Malformed())
    chat.send()
    assert pick(chat.send("again"), "error") == []


def test_context_window_pairs_repeated_and_misplaced_results():
    from app.ai.graph.history import context_window

    def ai(*ids):
        return AIMessage(content="", tool_calls=[call(i, "read_workspace_file") for i in ids])

    def tool(call_id, content):
        return ToolMessage(content=content, tool_call_id=call_id)

    messages = [
        tool("x", "orphan"), ai("c1", "c2"), HumanMessage("aside"), tool("c2", "two"), tool("c1", "one"),
        ai("c1"), tool("c1", "again"), tool("c1", "extra"), HumanMessage("end"),
    ]
    result = context_window(messages, 10, 6000).messages
    assert [m.content for m in result] == ["", "one", "two", "aside", "", "again", "end"]
    assert [m.content for m in context_window(messages, 2, 6000).messages] == ["end"]
    assert [m.content for m in context_window(messages, 3, 6000).messages] == ["", "again", "end"]


# Upgrading a database from an older release


@pytest.mark.parametrize("keyed_by", ["no thread id", "conversation id"])
def test_upgrade_drops_state_saved_by_an_earlier_owner_of_the_id(chat, model, registered, keyed_by):
    model.script = ["old-reply", [append_line("c1", "old-card.log")]]
    chat.send("old-question")
    chat.card("old-request")
    data, headers = registered("bob@example.com")
    with SessionLocal() as db:  # The id went to Bob, whose chat kept adding to the same saved state.
        db.query(AgentApproval).delete()
        db.query(GenerationDetails).delete()
        db.query(Message).delete()
        db.query(Conversation).update({"user_id": data["user"]["id"], "title": "Bob"})
        db.add_all([Message(conversation_id=chat.conversation_id, role=role, content=content)
                    for role, content in (("user", "bob-question"), ("assistant", "bob-answer"))])
        db.commit()
    downgrade_conversations(engine)
    migrate(engine)
    if keyed_by == "conversation id":  # As written by an earlier build of this upgrade.
        with SessionLocal() as db:
            db.query(Conversation).update({"thread_id": str(chat.conversation_id)})
            db.commit()
        migrate(engine)

    bob = Session(chat.client, headers, data["user"]["id"])
    bob.conversation_id = chat.conversation_id
    history = chat.client.get(f"/chat/{bob.conversation_id}/history", headers=headers).json()
    assert [m["content"] for m in history] == ["bob-question", "bob-answer"]
    for number in range(3):
        model.seen.clear()
        assert pick(bob.send(f"bob-{number}"), "error") == []
        assert "old-" not in str(model.seen)
        assert "bob-question" in str(model.seen) and "bob-answer" in str(model.seen)


def test_upgraded_conversation_keeps_its_context_and_history(chat, model):
    model.script = ["first-answer", "second-answer"]
    chat.send("first-question")
    chat.send("second-question")
    history = f"/chat/{chat.conversation_id}/history"
    before = chat.client.get(history, headers=chat.headers).json()
    downgrade_conversations(engine)
    migrate(engine)
    migrate(engine)
    assert chat.client.get(history, headers=chat.headers).json() == before
    model.seen.clear()
    chat.send("third-question")
    assert [m.content for m in model.seen[0][1:]] == [
        "first-question", "first-answer", "second-question", "second-answer", "third-question"]


def test_upgrade_retires_an_open_card_with_a_clear_message(chat, model, workspace):
    model.script = [[append_line("c1", "a.log")], "ok", [append_line("c2", "b.log")]]
    card = chat.card()
    downgrade_conversations(engine)
    migrate(engine)
    assert chat.pending() is None
    response = chat.decide(card)
    assert response.status_code == 409
    assert "updated" in response.json()["detail"] and "was not run" in response.json()["detail"]
    assert pick(chat.send("hello"), "error") == []
    current = chat.card("again")
    migrate(engine)  # An upgraded database keeps its open cards and state.
    parse(chat.decide(current))
    assert (runs(workspace, "a.log"), runs(workspace, "b.log")) == (0, 1)


def test_migration_deletes_state_of_conversations_that_no_longer_exist(chat, model):
    model.script = [[append_line("c1", "a.log")]]
    chat.card()
    kept = stored(chat.conversation_id)
    with SessionLocal() as db:
        for row_model in CHECKPOINT_MODELS:
            row = db.query(row_model).first()
            values = {c.name: getattr(row, c.name) for c in row_model.__table__.columns}
            db.add(row_model(**{**values, "thread_id": "999"}))
        db.commit()
    migrate(engine)
    assert stored(999) == [0, 0, 0, 0]
    assert stored(chat.conversation_id) == kept


def test_deleted_id_is_not_given_out_again_after_the_upgrade(chat):
    chat.send()
    downgrade_conversations(engine)
    migrate(engine)
    chat.conversation_id = None
    chat.send()
    newest = chat.conversation_id
    assert delete(chat, newest) == 204
    chat.conversation_id = None
    chat.send()
    assert chat.conversation_id > newest


def test_conversation_without_identity_is_refused_until_migrated(chat, model):
    """An older release running after a rollback writes rows without a thread id."""
    model.script = [[append_line("c1", "a.log")]]
    card = chat.card()
    with SessionLocal() as db:
        db.query(Conversation).update({"thread_id": None})
        db.commit()
    model.seen.clear()
    assert chat.post().status_code == 503
    assert chat.decide(card).status_code == 503
    assert model.seen == []
    migrate(engine)
    assert pick(chat.send(), "error") == []
