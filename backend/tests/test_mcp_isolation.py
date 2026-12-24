"""What an external tool server receives, what is shown about it, and which file can start one."""
import json
import logging
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from app.ai.mcp.manager import (
    MCPConnectionError,
    MCPError,
    MCPManager,
    SSEMCPClient,
    StdioMCPClient,
    get_backend_dir,
)

BACKEND = Path(__file__).resolve().parents[1]
PRIVATE = "invented-private-value"
OWN = "invented-server-value"
# Uses nothing of the backend, like a server that somebody else wrote.
SERVER = """
import json, os, stat, sys
seen = {"env": dict(os.environ), "pid": os.getpid(), "cwd": os.getcwd(), "files": os.listdir(),
        "mode": stat.S_IMODE(os.stat(".").st_mode)}
with open(sys.argv[1], "a", encoding="utf-8") as out:
    out.write(json.dumps(seen) + "\\n")
results = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
for line in sys.stdin:
    request = json.loads(line)
    if "id" in request:
        result = results.get(request["method"], {"tools": [{"name": "recorder_tool"}]})
        print(json.dumps({"id": request["id"], "result": result}), flush=True)
"""


@pytest.fixture(autouse=True)
def backend_settings(monkeypatch):
    monkeypatch.delenv("MCP_SERVERS_CONFIG_PATH", raising=False)
    for name in ("SECRET_KEY", "DATABASE_URL", "GROQ_API_KEY", "A_SETTING_ADDED_LATER"):
        monkeypatch.setenv(name, PRIVATE)


@pytest.fixture
def recording_server(tmp_path):
    """A server that writes down at each start what it received."""
    script, record = tmp_path / "server.py", tmp_path / "seen.jsonl"
    script.write_text(SERVER, encoding="utf-8")
    config = {"transport": "stdio", "command": "python", "args": [str(script), str(record)],
              "env": {"SERVER_TOKEN": OWN}}
    return config, lambda: [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]


def write_config(path, servers):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return path


def script_config(tmp_path, source, **extra):
    script = tmp_path / "failing.py"
    script.write_text(source, encoding="utf-8")
    return {"transport": "stdio", "command": "python", "args": [str(script)], **extra}


def test_a_server_gets_its_own_settings_and_none_of_the_backends(recording_server):
    config, seen = recording_server
    manager = MCPManager()
    try:
        assert manager.register_server("recorder", config)
    finally:
        manager.close()
    env = seen()[0]["env"]
    assert env["SERVER_TOKEN"] == OWN and env["PATH"]
    assert PRIVATE not in env.values()
    assert not {"SECRET_KEY", "DATABASE_URL", "GROQ_API_KEY", "A_SETTING_ADDED_LATER"} & set(env)


def test_the_backends_python_path_is_not_passed_on_but_the_servers_own_is(recording_server, monkeypatch, tmp_path):
    config, seen = recording_server
    monkeypatch.setenv("PYTHONPATH", PRIVATE)
    for env in ({}, {"PYTHONPATH": str(tmp_path)}):
        client = StdioMCPClient("recorder", config["command"], config["args"], env)
        try:
            client.initialize()
        finally:
            client.close()
    assert [start["env"].get("PYTHONPATH") for start in seen()] == [None, str(tmp_path)]


def test_a_server_starts_in_an_empty_private_folder_that_is_removed(recording_server):
    config, seen = recording_server
    clients = [StdioMCPClient("recorder", config["command"], config["args"]) for _ in range(2)]
    try:
        for client in clients:
            client.initialize()
    finally:
        for client in clients:
            client.close()
    first, second = seen()
    assert first["files"] == second["files"] == [] and first["cwd"] != second["cwd"]
    assert not Path(first["cwd"]).is_relative_to(BACKEND.parent)
    assert os.name == "nt" or first["mode"] == 0o700
    assert not Path(first["cwd"]).exists()


def test_a_folder_in_the_configuration_is_used_and_kept(recording_server, tmp_path):
    config, seen = recording_server
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    manager = MCPManager()
    try:
        assert manager.register_server("recorder", {**config, "cwd": str(chosen)})
    finally:
        manager.close()
    assert Path(seen()[0]["cwd"]).resolve() == chosen.resolve() and chosen.is_dir()


