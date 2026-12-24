"""What each request to the model holds, what it may cost, and which chat a reply belongs to."""
import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import Field

from app.core.config import get_settings
from app.db.crud_chat import ChatCRUD
from app.db.crud_token import AssistantReply, TokenUsageCRUD, utc_now
from app.db.models import AgentApproval, Conversation, DailyQuota, QuotaReservation
from app.db.session import SessionLocal, engine
from tests.test_approval_safety import (  # noqa: F401  (fixtures)
    Session, StrictModel, append_line, call, chat, model, parse, pick, refill, runs, use_model, workspace,
)

@pytest.fixture
def own_connections():
    """Close the extra connections of a parallel test. On SQLite, later tests that change
    tables could otherwise read an outdated list of columns from one of them."""
    yield
    engine.dispose()


TASK = "Compare the ten reports and tell me which one is wrong."


class MeteredModel(StrictModel):
    """Reports the usage it is given, call by call, and remembers the output limits it got."""
    usage: list[Any] = Field(default_factory=list)
    limits: list[Any] = Field(default_factory=list)
    finish: str = "stop"

    def _generate(self, messages, *args, **kwargs):
        self.limits.append(kwargs.get("max_tokens"))
        result = super()._generate(messages, *args, **kwargs)
        message = result.generations[0].message
        total = self.usage.pop(0) if self.usage else 10
        message.usage_metadata = total and {"input_tokens": total, "output_tokens": 0, "total_tokens": total}
        message.response_metadata = {"finish_reason": self.finish}
        return result


