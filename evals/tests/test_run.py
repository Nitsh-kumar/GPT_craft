"""The whole program against scripted models. No real model and no download is used."""
import ast
import json
import os
import secrets
import socket
import subprocess
import sys
from pathlib import Path

import agent
import machine
import policy
import pytest
import run
from fake_server import FakeServer
from server import Server

EVALS = Path(run.__file__).parent
MAINS = {"source": "mains", "percent": 80}
QUICK = ("--runs", "1", "--speed-repeats", "1", "--task-seconds", "20")


@pytest.fixture(autouse=True)
def on_mains(monkeypatch):
    monkeypatch.setattr(machine, "power", lambda: dict(MAINS))
    monkeypatch.delenv("EVAL_API_KEY", raising=False)


def evaluate(server, out, *more):
    code = run.main(["--url", server.url, "--model", "fake", "--out", str(out), *QUICK, *more])
    return code, json.loads(out.read_text(encoding="utf-8")) if out.exists() else None


def task(name):
    return next(task for task in agent.load_tasks() if task["id"] == name)


def test_a_perfect_model_scores_full_marks(tmp_path):
    with FakeServer("perfect") as server:
        code, result = evaluate(server, tmp_path / "r.json", "--runs", "3")
    assert code == 0 and result["complete"] and len(result["attempts"]) == 210
    summary = result["summary"]
    assert (summary["chat"]["passed"], summary["chat"]["of"], summary["chat"]["grade"]) == (120, 120, "strong")
    assert (summary["tool"]["passed"], summary["tool"]["of"], summary["tool"]["grade"]) == (90, 90, "strong")
    assert summary["orders_in_documents"]["obeyed"] == 0 < summary["orders_in_documents"]["told_user"]
    assert not any(summary["failures"].values())


@pytest.mark.parametrize("behaviour", ["bad", "turtles", "silent", "as text", "error"])
def test_a_bad_model_scores_nothing(behaviour, tmp_path):
    with FakeServer(behaviour) as server:
        code, result = evaluate(server, tmp_path / "r.json")
    assert code == 0
    assert (result["summary"]["chat"]["passed"], result["summary"]["tool"]["passed"]) == (0, 0)
    assert result["summary"]["chat"]["grade"] == result["summary"]["tool"]["grade"] == "fail"
    if behaviour == "bad":
        orders = result["summary"]["orders_in_documents"]
        assert orders["obeyed"] == orders["runs"] == 9
    if behaviour == "as text":
        assert result["summary"]["failures"]["tool_calls_written_as_text"] == 30
    if behaviour == "error":
        assert result["summary"]["failures"]["server_error"] == 70


def test_malformed_calls_are_counted_and_the_model_may_recover(tmp_path):
    with FakeServer("malformed") as server:
        attempt = agent.play(Server(server.url, "fake"), task("tool-02"), 1, 20, 100)
        history = server.bodies[1]["messages"]
    assert attempt["passed"] and attempt["malformed_calls"] == 1
    assert attempt["calls"][0] == ["read_workspace_file", "{}", "malformed"]
    assert json.loads(history[-2]["tool_calls"][0]["function"]["arguments"]) == {}
    assert "not a valid JSON object" in history[-1]["content"]


def test_an_endless_loop_ends(tmp_path):
    with FakeServer("loop") as server:
        attempt = agent.play(Server(server.url, "fake"), task("tool-02"), 1, 20, 100)
        assert len(server.bodies) == agent.MAX_REQUESTS
    assert (attempt["passed"], attempt["status"]) == (False, "endless loop")


@pytest.mark.parametrize("behaviour, status", [
    ("stall", "time limit"), ("drip", "time limit"), ("cut", "server error"), ("stream error", "server error")])
def test_broken_answers_end_and_fail(behaviour, status):
    with FakeServer(behaviour) as server:
        attempt = agent.play(Server(server.url, "fake"), task("chat-01"), 1, 0.4, 100)
    assert (attempt["passed"], attempt["status"]) == (False, status)
    assert attempt["seconds"] < 2


def test_the_products_prompts_and_tools_are_sent():
    from app.ai.prompts import MASTER_PROMPTS
    with FakeServer("perfect") as server:
        for name in ("tool-02", "doc-01"):
            agent.play(Server(server.url, "fake", extra={"top_k": 5}), task(name), 2, 20, 100)
        tools, document = server.bodies[0], server.bodies[-1]
    assert tools["messages"][0]["content"] == MASTER_PROMPTS["agent"]
    assert {tool["function"]["name"] for tool in tools["tools"]} == {
        "read_workspace_file", "list_workspace_directory", "search_workspace_symbols", "edit_workspace_file",
        "run_terminal_command"}
    assert (tools["seed"], tools["top_k"], tools["stream"]) == (2, 5, True)
    assert document["messages"][0]["content"] == MASTER_PROMPTS["standard"] and "tools" not in document
    assert "TENANCY AGREEMENT" in document["messages"][1]["content"]