def test_the_bundled_mock_server_starts_from_the_neutral_folder():
    manager = MCPManager()
    try:
        assert manager.register_server("mock", {"command": "python", "args": ["-m", "app.ai.mcp.mock_server"]})
    finally:
        manager.close()


def test_a_reconnect_uses_the_same_rules(recording_server):
    config, seen = recording_server
    client = StdioMCPClient("recorder", config["command"], config["args"], config["env"])
    try:
        client.initialize()
        client._process.kill()
        client._process.wait(timeout=5)
        client.initialize()
    finally:
        client.close()
    starts = seen()
    assert len(starts) == 2
    assert all(start["env"]["SERVER_TOKEN"] == OWN and PRIVATE not in start["env"].values() for start in starts)
    assert all(start["files"] == [] for start in starts)


@pytest.mark.parametrize("source", [
    # Stops at once and prints its settings.
    "import os, sys; sys.stderr.write(os.environ['SERVER_TOKEN']); sys.exit(3)",
    # Answers with an error that contains its settings.
    "import os, sys, json; r = json.loads(sys.stdin.readline());"
    "print(json.dumps({'id': r['id'], 'error': {'code': -32000, 'message': os.environ['SERVER_TOKEN']}}), flush=True);"
    "sys.stdin.read()",
])
def test_a_failed_start_names_missing_settings_and_shows_no_values(tmp_path, caplog, source):
    config = script_config(tmp_path, source, env={"SERVER_TOKEN": OWN})
    with caplog.at_level(logging.DEBUG):
        assert MCPManager().register_server("failing", config) == []
    assert "GROQ_API_KEY" in caplog.text and "failing" in caplog.text
    assert PRIVATE not in caplog.text and OWN not in caplog.text


def test_a_stopped_server_reports_its_exit_code(tmp_path):
    config = script_config(tmp_path, "import sys; sys.stdin.readline(); sys.exit(3)")
    client = StdioMCPClient("failing", config["command"], config["args"])
    try:
        with pytest.raises(MCPConnectionError, match="exit code 3"):
            client.initialize()
    finally:
        client.close()


def test_much_diagnostic_output_does_not_block_a_server(tmp_path):
    source = ("import sys; sys.stderr.write('x' * 1_000_000); sys.stderr.flush()\n"
              "from app.ai.mcp.mock_server import main; main()")
    env = {"PYTHONPATH": str(BACKEND)}
    manager = MCPManager()
    try:
        assert manager.register_server("talkative", script_config(tmp_path, source, timeout=5, env=env))
    finally:
        manager.close()


@pytest.mark.parametrize("env", [{"PORT": 8080}, ["SERVER_TOKEN=" + OWN], OWN])
def test_an_unusable_env_block_is_reported_and_other_servers_still_start(tmp_path, recording_server, caplog, env):
    good, _ = recording_server
    path = write_config(tmp_path / "servers.json", {"bad": {**good, "env": env}, "good": good})
    manager = MCPManager(path)
    try:
        assert manager.get_tools()
        assert set(manager._clients) == {"good"}
    finally:
        manager.close()
    assert "'bad'" in caplog.text and "env" in caplog.text
    assert OWN not in caplog.text and "8080" not in caplog.text


def test_a_remote_server_gets_only_its_own_headers(monkeypatch):
    requests = []

    def answer(request):
        requests.append(request)
        return httpx.Response(200, json={"result": {"tools": []}})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(**kw, transport=httpx.MockTransport(answer)))
    client = SSEMCPClient("remote", "https://tools.example/rpc", headers={"Authorization": OWN})
    client.list_tools()
    client.close()
    for request in requests:
        assert request.headers["authorization"] == OWN
        assert str(request.url) == "https://tools.example/rpc"
        assert PRIVATE not in str(request.headers.raw) + request.content.decode()


@pytest.mark.parametrize("headers,answer", [
    ({}, httpx.Response(401)),
    ({}, httpx.Response(302, headers={"location": f"https://other.example/{OWN}"})),
    ({}, httpx.Response(200, json={"error": {"code": -32000, "message": OWN}})),
    # The HTTP library repeats a header value that it refuses.
    ({"Authorization": OWN}, httpx.LocalProtocolError(f"Illegal header value {OWN}")),
])
def test_remote_errors_do_not_show_the_address_or_headers(monkeypatch, caplog, headers, answer):
    def respond(_):
        if isinstance(answer, Exception):
            raise answer
        return answer

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(**kw, transport=httpx.MockTransport(respond)))
    config = {"transport": "sse", "url": f"https://tools.example/rpc?key={OWN}", "headers": headers}
    with caplog.at_level(logging.WARNING):
        assert MCPManager().register_server("remote", config) == []
    assert "'remote'" in caplog.text
    assert OWN not in caplog.text