def reads(count, workspace, size=20, prefix="r"):
    for n in range(count):
        (workspace / f"{prefix}{n}.txt").write_text(f"{prefix}{n} " + "word " * (size // 5))
    return [[call(f"{prefix}{n}", "read_workspace_file", path=f"{prefix}{n}.txt")] for n in range(count)]


def sent(model, index=-1):
    return [m for m in model.seen[index] if m.type != "system"]


def system(model, index=-1):
    return next(m.content for m in model.seen[index] if m.type == "system")


def set_quota(chat, tokens):
    with SessionLocal() as db:
        db.query(DailyQuota).filter_by(user_id=chat.user_id).update(
            {"burst_count": 0, "requests_used": 0, "tokens_remaining": tokens})
        db.commit()


def quota(chat):
    with SessionLocal() as db:
        return db.get(DailyQuota, (chat.user_id, utc_now().date())).tokens_remaining


# The task stays in view


def test_long_task_keeps_its_request_and_the_newest_steps(chat, monkeypatch, workspace):
    model = use_model(monkeypatch, StrictModel(script=[*reads(12, workspace), "done"]))
    refill(chat)
    chat.send(TASK)
    assert len(model.seen) == 13
    for messages in range(13):
        window = sent(model, messages)
        assert [m.content for m in window if m.type == "human"] == [TASK]
        assert len(window) <= 10
    last = sent(model)
    assert last[0].content == TASK
    assert [m.tool_call_id for m in last if m.type == "tool"] == ["r8", "r9", "r10", "r11"]
    assert "8 earlier steps" in system(model)
    assert "earlier step" not in system(model, 3)


def test_long_results_do_not_push_out_the_request(chat, monkeypatch, workspace):
    from app.ai.graph.agent import MAX_CONTEXT_TOKENS
    from app.ai.graph.history import message_tokens

    # Eight long results in one reply are more than fits, so each is shortened.
    steps = reads(8, workspace, size=20_000)
    model = use_model(monkeypatch, StrictModel(script=[[step[0] for step in steps], "done"]))
    refill(chat)
    chat.send(TASK)
    request, *rest = sent(model)
    assert request.content == TASK
    assert [m.tool_call_id for m in rest[1:]] == [f"r{n}" for n in range(8)]
    assert sum(map(message_tokens, rest)) <= MAX_CONTEXT_TOKENS
    assert all("shortened" in m.content and f"r{n} word" in m.content for n, m in enumerate(rest[1:]))


def test_turn_after_an_approval_keeps_the_request(chat, monkeypatch, workspace):
    steps = [*reads(6, workspace), [append_line("c1", "a.log")], *reads(5, workspace, prefix="s"), "done"]
    model = use_model(monkeypatch, StrictModel(script=steps))
    refill(chat)
    card = chat.card(TASK)
    refill(chat)
    parse(chat.decide(card))
    assert len(model.seen) == 13
    for index in range(7, 13):
        window = sent(model, index)
        assert window[0].content == TASK and len(window) <= 10
    assert "c1" in [m.tool_call_id for m in sent(model, 7) if m.type == "tool"]
    assert "earlier steps" in system(model, 7)


def test_next_message_becomes_the_request_and_nothing_repeats(chat, monkeypatch, workspace):
    model = use_model(monkeypatch, StrictModel(script=[*reads(6, workspace), "done", "sure"]))
    refill(chat)
    chat.send(TASK)
    refill(chat)
    chat.send("Thanks. Which one again?")
    window = sent(model)
    assert window[-1].content == "Thanks. Which one again?"
    assert [m.tool_call_id for m in window if m.type == "tool"] == ["r2", "r3", "r4", "r5"]
    assert "Earlier messages" in system(model)
    ids = [m.id for m in window]
    assert len(ids) == len(set(ids)) <= 10


def test_window_is_bounded_in_size():
    from app.ai.graph.history import context_window, message_tokens

    long = "plain words " * 400
    messages = [HumanMessage(long, id="1"), AIMessage(long, id="2"), HumanMessage(long, id="3"),
                AIMessage(long, id="4"), HumanMessage("x " * 8000, id="5")]
    window = context_window(messages, 10, 3000)
    assert [m.id for m in window.messages] == ["3", "4", "5"]  # The request is whole and does not count.
    assert sum(message_tokens(m) for m in window.messages[:-1]) <= 3000
    assert (window.messages_left_out, window.steps_left_out) == (True, 0)


def test_calls_and_results_stay_together_when_steps_are_left_out():
    from app.ai.graph.history import context_window

    def step(name, *ids):
        return [AIMessage("", id=name, tool_calls=[call(i, "read_workspace_file") for i in ids]),
                *(ToolMessage(f"result {i}", tool_call_id=i) for i in ids)]

    messages = [HumanMessage("before"), HumanMessage("now"), *step("a", "1"), *step("b", "2", "3"), *step("c", "4")]
    window = context_window(messages, 6, 3000)
    assert [m.content for m in window.messages] == ["now", "", "result 2", "result 3", "", "result 4"]
    assert (window.messages_left_out, window.steps_left_out) == (True, 1)


# What a request may cost


@pytest.mark.parametrize("text,real", [
    # Counted with the public tokenizer that the GPT-OSS models are based on.
    ("All human beings are born free and equal in dignity and rights. They are endowed with reason and "
     "conscience and should act towards one another in a spirit of brotherhood.", 33),
    ("Все люди рождаются свободными и равными в своем достоинстве и правах. Они наделены разумом и "
     "совестью и должны поступать в отношении друг друга в духе братства.", 41),
    ("人人生而自由,在尊嚴和權利上一律平等。他們賦有理性和良心,並應以兄弟關係的精神相對待。", 40),
    ("すべての人間は、生まれながらにして自由であり、かつ、尊厳と権利とについて平等である。", 35),
    ("모든 인간은 태어날 때부터 자유로우며 그 존엄과 권리에 있어 동등하다.", 24),
    ("มนุษย์ทั้งหลายเกิดมามีอิสระและเสมอภาคกันในเกียรติศักดิ์และสิทธิ", 32),
    ("የሰው ልጅ ሁሉ ሲወለድ ነጻና በክብርና በመብትም እኩልነት ያለው ነው።", 79),
    ("def total(rows):\n    return sum(row['price'] * row.get('count', 1) for row in rows if row)\n", 27),
], ids=["english", "russian", "chinese", "japanese", "korean", "thai", "amharic", "code"])
def test_estimate_is_realistic_in_many_scripts(text, real):
    from app.ai.graph.tokens import text_tokens
    assert real * 0.9 <= text_tokens(text) <= real * 2.1


def test_chat_with_a_long_reply_can_continue(chat, monkeypatch):
    model = use_model(monkeypatch, MeteredModel(script=["This is a sentence. " * 200, "short"]))
    chat.send("Tell me everything")
    set_quota(chat, 4000)
    assert pick(chat.send("Thanks, and shorter?"), "done")
    assert model.limits[-1] is None  # The full length was available.


def test_little_quota_gives_a_shorter_answer_that_says_so(chat, monkeypatch):
    model = use_model(monkeypatch, MeteredModel(script=["An answer that stops in the", "An ans"], finish="length"))
    chat.send("hello")
    needed = newest_reservation(chat)
    set_quota(chat, needed - 300)
    events = parse(chat.post("hello"))
    limit = model.limits[-1]
    assert 512 <= limit < 1024
    assert "brief" in system(model)
    assert "quota was left" in "".join(e["token"] for e in pick(events, "token"))
    history = chat.client.get(f"/chat/{chat.conversation_id}/history", headers=chat.headers).json()
    assert "quota was left" in history[-1]["content"]
    set_quota(chat, 300)
    assert chat.post("hello").status_code == 402
    assert len(model.seen) == 2


def newest_reservation(chat):
    with SessionLocal() as db:
        return db.query(QuotaReservation).order_by(QuotaReservation.expires_at.desc()).first().reserved_tokens


def test_agent_turn_stops_when_the_quota_is_used_up(chat, monkeypatch, workspace):
    model = use_model(monkeypatch, MeteredModel(script=[*reads(9, workspace), "done"], usage=[1500] * 10))
    set_quota(chat, 5000)
    events = chat.send(TASK)
    [error] = pick(events, "error")
    assert error["status"] == 402 and "quota" in error["error"]
    # Each call was only made while its estimate still fitted, so the last one ended within the limit.
    assert 1 <= len(model.seen) <= 3
    assert quota(chat) == 5000 - 1500 * len(model.seen)
    with SessionLocal() as db:
        assert {r.unfunded_tokens for r in db.query(QuotaReservation)} <= {0, None}


def test_one_wrong_estimate_is_the_most_a_turn_can_overshoot(chat, monkeypatch, workspace):
    model = use_model(monkeypatch, MeteredModel(script=[*reads(9, workspace), "done"], usage=[9000] * 10))
    set_quota(chat, 5000)
    chat.send(TASK)
    assert len(model.seen) == 1
    assert quota(chat) == 0


def test_parallel_requests_share_one_quota(chat, monkeypatch, own_connections):
    class Waiting(MeteredModel):
        gate: Any = Field(default_factory=threading.Event)

        def _generate(self, *args, **kwargs):
            self.gate.wait(5)
            return super()._generate(*args, **kwargs)

    model = use_model(monkeypatch, Waiting())
    chat.client.get("/memory/preferences", headers=chat.headers)  # Creates the user's row once.
    set_quota(chat, 5000)
    with ThreadPoolExecutor(6) as pool:
        posts = [pool.submit(chat.post, "hello") for _ in range(6)]
        time.sleep(1)
        with SessionLocal() as db:
            open_now = [r.reserved_tokens for r in db.query(QuotaReservation).filter_by(status="pending")]
        assert sum(open_now) <= 5000 and quota(chat) == 5000 - sum(open_now)
        model.gate.set()
        codes = sorted(p.result().status_code for p in posts)
    assert set(codes) == {200, 402}
    assert len(model.seen) == codes.count(200) == len(open_now)


def test_a_reservation_grows_only_within_the_quota_and_while_it_is_open(chat, own_connections):
    from fastapi import HTTPException
    set_quota(chat, 1000)
    with SessionLocal() as db:
        first = TokenUsageCRUD.reserve(db, chat.user_id, "free", 300)
        second = TokenUsageCRUD.reserve(db, chat.user_id, "free", 300)
        with ThreadPoolExecutor(2) as pool:
            def grow(reservation):
                with SessionLocal() as own:
                    try:
                        return TokenUsageCRUD.extend(own, reservation, 600, at_least=600)
                    except HTTPException as exc:
                        return exc.status_code
            assert sorted(pool.map(grow, [first, second])) == [402, 600]
        assert quota(chat) == 100
        assert TokenUsageCRUD.extend(db, first, 100, at_least=100) >= 300  # Never shrinks.
        TokenUsageCRUD.finish(db, first, outcome="succeeded", tokens_used=50)
        TokenUsageCRUD.finish(db, second, outcome="succeeded", tokens_used=50)
        assert quota(chat) == 900
        with pytest.raises(RuntimeError):
            TokenUsageCRUD.extend(db, first, 700, at_least=700)


def test_finished_steps_are_paid_for_when_a_later_one_fails(chat, monkeypatch, workspace):
    script = [*reads(2, workspace), RuntimeError("provider down")]
    use_model(monkeypatch, MeteredModel(script=script, usage=[700, None]))
    set_quota(chat, 100_000)
    assert pick(chat.send(TASK), "error")
    spent = 100_000 - quota(chat)
    assert spent > 700  # The first step as reported, the second as estimated.


# Which chat a reply belongs to


@pytest.mark.parametrize("script", [[RuntimeError("provider down")], ["fine"]], ids=["failed", "answered"])
def test_agent_reply_names_its_chat_first(chat, monkeypatch, script):
    model = use_model(monkeypatch, StrictModel(script=[*script, "again"]))
    events = parse(chat.post("first"))
    name, start = events[0]
    assert name == "start"
    assert start["conversationId"] and start["modeUsed"] == "agent" and start["modelUsed"]
    assert "type" not in start
    chat.conversation_id = start["conversationId"]
    chat.send("second")
    assert [m.content for m in sent(model) if m.type == "human"] == ["first", "second"]
    listed = chat.client.get("/chat/conversations", headers=chat.headers).json()
    assert [c["id"] for c in listed] == [start["conversationId"]]


def test_reply_after_an_approval_begins_as_before(chat, monkeypatch, workspace):
    use_model(monkeypatch, StrictModel(script=[[append_line("c1", "a.log")], "done"]))
    events = parse(chat.decide(chat.card()))
    assert [name for name, _ in events] == ["action_result", "token", "done"]


def test_json_reply_in_agent_mode_is_unchanged(chat, monkeypatch):
    use_model(monkeypatch, StrictModel(script=["fine"]))
    reply = chat.client.post("/chat", headers=chat.headers, json={"message": "hello", "mode": "agent"})
    assert reply.status_code == 200 and reply.json()["response"] == "fine"


# A reply that did not finish normally


@pytest.fixture
def provider(monkeypatch):
    """A real HTTP server behind the real client. Each reply is a list of deltas and a finish reason."""
    script = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            streamed = json.loads(self.rfile.read(int(self.headers["Content-Length"]))).get("stream")
            deltas, reason = script.pop(0) if script else ([{"content": "fine"}], "stop")
            usage = {"prompt_tokens": 60, "completion_tokens": 40, "total_tokens": 100}
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if streamed else "application/json")
            self.end_headers()
            if not streamed:
                message = {"role": "assistant", **deltas[0]}
                self.wfile.write(json.dumps({"id": "c", "object": "chat.completion", "created": 1, "model": "m",
                    "usage": usage, "choices": [{"index": 0, "message": message, "finish_reason": reason}]}).encode())
                return
            for delta, end in [*((d, None) for d in deltas), ({}, reason)]:
                frame = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m",
                         "choices": [{"index": 0, "delta": delta, "finish_reason": end}]}
                if delta == {}:
                    frame["x_groq"] = {"id": "r", "usage": usage}
                self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GROQ_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("GROQ_API_KEY", "offline-test-secret")
    get_settings.cache_clear()
    yield script
    server.shutdown()
    server.server_close()


