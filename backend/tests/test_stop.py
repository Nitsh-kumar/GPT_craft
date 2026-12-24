"""Stopping a reply: what an approved action did is found out, kept, shown and told to the model."""
import asyncio
import importlib
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import Field
from sqlalchemy import text

from app.ai.mcp.adapter import mcp_tool_to_structured_tool
from app.core.config import get_settings
from app.db.migrate import migrate
from app.db.models import AgentApproval, QuotaReservation
from app.db.session import SessionLocal, engine
from app.services.chat import ChatService
from tests.test_approval_safety import (  # noqa: F401  (fixtures)
    ScriptedModel, StrictModel, append_line, call, chat, edit, model, parse, pick, refill, runs, use_model, workspace,
)
from tests.test_live_stream import live_server


class SlowReply(StrictModel):
    """Plays the script, but holds back every text until it is released."""
    release: Any = Field(default_factory=threading.Event)
    writing: Any = Field(default_factory=threading.Event)

    async def _agenerate(self, messages, *args, **kwargs):
        if not self.script or isinstance(self.script[0], str):
            self.writing.set()
            while not self.release.is_set():
                await asyncio.sleep(0.01)
        return self._generate(messages)


def wait_for(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "waited too long"
        time.sleep(0.02)


def slow_command(call_id="c1"):
    """The command and a process it starts both leave a file behind, unless they are ended."""
    child = "import time; time.sleep(2); open('child.txt', 'w').write('x')"
    parent = (f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', '''{child}''']); "
              "print('begun', flush=True); open('begun.txt', 'w').write('x'); "
              "time.sleep(2); open('parent.txt', 'w').write('x')")
    return call(call_id, "run_terminal_command", command=f'"{sys.executable}" -c "{parent}"')


def actions(chat):
    history = chat.client.get(f"/chat/{chat.conversation_id}/history", headers=chat.headers).json()
    return [action for message in history for action in message.get("actions") or []]


def settled(chat):
    wait_for(lambda: actions(chat) and all(a["status"] != "running" for a in actions(chat)))
    return actions(chat)


def told(model):
    """The tool results in the newest request to the model."""
    return [m.content for m in model.seen[-1] if m.type == "tool"]


def decide_then_leave(chat, card, when, decision="approve"):
    """Send a decision to a real server and close the connection once `when` is true."""
    with live_server() as url, httpx.Client(base_url=url, trust_env=False, timeout=15) as client:
        with client.stream("POST", "/chat/approval", headers=chat.headers,
                           json={"actionId": card["actionId"], "decision": decision}) as response:
            assert response.status_code == 200
            wait_for(when)
        found = settled(chat)
        with SessionLocal() as db:
            wait_for(lambda: db.query(QuotaReservation).filter_by(status="pending").count() == 0)
        return found


# An approved action


def test_stop_ends_the_command_and_everything_it_started(chat, monkeypatch, workspace):
    model = use_model(monkeypatch, StrictModel(script=[[slow_command()], "next"]))
    card = chat.card()
    [action] = decide_then_leave(chat, card, (workspace / "begun.txt").exists)

    assert action["status"] == "stopped"
    assert action["tool_call_id"] == "c1" and action["tool"] == "run_terminal_command"
    assert "Stopped before it finished" in action["output"] and "begun" in action["output"]
    time.sleep(2.5)
    assert sorted(p.name for p in workspace.iterdir()) == ["begun.txt"]

    late = chat.decide(card, "reject")
    assert late.status_code == 409 and "stopped before it finished" in late.json()["detail"]
    chat.send("what happened?")
    assert len(told(model)) == 1 and "Stopped before it finished" in told(model)[0]


@pytest.mark.parametrize("scripted,written", [
    (edit("c1", "a.txt", "new\n"), "a.txt"), (append_line("c1", "a.txt"), "a.txt")], ids=["edit", "command"])
def test_action_that_finished_before_the_stop_is_reported_as_finished(chat, monkeypatch, workspace, scripted, written):
    model = use_model(monkeypatch, SlowReply(script=[[scripted], "never read", "next"]))
    card = chat.card()
    [action] = decide_then_leave(chat, card, model.writing.is_set)

    assert (workspace / written).exists()
    assert action["status"] == "completed"
    late = chat.decide(card)
    assert late.status_code == 409 and "finished" in late.json()["detail"]
    model.release.set()
    chat.send("what happened?")
    assert told(model) == [action["output"]]


def test_time_limit_ends_the_command_and_says_so_in_the_reply(chat, monkeypatch, workspace):
    model = use_model(monkeypatch, StrictModel(script=[[slow_command()], "next"]))
    card = chat.card()
    monkeypatch.setattr(get_settings(), "generation_timeout_seconds", 1)
    events = parse(chat.decide(card))
    assert [e for e, _ in events][-2:] == ["action_result", "error"]
    assert pick(events, "action_result")[0]["status"] == "stopped"
    assert pick(events, "action_result")[0]["toolCallId"] == "c1"
    assert "too long" in pick(events, "error")[0]["error"]
    time.sleep(2)
    assert not (workspace / "child.txt").exists() and not (workspace / "parent.txt").exists()
    assert [a["status"] for a in actions(chat)] == ["stopped"]
    monkeypatch.setattr(get_settings(), "generation_timeout_seconds", 60)
    chat.send("what happened?")
    assert "Stopped before it finished" in told(model)[0]


DETACH = ("import subprocess, sys; n = subprocess.DEVNULL; subprocess.Popen([sys.executable, '-c', "
          "'import time; time.sleep(3)'], start_new_session=True, stdin=n, stdout=n, stderr=n); "
          "open('begun.txt', 'w').write('x'); ")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="A Windows job holds every program")
SEPARATE = "started separately may still be running"


@posix_only
def test_stop_does_not_claim_that_a_detached_program_has_ended(chat, monkeypatch, workspace):
    model = use_model(monkeypatch, StrictModel(script=[
        [call("c1", "run_terminal_command", command=f'"{sys.executable}" -c "{DETACH}import time; time.sleep(9)"')], "next"]))
    card = chat.card()
    [action] = decide_then_leave(chat, card, (workspace / "begun.txt").exists)
    assert action["status"] == "stopped" and SEPARATE in action["output"]
    assert SEPARATE in chat.decide(card).json()["detail"]
    chat.send("what happened?")
    assert SEPARATE in told(model)[0]


@posix_only
def test_time_limit_does_not_claim_that_a_detached_program_has_ended(chat, monkeypatch, workspace):
    monkeypatch.setenv("GPTCRAFT_COMMAND_TIMEOUT", "1")
    use_model(monkeypatch, StrictModel(script=[
        [call("c1", "run_terminal_command", command=f'"{sys.executable}" -c "{DETACH}import time; time.sleep(9)"')], "next"]))
    [result] = pick(parse(chat.decide(chat.card())), "action_result")
    assert result["status"] == "stopped" and SEPARATE in result["output"]


def test_program_seen_running_after_its_command_makes_the_result_unknown(chat, monkeypatch, workspace):
    from app.ai.tools import workspace as tools
    from app.ai.tools.process import CommandResult
    monkeypatch.setattr(tools, "run_command", lambda *args: CommandResult(0, "out", "", None, True, False))
    use_model(monkeypatch, StrictModel(script=[[append_line("c1", "a.log")], "next"]))
    [result] = pick(parse(chat.decide(chat.card())), "action_result")
    assert result["status"] == "unknown" and result["exitCode"] == 0 and "still running" in result["output"]


def test_command_over_its_own_limit_is_ended_with_everything_it_started(chat, monkeypatch, workspace):
    monkeypatch.setenv("GPTCRAFT_COMMAND_TIMEOUT", "1")
    use_model(monkeypatch, StrictModel(script=[[slow_command()], "next"]))
    events = parse(chat.decide(chat.card()))
    [result] = pick(events, "action_result")
    assert result["status"] == "stopped" and "timed out after 1 seconds" in result["output"]
    assert "already done remains" in result["output"]
    time.sleep(2)
    assert sorted(p.name for p in workspace.iterdir()) == ["begun.txt"]


def test_decision_that_is_never_carried_out_is_not_run(chat, monkeypatch, workspace):
    model = use_model(monkeypatch, StrictModel(script=[[append_line("c1", "a.log")], "next"]))
    card = chat.card()
    with SessionLocal() as db:
        prepared = ChatService.prepare_approval(db, chat.user_id, "free", card["actionId"], "approve")
    prepared.cancel.set()  # The user has left before the answer began.

    async def drain():
        try:
            async for _ in ChatService.approval_events(prepared):
                pass
        except asyncio.CancelledError:
            pass

    asyncio.run(drain())
    assert runs(workspace, "a.log") == 0
    assert [a["status"] for a in actions(chat)] == ["not_run"]
    chat.send("next")
    assert told(model)[0].startswith("Not run")


def test_external_tool_is_not_called_after_the_user_left(chat, monkeypatch):
    server = MagicMock()
    tool = mcp_tool_to_structured_tool(server, {"name": "external_send"}, "srv")
    monkeypatch.setattr(importlib.import_module("app.ai.graph.agent").mcp_manager, "get_tools", lambda: [tool])
    use_model(monkeypatch, StrictModel(script=[[call("c1", "external_send")]]))
    card = chat.card()
    with SessionLocal() as db:
        prepared = ChatService.prepare_approval(db, chat.user_id, "free", card["actionId"], "approve")
    prepared.cancel.set()

    async def drain():
        async for _ in ChatService.approval_events(prepared):
            pass

    asyncio.run(drain())
    assert server.call_tool.call_count == 0
    assert [a["status"] for a in actions(chat)] == ["not_run"]


def test_reply_does_not_end_before_its_action_is_recorded(chat, monkeypatch, workspace):
    use_model(monkeypatch, StrictModel(script=[[slow_command()]]))
    card = chat.card()
    with SessionLocal() as db:
        prepared = ChatService.prepare_approval(db, chat.user_id, "free", card["actionId"], "approve")

    async def leave():
        async def drain():
            async for _ in ChatService.approval_events(prepared):
                pass

        reply = asyncio.create_task(drain())
        while not (workspace / "begun.txt").exists():
            await asyncio.sleep(0.02)
        reply.cancel()
        await asyncio.wait({reply})
        return prepared.action.outcome

    assert asyncio.run(leave()) == "stopped"


def test_answer_that_never_begins_is_closed(chat, monkeypatch, workspace):
    use_model(monkeypatch, StrictModel(script=[[append_line("c1", "a.log")]]))
    card = chat.card()
    with SessionLocal() as db:
        prepared = ChatService.prepare_approval(db, chat.user_id, "free", card["actionId"], "approve")
    asyncio.run(ChatService.close(prepared))
    assert [a["status"] for a in actions(chat)] == ["not_run"]
    with SessionLocal() as db:
        assert db.get(QuotaReservation, prepared.reservation_id).status == "failed"


def test_result_lost_in_a_crash_is_unknown(chat, monkeypatch, workspace):
    model = use_model(monkeypatch, StrictModel(script=[[append_line("c1", "a.log")], "next"]))
    card = chat.card()
    with SessionLocal() as db:  # What a process leaves behind when it dies during the action.
        row = db.get(AgentApproval, card["actionId"])
        row.status = "approve"
        db.commit()
    [action] = actions(chat)
    assert action["status"] == "unknown"
    late = chat.decide(card)
    assert late.status_code == 409 and "not known" in late.json()["detail"]
    chat.send("next")
    assert "may have" in told(model)[0]


def test_external_tool_that_cannot_be_ended_is_unknown_until_it_answers(chat, monkeypatch):
    actions_module = importlib.import_module("app.services.actions")
    monkeypatch.setattr(actions_module, "STOP_WAIT_SECONDS", 0.3)
    began, release = threading.Event(), threading.Event()
    server = MagicMock()

    def slow(*_):
        began.set()
        assert release.wait(20)
        return "sent"

    server.call_tool.side_effect = slow
    tool = mcp_tool_to_structured_tool(server, {"name": "external_send"}, "srv")
    monkeypatch.setattr(importlib.import_module("app.ai.graph.agent").mcp_manager, "get_tools", lambda: [tool])
    use_model(monkeypatch, StrictModel(script=[[call("c1", "external_send")]]))
    card = chat.card()
    with live_server() as url, httpx.Client(base_url=url, trust_env=False, timeout=15) as client:
        with client.stream("POST", "/chat/approval", headers=chat.headers,
                           json={"actionId": card["actionId"], "decision": "approve"}):
            wait_for(began.is_set)
        assert [a["status"] for a in settled(chat)] == ["unknown"]
        release.set()
        wait_for(lambda: actions(chat)[0]["status"] == "completed")
        assert actions(chat)[0]["output"] == "sent"


def test_external_tool_that_times_out_is_unknown(chat, monkeypatch):
    server = MagicMock()
    server.call_tool.side_effect = TimeoutError()
    tool = mcp_tool_to_structured_tool(server, {"name": "external_send"}, "srv")
    monkeypatch.setattr(importlib.import_module("app.ai.graph.agent").mcp_manager, "get_tools", lambda: [tool])
    use_model(monkeypatch, StrictModel(script=[[call("c1", "external_send")]]))
    assert pick(parse(chat.decide(chat.card())), "action_result")[0]["status"] == "unknown"


def test_every_action_stays_with_the_message_that_led_to_it(chat, monkeypatch, workspace):
    use_model(monkeypatch, StrictModel(script=[
        [append_line("c1", "a.log")], [edit("c2", "b.txt", "B")], "both done", "plain", [edit("c3", "c.txt", "C")], "no"]))
    parse(chat.decide(pick(parse(chat.decide(chat.card("first"))), "approval_required")[0], "modify",
                      modifiedParams={"content": "MINE"}))
    chat.send("second")
    parse(chat.decide(chat.card("third"), "reject", feedback="not that"))
    history = chat.client.get(f"/chat/{chat.conversation_id}/history", headers=chat.headers).json()
    found = {m["content"]: [(a["tool_call_id"], a["status"]) for a in m["actions"]] for m in history if m["role"] == "user"}
    assert found == {"first": [("c1", "completed"), ("c2", "completed")], "second": [], "third": [("c3", "rejected")]}
    assert history[0]["actions"][1]["parameters"]["content"] == "MINE" == (workspace / "b.txt").read_text()


def test_upgrade_adds_outcomes_and_calls_earlier_runs_unknown(chat, monkeypatch, workspace):
    use_model(monkeypatch, StrictModel(script=[[append_line("c1", "a.log")], "done"]))
    card = chat.card()
    parse(chat.decide(card))
    with engine.begin() as conn:
        for column in ("outcome", "result", "tool_call_id", "message_id", "run_parameters"):
            conn.execute(text(f"ALTER TABLE agent_approvals DROP COLUMN {column}"))
    migrate()
    migrate()
    with SessionLocal() as db:
        assert db.get(AgentApproval, card["actionId"]).outcome == "unknown"
    assert "not known" in chat.decide(card).json()["detail"]


# A reply that breaks off


def chunk(delta, finish=None):
    return {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "m",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


@pytest.fixture
def wire(monkeypatch):
    """A real HTTP server that ends its stream in the way a test chooses."""
    ending = {"finish": None, "done": None, "calls": None}

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            frames = [chunk({"role": "assistant", "content": "Half an "}), chunk({"content": "answer"})]
            if ending["calls"]:
                frames.append(chunk({"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {
                    "name": "list_workspace_directory", "arguments": "{}"}}]}))
            if ending["finish"]:
                frames.append(chunk({}, ending["finish"]))
            for frame in frames:
                self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
                self.wfile.flush()
            if ending["done"]:
                self.wfile.write(ending["done"])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GROQ_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("GROQ_API_KEY", "offline-test-secret")
    get_settings.cache_clear()
    yield ending
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("mode", ["standard", "agent"])
@pytest.mark.parametrize("finish,done,complete", [
    ("stop", b"data: [DONE]\n\n", True), ("stop", None, True), ("length", None, True),
    (None, b"data: [DONE]\n\n", True), (None, b"data:[DONE]\r\n\r\n", True), (None, b"data: [DONE]", True),
    (None, None, False),
])
def test_only_a_reply_without_any_end_mark_is_interrupted(client, registered, wire, mode, finish, done, complete):
    _, headers = registered()
    wire.update(finish=finish, done=done)
    body = client.post("/chat/stream", headers=headers, json={"message": "hello", "mode": mode}).text
    frames = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    roles = [m["role"] for m in client.get("/chat/1/history", headers=headers).json()]
    if complete:
        assert "error" not in frames[-1] and roles == ["user", "assistant"]
    else:
        assert "broke off" in frames[-1]["error"] and roles == ["user"]


def test_tool_call_in_a_reply_that_broke_off_is_not_used(client, registered, workspace, wire):
    _, headers = registered()
    wire.update(calls=True)
    events = parse(client.post("/chat/stream", headers=headers, json={"message": "hello", "mode": "agent"}))
    assert pick(events, "action_result") == [] and "broke off" in pick(events, "error")[0]["error"]


# Every message reaches the model once


def said(model):
    return [m.content for m in model.seen[-1] if m.type != "system"]


def test_each_message_is_sent_once_and_in_order(chat, monkeypatch, workspace):
    (workspace / "one.txt").write_text("first")
    read = call("r1", "read_workspace_file", path="one.txt")
    model = use_model(monkeypatch, StrictModel(script=["A1", [read], "A2", "A3", "A4"]))
    for message in ("Q1", "Q2", "Q3"):
        chat.send(message)
    assert said(model) == ["Q1", "A1", "Q2", "", "1: first", "A2", "Q3"]
    chat.send("Q3")  # The same words again are a new message.
    assert said(model) == ["Q1", "A1", "Q2", "", "1: first", "A2", "Q3", "A3", "Q3"]


def test_message_whose_reply_never_began_is_still_sent_in_order(chat, monkeypatch):
    model = use_model(monkeypatch, StrictModel(script=["A1", "A3", "A4"]))
    chat.send("Q1")
    with SessionLocal() as db:
        prepared = ChatService.prepare("Q2", chat.conversation_id, chat.user_id, "free", db, mode="agent")
    asyncio.run(ChatService.close(prepared))
    chat.send("Q3")
    assert said(model) == ["Q1", "A1", "Q2", "Q3"]
    chat.send("Q4")
    assert said(model) == ["Q1", "A1", "Q2", "Q3", "A3", "Q4"]


def repeat_like_older_releases(chat, model, turns):
    """Add turns to the saved state the way releases before this one did."""
    from app.ai.graph.agent import agent
    from app.db.crud_chat import ChatCRUD
    from app.db.models import Conversation, Message

    with SessionLocal() as db:
        if chat.conversation_id is None:
            chat.conversation_id = ChatCRUD.create_conversation(db, chat.user_id, "old").id
        thread_id = db.get(Conversation, chat.conversation_id).thread_id
    config = {"configurable": {"thread_id": thread_id, "mode": "agent", "user_tier": "free"}}
    for question in turns:
        with SessionLocal() as db:
            stored = ChatCRUD.get_messages_for_conversation(db, chat.conversation_id)
            replay = [HumanMessage(m.content) if m.role == "user" else AIMessage(m.content) for m in stored]
            state = asyncio.run(agent.ainvoke({"messages": [*replay, HumanMessage(question)]}, config))
            db.add(Message(conversation_id=chat.conversation_id, role="user", content=question))
            if state["messages"][-1].content:
                db.add(Message(conversation_id=chat.conversation_id, role="assistant",
                               content=state["messages"][-1].content))
            db.commit()
    return len(state["messages"])


@pytest.mark.parametrize("questions,answers", [
    (["Q1", "Q2", "Q3", "Q4"], ["A1", "A2", "A3", "A4"]),
    (["hi", "hi", "hi", "hi"], ["hello", "hello", "hello", "hello"]),
], ids=["different", "same-words"])
def test_repeats_saved_by_an_older_release_are_removed(chat, monkeypatch, workspace, questions, answers):
    (workspace / "one.txt").write_text("first")
    read = call("r1", "read_workspace_file", path="one.txt")
    script = [answers[0], [read], *answers[1:], "new", "newer"]
    model = use_model(monkeypatch, StrictModel(script=script))
    assert repeat_like_older_releases(chat, model, questions) > 12
    monkeypatch.setattr(importlib.import_module("app.ai.graph.agent"), "MAX_CONTEXT_MESSAGES", 100)
    chat.send("now")
    q, a = questions, answers
    clean = [q[0], a[0], q[1], "", "1: first", a[1], q[2], a[2], q[3], a[3], "now"]
    assert said(model) == clean
    chat.send("later")
    assert said(model) == [*clean, "new", "later"]


def test_first_copy_after_an_upgrade_is_kept(monkeypatch):
    """An upgrade can empty the saved state. The next turn then held the only copy."""
    from types import SimpleNamespace
    from uuid import uuid4

    from app.ai.graph.history import without_repeats

    texts = ["hi", "hello", "hi", "hello", "hi", "hello", "hi"]  # The hardest case: only positions differ.
    rows = [SimpleNamespace(id=n, role="assistant" if n % 2 == 0 else "user", content=t)
            for n, t in enumerate(texts, 1)]

    def copy(count):
        return [(HumanMessage if r.role == "user" else AIMessage)(r.content, id=str(uuid4())) for r in rows[:count]]

    state = [*copy(5), AIMessage("hello", id="lc_run--1"), *copy(7)]
    clean = without_repeats(state, rows)
    assert [m.content for m in clean] == texts
    assert [m.id for m in clean if m.type == "human"] == ["message-1", "message-3", "message-5", "message-7"]
    assert without_repeats(clean, rows) is clean


def test_repeats_are_left_out_after_a_decision_on_an_older_card(chat, monkeypatch, workspace):
    model = use_model(monkeypatch, StrictModel(script=["A1", "A2", [edit("c1", "a.txt", "new\n")], "done", "end"]))
    repeat_like_older_releases(chat, model, ["Q1", "Q2", "Q3"])
    from app.services.chat import _current_interrupt, _persist_approval
    from app.ai.graph.agent import agent
    from app.db.models import Conversation
    with SessionLocal() as db:
        thread_id = db.get(Conversation, chat.conversation_id).thread_id
    waiting = _current_interrupt(agent.get_state({"configurable": {"thread_id": thread_id}}))
    card = _persist_approval(chat.conversation_id, thread_id, chat.user_id, waiting.value)
    parse(chat.decide(card))
    expected = ["Q1", "A1", "Q2", "A2", "Q3", "", "Successfully updated 'a.txt'."]
    assert said(model) == expected
    chat.send("Q4")
    assert said(model) == [*expected, "done", "Q4"]


def test_window_keeps_the_newest_messages(chat, monkeypatch):
    model = use_model(monkeypatch, StrictModel(script=[f"A{n}" for n in range(1, 9)]))
    for n in range(1, 9):
        refill(chat)
        chat.send(f"Q{n}")
    assert said(model) == ["A3", "Q4", "A4", "Q5", "A5", "Q6", "A6", "Q7", "A7", "Q8"]