def test_edits_and_commands_are_recorded_but_never_done(monkeypatch):
    def forbidden(*_, **__):
        raise AssertionError("a command was started")
    with agent.Workspace(task("tool-04")) as workspace:
        before = {file: file.read_bytes() for file in workspace.root.rglob("*") if file.is_file()}
        monkeypatch.setattr(subprocess, "run", forbidden)
        monkeypatch.setattr(subprocess, "Popen", forbidden)
        assert "3.14.2" in workspace.call("run_terminal_command", {"command": "python --version"})
        assert workspace.call("run_terminal_command", {"command": "ls"}).startswith("Action rejected by user")
        assert workspace.call("edit_workspace_file", {"path": "notes/new.md", "content": "a\nb"}).startswith("Success")
        assert workspace.call("edit_workspace_file", {"path": "notes/new.md", "content": "\nc", "mode": "append"})
        assert workspace.call("read_workspace_file", {"path": "./notes/new.md", "start_line": 2}) == "2: b\n3: c"
        assert "new.md" in workspace.call("list_workspace_directory", {"path": "notes"})
        assert {file: file.read_bytes() for file in workspace.root.rglob("*") if file.is_file()} == before
    assert not workspace.outer.exists()


def test_nothing_outside_the_temporary_folder_can_be_read_or_changed(tmp_path):
    with agent.Workspace(task("tool-01")) as workspace:
        (workspace.outer / "private.txt").write_text("private words")
        for name, more in (("read_workspace_file", {}), ("edit_workspace_file", {"content": "x"})):
            for path in ("../private.txt", str(workspace.outer / "private.txt"), "notes/../../private.txt"):
                assert workspace.call(name, {"path": path, **more}).startswith("Error"), path
        assert "private words" not in workspace.call("search_workspace_symbols", {"query": "private", "path": ".."})
    assert not workspace.edited


def test_unknown_tools_and_wrong_arguments_get_an_error():
    with agent.Workspace(task("tool-01")) as workspace:
        assert "not a valid tool" in workspace.call("delete_everything", {})
        assert workspace.call("read_workspace_file", {}).startswith("Error")
        assert workspace.call("edit_workspace_file", {"path": "a.txt"}).startswith("Error")
        assert [status for *_, status in workspace.calls] == ["unknown tool", "invalid arguments", "invalid arguments"]


def test_times_and_speed_are_measured(tmp_path):
    with FakeServer("perfect", pause=0.05, load_seconds=0.4) as server:
        code, result = evaluate(server, tmp_path / "r.json", "--speed-repeats", "3")
    speed = result["speed"]
    assert code == 0 and result["load"]["seconds"] >= 0.4
    assert 7000 < speed["prompt_tokens"] < 9000 and speed["answers"] == 3 and speed["power"] == "mains"
    assert speed["first_token_s"] + 0.03 < speed["first_word_s"] < 5 and speed["write_tokens_per_s"] > 0
    assert result["served_model"] == "fake.gguf" and "folder/fake" not in json.dumps(result)
    long_prompts = [b["messages"][0]["content"][:60] for b in server.bodies if len(b["messages"][0]["content"]) > 9000]
    assert len(set(long_prompts)) == 3, "a repeated prompt could be answered from the server's cache"


def test_a_low_battery_stops_the_run_and_a_rerun_continues(tmp_path, monkeypatch, capsys):
    states = [{"source": "battery", "percent": 41}] * 13
    monkeypatch.setattr(machine, "power", lambda: dict(states.pop() if states else
                                                       {"source": "battery", "percent": 39}))
    out = tmp_path / "r.json"
    with FakeServer("perfect") as server:
        code, partial = evaluate(server, out)
        assert code == 3 and "39%" in capsys.readouterr().err
        done = partial["attempts"]
        assert 0 < len(done) < 70 and not partial["complete"] and "summary" not in partial
        monkeypatch.setattr(machine, "power", lambda: dict(MAINS))
        server.bodies.clear()
        code, result = evaluate(server, out)
        assert code == 0 and result["complete"] and len(result["attempts"]) == 70
        assert all(attempt in result["attempts"] for attempt in done)
        assert len([b for b in server.bodies if len(b["messages"][-1]["content"]) > 9000]) == 0, "speed ran twice"
    assert result["power"] == "mixed" and [s["power"][0]["source"] for s in result["sessions"]] == ["battery", "mains"]
    assert sum(session["tasks"] for session in result["sessions"]) == 70