@pytest.fixture
def real_chat(client, registered, workspace, provider):
    data, headers = registered()
    session = Session(client, headers, data["user"]["id"])
    set_quota(session, 100_000)
    return session


def calling(*calls):
    return {"tool_calls": [{"index": i, "id": f"c{i}", "type": "function", "function": {"name": name, "arguments": args}}
                           for i, (name, args) in enumerate(calls)]}


READ = ("read_workspace_file", '{"path": "one.txt"}')
CUT = {
    "command": [("run_terminal_command", '{"rationale": "r", "command": "echo half')],
    "edit": [("edit_workspace_file", '{"path": "one.txt", "content": "half a li')],
    "read": [("list_workspace_directory", '{"path": "."')],
    "last-of-several": [READ, ("read_workspace_file", '{"path": "one.t')],
}


def nothing_was_used(chat, workspace, events):
    assert not {"action_call", "action_result", "approval_required", "done"} & {name for name, _ in events}
    assert "not run" in pick(events, "error")[0]["error"]
    assert (workspace / "one.txt").read_text() == "first"
    with SessionLocal() as db:
        assert db.query(AgentApproval).filter_by(status="pending").count() == 0
        assert db.query(QuotaReservation).filter_by(status="pending").count() == 0


@pytest.mark.parametrize("reason", ["length", "content_filter", None])
@pytest.mark.parametrize("calls", CUT.values(), ids=CUT)
def test_calls_of_a_cut_reply_are_never_used(real_chat, workspace, provider, calls, reason):
    (workspace / "one.txt").write_text("first")
    provider.append(([calling(*calls)], reason))
    events = parse(real_chat.post(TASK))
    nothing_was_used(real_chat, workspace, events)
    assert quota(real_chat) == 100_000 - 100
    real_chat.conversation_id = pick(events, "start")[0]["conversationId"]
    assert pick(real_chat.send("again"), "done")[0]["status"] == "completed"


