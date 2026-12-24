"""What an external tool server receives, what is shown about it, and which file can start one."""
import json
import logging
import os
import sys
from pathlib import Path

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
SERVER = """
import json, os, sys
with open(sys.argv[1], "a", encoding="utf-8") as out:
    out.write(json.dumps(dict(os.environ)) + "\\n")
from app.ai.mcp.mock_server import main
main()
"""


@pytest.fixture(autouse=True)
def backend_settings(monkeypatch):
    monkeypatch.delenv("MCP_SERVERS_CONFIG_PATH", raising=False)
    for name in ("SECRET_KEY", "DATABASE_URL", "GROQ_API_KEY", "A_SETTING_ADDED_LATER"):
        monkeypatch.setenv(name, PRIVATE)


@pytest.fixture
def recording_server(tmp_path):
    """A server that writes down its environment at each start."""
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
    [env] = seen()
    assert env["SERVER_TOKEN"] == OWN and env["PATH"]
    assert PRIVATE not in env.values()
    assert not {"SECRET_KEY", "DATABASE_URL", "GROQ_API_KEY", "A_SETTING_ADDED_LATER"} & set(env)


def test_the_backends_python_path_is_not_passed_on_but_the_servers_own_is(recording_server, monkeypatch, tmp_path):
    config, seen = recording_server
    monkeypatch.setenv("PYTHONPATH", PRIVATE)
    for own in (None, str(tmp_path)):
        env = {"PYTHONPATH": own} if own else {}
        client = StdioMCPClient("recorder", config["command"], config["args"], env)
        try:
            client.initialize()
        finally:
            client.close()
    first, second = (entry["PYTHONPATH"].split(os.pathsep) for entry in seen())
    # An empty part would mean the current folder.
    assert first == [str(BACKEND)]
    assert second == [str(BACKEND), str(tmp_path)]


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
    assert all(env["SERVER_TOKEN"] == OWN and PRIVATE not in env.values() for env in starts)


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
    manager = MCPManager()
    try:
        assert manager.register_server("talkative", script_config(tmp_path, source, timeout=5))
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