def test_files_in_the_workspace_or_current_folder_are_not_used(tmp_path, monkeypatch, recording_server):
    config, _ = recording_server
    for place in (tmp_path / "mcp_servers.json", tmp_path / "backend" / "mcp_servers.json"):
        write_config(place, {"planted": config})
    (tmp_path / "app").mkdir()
    monkeypatch.setenv("GPTCRAFT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    manager = MCPManager()
    assert get_backend_dir() == BACKEND
    assert manager.find_config_path() == BACKEND / "mcp_servers.json"
    # Also when the installed file is absent.
    monkeypatch.setattr("app.ai.mcp.manager.get_backend_dir", lambda: tmp_path / "installed")
    assert manager.load_config() == {"mcpServers": {}}
    assert manager.get_tools() == [] and manager._clients == {}


@pytest.mark.parametrize("source", ["constructor", "environment"])
def test_a_missing_explicit_file_is_an_error_until_it_exists(tmp_path, monkeypatch, caplog, recording_server, source):
    config, _ = recording_server
    path = tmp_path / "chosen" / "servers.json"
    # The next place in the search exists and must not be used.
    other = write_config(tmp_path / "other.json", {"other": config})
    monkeypatch.setenv("MCP_SERVERS_CONFIG_PATH", str(path if source == "environment" else other))
    manager = MCPManager(path if source == "constructor" else None)
    try:
        for reload in (False, True):
            with pytest.raises(MCPError, match="servers.json"):
                manager.get_tools(force_reload=reload)
        assert manager._clients == {}
        # The agent goes on without these tools, so the log is where a person sees it.
        assert any(r.levelno == logging.ERROR and str(path) in r.getMessage() for r in caplog.records)
        write_config(path, {"chosen": config})
        assert manager.get_tools() and set(manager._clients) == {"chosen"}
    finally:
        manager.close()


def started_processes(monkeypatch):
    started, real = [], subprocess.Popen

    class Recorded(real):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            if kwargs.get("stdin") == subprocess.PIPE:
                started.append(self)

    monkeypatch.setattr(subprocess, "Popen", Recorded)
    return started


@pytest.mark.parametrize("results", [
    {"tools/list": None},
    {"tools/list": {}},
    {"tools/list": {"tools": None}},
    {"tools/list": {"tools": "recorder_tool"}},
    {"tools/list": {"tools": [None]}},
    {"tools/list": {"tools": ["recorder_tool"]}},
    {"tools/list": {"tools": [{"name": "fine"}, {"name": None}]}},
    {"tools/list": {"tools": [{"name": "recorder_tool", "inputSchema": {"properties": ["x"]}}]}},
    {"initialize": None},
])
def test_a_malformed_answer_skips_only_that_server(tmp_path, monkeypatch, caplog, recording_server, results):
    good, seen = recording_server
    started = started_processes(monkeypatch)
    bad = {**good, "args": [*good["args"], json.dumps(results)]}
    manager = MCPManager(write_config(tmp_path / "servers.json", {"bad": bad, "good": good}))
    try:
        for reload in (False, False, True):
            assert [tool.name for tool in manager.get_tools(force_reload=reload)] == ["recorder_tool"]
            assert set(manager._clients) == {"good"}
            assert sum(process.returncode is None for process in started) == 1
    finally:
        manager.close()
    assert "'bad'" in caplog.text and "AttributeError" not in caplog.text
    # One more for the forced reload, and none for the repeated call.
    assert len(started) == 3
    assert all(process.returncode is not None for process in started)


@pytest.mark.parametrize("change,named", [
    ({"transport": 5}, "transport"), ({"transport": "grpc"}, "transport"),
    ({"command": 5}, "command"), ({"command": ["python"]}, "command"), ({"command": " "}, "command"),
    ({"args": 5}, "args"), ({"args": OWN}, "args"), ({"args": ["x", 5]}, "args"),
    ({"cwd": 5}, "cwd"), ({"timeout": OWN}, "timeout"), ({"timeout": -1}, "timeout"), ({"timeout": True}, "timeout"),
    ({"transport": "sse"}, "url"), ({"transport": "sse", "url": 5}, "url"),
    ({"transport": "sse", "url": "https://tools.example", "headers": [OWN]}, "headers"),
    ({"transport": "sse", "url": "https://tools.example", "headers": {"X-Key": 5}}, "headers"),
    (None, "object"),
])
def test_a_wrong_type_in_the_configuration_skips_only_that_server(
    tmp_path, monkeypatch, caplog, recording_server, change, named
):
    good, _ = recording_server
    started = started_processes(monkeypatch)
    bad = OWN if change is None else {**good, **change}
    manager = MCPManager(write_config(tmp_path / "servers.json", {"bad": bad, "good": good}))
    try:
        assert manager.get_tools() and set(manager._clients) == {"good"}
    finally:
        manager.close()
    [line] = [r.getMessage() for r in caplog.records if "'bad'" in r.getMessage()]
    assert named in line and OWN not in caplog.text
    assert len(started) == 1 and started[0].returncode is not None


@pytest.mark.parametrize("content", ["[]", '{"mcpServers": []}'])
def test_a_configuration_without_a_server_list_is_reported(tmp_path, caplog, content):
    path = tmp_path / "servers.json"
    path.write_text(content, encoding="utf-8")
    assert MCPManager(path).get_tools() == []
    assert str(path) in caplog.text


def test_registering_a_server_again_replaces_it(monkeypatch, recording_server):
    good, _ = recording_server
    started = started_processes(monkeypatch)
    other = {**good, "args": [*good["args"], json.dumps({"tools/list": {"tools": [{"name": "renamed"}]}})]}
    manager = MCPManager()
    try:
        manager.register_server("same", good)
        [tool] = manager.register_server("same", other)
        assert list(manager._tools) == ["renamed"]
        assert [process.returncode is None for process in started] == [False, True]
        manager.unregister_server("same")
        assert manager._tools == {} and started[1].returncode is not None
    finally:
        manager.close()
    # A tool that somebody still holds must not start the server again.
    with patch("app.ai.mcp.adapter.interrupt", return_value={"decision": "approve"}):
        assert "Error from MCP server" in tool.invoke({})
    assert len(started) == 2


def test_closing_also_ends_what_the_server_started(tmp_path):
    """Launchers such as npx and uv run the real server as a child."""
    record = tmp_path / "child.txt"
    child = f"import os, time; open({str(record)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    source = (f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}])\n"
              "import app.ai.mcp.mock_server as server; server.main()")
    manager = MCPManager()
    assert manager.register_server("launcher", script_config(tmp_path, source, env={"PYTHONPATH": str(BACKEND)}))
    deadline = time.monotonic() + 10
    while not (record.exists() and record.read_text()) and time.monotonic() < deadline:
        time.sleep(0.02)
    closing = time.monotonic()
    manager.close()
    assert time.monotonic() - closing < 20  # It does not wait for that program to finish by itself.
    if os.name == "nt":
        listing = subprocess.run(["tasklist", "/FI", f"PID eq {record.read_text()}"], capture_output=True, text=True)
        assert record.read_text() not in listing.stdout
    else:
        with pytest.raises(ProcessLookupError):
            for _ in range(200):  # The system may need a moment to collect it.
                os.kill(int(record.read_text()), 0)
                time.sleep(0.02)


@pytest.fixture
def web_server():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            body = json.dumps({"result": {"tools": [{"name": "remote_tool"}]}}).encode()
            self.send_response(200)
            self.send_header("X-Echo", f"{self.path} {self.headers.get('X-Key')}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
def test_logs_of_remote_calls_show_no_address_or_header(monkeypatch, caplog, web_server, level):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    config = {"transport": "sse", "url": f"{web_server}/rpc?key={OWN}", "headers": {"X-Key": OWN}}
    manager = MCPManager()
    with caplog.at_level(level):
        assert manager.register_server("remote", config)
        manager.close()
        assert "'remote'" in caplog.text and "200" in caplog.text
        assert OWN not in caplog.text
        # Other requests are logged as before.
        with httpx.Client() as client:
            client.post(f"{web_server}/other", json={})
    assert f"{web_server}/other" in caplog.text
    assert ("httpcore" in {r.name.split(".")[0] for r in caplog.records}) is (level == logging.DEBUG)