def test_action_cut_for_lack_of_quota_says_so(real_chat, workspace, provider):
    (workspace / "one.txt").write_text("first")
    real_chat.send("hello")
    set_quota(real_chat, newest_reservation(real_chat) - 200)
    provider.append(([calling(*CUT["edit"])], "length"))
    real_chat.conversation_id = None
    events = parse(real_chat.post("hello"))
    nothing_was_used(real_chat, workspace, events)
    assert "quota" in pick(events, "error")[0]["error"]


def test_calls_of_a_cut_reply_after_an_approval_are_never_used(real_chat, workspace, provider):
    (workspace / "one.txt").write_text("first")
    line = append_line("c0", "a.log")
    provider += [([calling((line["name"], json.dumps(line["args"])))], "tool_calls"),
                 ([calling(*CUT["edit"])], "length")]
    card = real_chat.card()
    events = parse(real_chat.decide(card))
    assert [r["status"] for r in pick(events, "action_result")] == ["completed"]
    nothing_was_used(real_chat, workspace, [e for e in events if e[0] != "action_result"])
    assert runs(workspace, "a.log") == 1
    assert quota(real_chat) == 100_000 - 200
    assert pick(real_chat.send("again"), "done")[0]["status"] == "completed"


def test_complete_calls_are_announced_with_all_their_arguments(real_chat, workspace, provider):
    (workspace / "one.txt").write_text("first")
    first = calling(("read_workspace_file", '{"path": "on'))
    rest = {"tool_calls": [{"index": 0, "function": {"arguments": 'e.txt"}'}}]}
    provider.append(([first, rest], "tool_calls"))
    events = real_chat.send()
    assert [e["args"] for e in pick(events, "action_call")] == [{"path": "one.txt"}]
    assert [e["output"] for e in pick(events, "action_result")] == ["1: first"]