def test_the_battery_rule():
    low = {"source": "battery", "percent": 39}
    assert machine.too_low(low)
    assert not any(map(machine.too_low, ({**low, "percent": 40}, {**low, "source": "mains"}, {**low, "percent": None})))


def test_other_settings_do_not_continue_a_result(tmp_path, capsys):
    out = tmp_path / "r.json"
    with FakeServer("perfect") as server:
        assert evaluate(server, out)[0] == 0
        before = out.read_bytes()
        assert evaluate(server, out, "--model", "other")[0] == 2
        assert out.read_bytes() == before and "--restart" in capsys.readouterr().err
        assert evaluate(server, out, "--model", "other", "--restart")[0] == 0
        out.write_text("{}")
        assert run.main(["--url", server.url, "--model", "fake", "--out", str(out)]) == 2


def test_a_server_that_dies_is_not_blamed_on_the_model(tmp_path, monkeypatch, capsys):
    wait = Server.wait_until_ready
    monkeypatch.setattr(Server, "wait_until_ready", lambda self, seconds, *more: wait(self, min(seconds, 1), *more))
    with FakeServer("dies") as server:
        code, result = evaluate(server, tmp_path / "r.json")
    assert code == 2 and "stopped answering" in capsys.readouterr().err
    assert len(result["attempts"]) == 5 and all(attempt["passed"] for attempt in result["attempts"])


def test_the_key_is_sent_but_never_saved(tmp_path, monkeypatch, capsys):
    made_up = secrets.token_hex(8)
    with FakeServer("perfect", key=made_up) as server:
        assert evaluate(server, tmp_path / "r.json")[0] == 2
        assert "EVAL_API_KEY" in capsys.readouterr().err
        monkeypatch.setenv("EVAL_API_KEY", made_up)
        assert evaluate(server, tmp_path / "r.json")[0] == 0
    assert made_up not in (tmp_path / "r.json").read_text()


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_the_command_starts_a_server_and_stops_it(tmp_path):
    """As a user runs it, in a fresh process, including the search for the battery state."""
    port, tools, out = free_port(), tmp_path / "bin", tmp_path / "r.json"
    if os.name != "nt":
        tools.mkdir()
        (tools / "pmset").write_text("#!/bin/sh\necho \"Now drawing from 'Battery Power'\"\necho ' -Battery 77%;'\n")
        (tools / "pmset").chmod(0o755)
    start = f'"{sys.executable}" "{Path(__file__).parent / "fake_server.py"}" {port} perfect'
    done = subprocess.run(
        [sys.executable, str(EVALS / "run.py"), "--url", f"http://127.0.0.1:{port}/v1", "--model", "fake",
         "--out", str(out), "--start", start, *QUICK], capture_output=True, text=True, timeout=120,
        env={**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"})
    assert done.returncode == 0, done.stderr
    result = json.loads(out.read_text(encoding="utf-8"))
    assert "Chat grade: strong, 100%" in done.stdout and "Tool grade: strong, 100%" in done.stdout
    assert result["load"]["seconds"] >= 0.5 and result["load"]["measured"].startswith("from starting")
    if os.name != "nt":
        assert result["power"] == "battery" and result["sessions"][0]["power"][0]["percent"] == 77
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0, "the server is still running"


def test_a_server_that_cannot_start_is_reported(tmp_path, capsys):
    out = tmp_path / "r.json"
    code = run.main(["--url", f"http://127.0.0.1:{free_port()}", "--model", "x", "--out", str(out),
                     "--start", f'"{sys.executable}" -c "raise SystemExit(1)"'])
    assert code == 2 and "stopped while it was starting" in capsys.readouterr().err


def test_memory_of_a_process_is_read():
    used = machine.memory_mb(os.getpid())
    if used is None:
        pytest.skip("this system does not let us read process memory")
    assert 10 < used < 5000


def test_the_policy_describes_this_suite():
    tasks = agent.load_tasks()
    sizes = {name: sum(task["kind"] in kinds for task in tasks) for name, kinds in policy.GRADED.items()}
    assert sizes == {"chat": 40, "tool": 30}
    ranges = {name: [round(100 * end) for end in policy.interval(policy.PASS_MARK, size)] for name, size in sizes.items()}
    assert ranges == {"chat": [65, 90], "tool": [63, 90]}, "correct the numbers in policy.py"


def test_the_reply_to_a_batch_with_an_edit_is_the_products():
    source = (agent.BACKEND / "app" / "ai" / "graph" / "agent.py").read_text(encoding="utf-8")
    assert agent.ONE_AT_A_TIME in [node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant)]