@pytest.mark.parametrize("reason", ["length", None])
def test_calls_of_a_cut_reply_that_was_not_streamed_are_never_used(provider, workspace, reason):
    from app.ai.graph.agent import ReplyCut, agent
    provider.append(([calling(("list_workspace_directory", "{}"))], reason))
    with pytest.raises(ReplyCut):
        asyncio.run(agent.ainvoke({"messages": [HumanMessage("go")]}, {"configurable": {"mode": "agent"}}))


@pytest.mark.parametrize("mode", ["standard", "agent"])
@pytest.mark.parametrize("reason,note", [("length", "maximum length"), ("content_filter", "ended early"), ("stop", None)])
def test_cut_answer_says_why(real_chat, provider, mode, reason, note):
    provider.append(([{"content": "Half a sen"}], reason))
    text = real_chat.post("hello", mode).text
    [reply] = [m["content"] for m in real_chat.client.get("/chat/1/history", headers=real_chat.headers).json()
               if m["role"] == "assistant"]
    assert (note in reply and note in text) if note else reply == "Half a sen"


def test_reply_cut_before_any_text_says_why(real_chat, provider):
    provider.append(([{"content": ""}], "length"))
    assert "maximum length" in pick(parse(real_chat.post("hello")), "error")[0]["error"]


# Parallel work in one chat


def test_decisions_messages_and_replies_in_one_chat_do_not_block_each_other(chat, monkeypatch, own_connections):
    monkeypatch.setattr(get_settings(), "chat_burst_limit", 100_000)
    set_quota(chat, 400_000)
    with SessionLocal() as db:
        conversation = Conversation(user_id=chat.user_id, title="x")
        db.add(conversation)
        db.commit()
        where = conversation.id, conversation.thread_id

    def work(worker):
        for turn in range(12):
            with SessionLocal() as db:
                action = f"a{worker}-{turn}"
                ChatCRUD.create_approval(db, action, *where, chat.user_id, "t", 2, {}, "")
                ChatCRUD.claim_approval(db, action, "approve")  # Same transaction as reserve().
                reservation = TokenUsageCRUD.reserve(db, chat.user_id, "hyper", 900)
            with SessionLocal() as db:
                ChatCRUD.start_turn(db, chat.user_id, "m", *where)
            with SessionLocal() as db:
                TokenUsageCRUD.finish(db, reservation, outcome="succeeded", tokens_used=700,
                                      assistant=AssistantReply(*where, "r", "m", "agent"))

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(work, range(8)))
    assert quota(chat) == 400_000 - 8 * 12 * 700
