"""
Model Context Protocol (MCP) Client Manager.
Provides an extensible manager for external MCP servers via stdio and sse transports,
handling process lifecycles, JSON-RPC 2.0 message exchange, timeouts, and tool federation.
"""
import os
import sys
import json
import math
import time
import queue
import atexit
import shutil
import logging
import threading
import subprocess
import tempfile
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, List, Optional
from langchain_core.tools import StructuredTool

from app.ai.mcp.adapter import mcp_tool_to_structured_tool, resolve_capability_tier
from app.ai.tools.process import PosixProcesses, WindowsProcesses
from app.core.child_env import child_environment

logger = logging.getLogger(__name__)

DEFAULT_RPC_TIMEOUT_SECONDS = 10.0
MOCK_SERVER_MODULE = "app.ai.mcp.mock_server"
_PRODUCTION_ENV_VALUES = {"prod", "production"}
_ENV_VAR_NAMES = ("GPTCRAFT_ENV", "APP_ENV", "ENVIRONMENT", "ENV")


def host_tools_enabled() -> bool:
    """Operator opt-in only. Shared deployments must leave this disabled."""
    return os.getenv("GPTCRAFT_SINGLE_OPERATOR", "").strip().lower() == "true"


def is_production_env() -> bool:
    """Returns True when runtime environment variables indicate a production deployment."""
    for var in _ENV_VAR_NAMES:
        if os.getenv(var, "").strip().lower() in _PRODUCTION_ENV_VALUES:
            return True
    return False


def is_mock_server_config(config: Dict[str, Any]) -> bool:
    """Returns True if the server definition points to the development mock MCP server."""
    if not isinstance(config, dict):
        return False
    command = str(config.get("command", "")).lower()
    args = config.get("args")
    args = [str(a).lower() for a in args] if isinstance(args, list) else []
    return "app.ai.mcp.mock_server" in command or any(
        "app.ai.mcp.mock_server" in a or "mock_server.py" in a for a in args
    )


def is_mock_server_opt_in_enabled() -> bool:
    """Returns True when local mock MCP server auto-spawn is explicitly enabled via env."""
    return os.getenv("MCP_ENABLE_MOCK_SERVER", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


class MCPError(Exception):
    """Base exception for all MCP-related failures."""
    pass


class MCPTimeoutError(MCPError, TimeoutError):
    """Raised when an MCP JSON-RPC call exceeds its configured timeout."""
    pass


class MCPConnectionError(MCPError, ConnectionError):
    """Raised when communication with an MCP server subprocess or endpoint fails."""
    pass


def get_backend_dir() -> Path:
    """The installed backend. Never the workspace or the current folder, which hold content the agent works on."""
    return Path(__file__).resolve().parents[3]


def rpc_error(error: Any) -> MCPError:
    """Only the code: a server's own text can repeat its settings."""
    code = error.get("code") if isinstance(error, dict) else None
    return MCPError(f"MCP server error (code {code})" if type(code) is int else "MCP server error")


def check_config(config: Any) -> None:
    """Raises an error that names the wrong setting. It never repeats the value, which can be private."""
    def is_text(value):
        return isinstance(value, str) and bool(value.strip())

    def is_text_map(value):
        return isinstance(value, dict) and all(isinstance(item, str) for item in value.values())

    def require(key, valid, expected):
        if not valid:
            raise MCPError(f"'{key}' in its configuration must be {expected}")

    if not isinstance(config, dict):
        raise MCPError("its configuration must be an object")
    transport = config.get("transport", "stdio")
    require("transport", isinstance(transport, str) and transport.lower() in ("stdio", "sse"), "'stdio' or 'sse'")
    timeout = config.get("timeout", DEFAULT_RPC_TIMEOUT_SECONDS)
    require("timeout", type(timeout) in (int, float) and math.isfinite(timeout) and timeout > 0, "a positive number")
    if transport.lower() == "sse":
        require("url", is_text(config.get("url")), "text")
        require("headers", config.get("headers") is None or is_text_map(config["headers"]),
                "an object that maps names to text")
        return
    args = config.get("args")
    require("command", is_text(config.get("command", "python")), "text")
    require("args", args is None or isinstance(args, list) and all(isinstance(arg, str) for arg in args),
            "a list of texts")
    require("env", config.get("env") is None or is_text_map(config["env"]), "an object that maps names to text")
    require("cwd", config.get("cwd") is None or is_text(config["cwd"]), "text")


def check_result(result: Any) -> Dict[str, Any]:
    if not isinstance(result, dict):
        raise MCPError("The server gave a malformed answer")
    return result


def check_tools(result: Any) -> List[Dict[str, Any]]:
    tools = check_result(result).get("tools")
    if not isinstance(tools, list):
        raise MCPError("The server gave a malformed list of tools")
    for tool in tools:
        named = isinstance(tool, dict) and isinstance(tool.get("name"), str) and tool["name"]
        schema = (tool.get("inputSchema") or {}) if named else None
        if not isinstance(schema, dict) or not isinstance(schema.get("properties") or {}, dict):
            raise MCPError("The server gave a malformed list of tools")
    return tools


# Set while this thread talks to a remote server.
_in_remote_call: ContextVar[bool] = ContextVar("mcp_remote_call", default=False)


def _not_a_remote_call(record: logging.LogRecord) -> bool:
    """The HTTP libraries log full addresses and answer headers, which can contain a key.

    Only their lines about MCP requests are dropped. SSEMCPClient logs its own line instead.
    """
    return not _in_remote_call.get()


# A filter does not apply to the loggers below it, so each one is named.
for _name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy", "httpcore.socks"):
    logging.getLogger(_name).addFilter(_not_a_remote_call)


class BaseMCPClient:
    """Abstract base class for MCP transport clients."""

    def __init__(self, server_name: str, timeout: float = DEFAULT_RPC_TIMEOUT_SECONDS):
        self.server_name = server_name
        self.timeout = timeout

    def connect(self) -> None:
        raise NotImplementedError

    def initialize(self) -> Dict[str, Any]:
        raise NotImplementedError

    def list_tools(self) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        raise NotImplementedError

    def is_alive(self) -> bool:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class StdioMCPClient(BaseMCPClient):
    """
    Spawns and manages a local MCP server subprocess communicating via JSON-RPC 2.0 over stdio.
    Enforces atomic thread-safe requests, background line reading, and per-call timeouts.
    """

    def __init__(
        self,
        server_name: str,
        command: str,
        args: Optional[List[str]] = None,
        env: Optional[Dict[str, str]] = None,
        cwd: Optional[Path | str] = None,
        timeout: float = DEFAULT_RPC_TIMEOUT_SECONDS,
    ):
        super().__init__(server_name=server_name, timeout=timeout)
        self.command = command
        self.args = list(args or [])
        self.env = dict(env or {})
        self.cwd = cwd

        self._process: Optional[subprocess.Popen] = None
        self._processes: Optional[PosixProcesses | WindowsProcesses] = None  # With everything it started.
        self._folder: Optional[tempfile.TemporaryDirectory] = None
        self._closed = False
        self._reader_thread: Optional[threading.Thread] = None
        self._queue: queue.Queue = queue.Queue()
        self._request_id = 0
        self._lock = threading.Lock()
        self._is_initialized = False
        self._server_info: Dict[str, Any] = {}
        self._capabilities: Dict[str, Any] = {}

    def _resolve_command(self) -> str:
        """Resolves the executable path, using the active Python environment if 'python' is requested."""
        cmd = self.command.strip()
        if cmd in ("python", "python3", "python.exe") and sys.executable:
            return sys.executable
        resolved = shutil.which(cmd, path=self.env.get("PATH"))
        return resolved if resolved else cmd

    def _environment(self) -> Dict[str, str]:
        """What programs need to run, plus this server's own `env` block."""
        env = {**child_environment(self.env), "PYTHONUNBUFFERED": "1"}
        if MOCK_SERVER_MODULE in self.args:  # The only server that is part of the backend's code.
            python_path = [str(get_backend_dir()), self.env.get("PYTHONPATH")]
            env["PYTHONPATH"] = os.pathsep.join(part for part in python_path if part)
        return env

    def _start_folder(self) -> str:
        """The configured folder, else an empty one that only this user can open.

        Never the backend's own: many programs load a `.env` file from the folder they start in.
        """
        if self.cwd:
            return str(Path(self.cwd).resolve())
        if self._folder is None:
            self._folder = tempfile.TemporaryDirectory(prefix="gptcraft-mcp-", ignore_cleanup_errors=True)
        return self._folder.name

    def withheld_settings(self) -> List[str]:
        """Names, never values, of the backend's variables that this server does not get."""
        return sorted(set(os.environ) - set(self._environment()))

    def connect(self) -> None:
        """Spawns the local MCP stdio subprocess and begins background stdout capture."""
        if self._closed:
            raise MCPConnectionError(f"MCP server '{self.server_name}' was closed.")
        if self.is_alive():
            return
        self._end_process()  # What a server that stopped by itself left behind.

        cmd = self._resolve_command()
        full_cmd = [cmd] + self.args

        try:
            self._processes = WindowsProcesses() if sys.platform == "win32" else PosixProcesses()
            self._process = subprocess.Popen(
                full_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                # Not read or shown: it can contain the server's settings, and a full pipe would block it.
                stderr=subprocess.DEVNULL,
                cwd=self._start_folder(),
                env=self._environment(),
                text=True,
                bufsize=1,
                **self._processes.options,
            )
            self._processes.started(self._process)
        except Exception as exc:
            self._end_process()
            raise MCPConnectionError(
                f"Failed to spawn MCP server '{self.server_name}' with command '{cmd}': "
                f"{getattr(exc, 'strerror', None) or type(exc).__name__}"
            ) from None

        # Flush queue and start background reader thread
        self._queue = queue.Queue()
        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            name=f"mcp-stdio-{self.server_name}",
            daemon=True,
        )
        self._reader_thread.start()

    def _reader_loop(self) -> None:
        """Reads newline-delimited JSON-RPC messages from subprocess stdout into the message queue."""
        proc = self._process
        if not proc or not proc.stdout:
            self._queue.put(None)
            return

        try:
            for line in proc.stdout:
                if line:
                    self._queue.put(line)
        except Exception as exc:
            self._queue.put(exc)
        finally:
            self._queue.put(None)

    def is_alive(self) -> bool:
        """Checks if the subprocess is currently running."""
        process, processes = self._process, self._processes
        if process is None or processes is None or process.returncode is not None:
            return False
        try:
            # Not poll(): that would free the process id, which ending its children still needs.
            return not processes.exited(process)
        except OSError:
            return False

    def _send_rpc(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Sends a JSON-RPC 2.0 request and synchronously blocks for the response
        up to the specified timeout.
        """
        if not self.is_alive():
            raise MCPConnectionError(
                f"MCP server '{self.server_name}' process is not running."
            )

        with self._lock:
            self._request_id += 1
            req_id = self._request_id
            payload = {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
                "params": params if params is not None else {},
            }
            raw_payload = json.dumps(payload) + "\n"

            try:
                assert self._process and self._process.stdin
                self._process.stdin.write(raw_payload)
                self._process.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise MCPConnectionError(
                    f"Failed writing to MCP server '{self.server_name}' stdin: {exc}"
                ) from exc

            # Read from queue until matching response arrives or timeout occurs
            call_timeout = timeout if timeout is not None else self.timeout
            deadline = time.time() + call_timeout

            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise MCPTimeoutError(
                        f"Request '{method}' to MCP server '{self.server_name}' timed out after {call_timeout} seconds"
                    )

                try:
                    item = self._queue.get(timeout=max(0.01, remaining))
                except queue.Empty:
                    raise MCPTimeoutError(
                        f"Request '{method}' to MCP server '{self.server_name}' timed out after {call_timeout} seconds"
                    )

                if item is None:
                    # Subprocess closed pipe or exited
                    deadline = time.time() + 1
                    while self.is_alive() and time.time() < deadline:
                        time.sleep(0.01)
                    code = None if self.is_alive() else self._end_process()
                    reason = f" (exit code {code})" if code is not None else ""
                    raise MCPConnectionError(
                        f"MCP server '{self.server_name}' process closed stdout unexpectedly{reason}."
                    )

                if isinstance(item, Exception):
                    raise MCPConnectionError(
                        f"Error reading from MCP server '{self.server_name}': {type(item).__name__}"
                    ) from None

                line = str(item).strip()
                if not line:
                    continue

                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    # Ignore non-JSON log lines from subprocess stdout
                    continue

                if isinstance(data, dict):
                    # Check for response matching current request id
                    if data.get("id") == req_id:
                        if "error" in data:
                            raise rpc_error(data["error"])
                        return data.get("result", {})

    def initialize(self) -> Dict[str, Any]:
        """Performs MCP initialize handshake and sends initialized notification."""
        if not self.is_alive():
            self.connect()

        result = check_result(self._send_rpc(
            method="initialize",
            params={
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "gptcraft", "version": "1.0.0"},
            },
        ))
        self._is_initialized = True
        self._server_info = result.get("serverInfo", {})
        self._capabilities = result.get("capabilities", {})

        # Send notifications/initialized (no response expected)
        try:
            if self.is_alive() and self._process and self._process.stdin:
                notif = {
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                    "params": {},
                }
                self._process.stdin.write(json.dumps(notif) + "\n")
                self._process.stdin.flush()
        except Exception:
            pass

        return result

    def list_tools(self) -> List[Dict[str, Any]]:
        """Queries the MCP server for available tool schemas via tools/list."""
        if not self._is_initialized:
            self.initialize()
        return check_tools(self._send_rpc(method="tools/list", params={}))

    def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        """Invokes an MCP tool on the server via tools/call."""
        if not self._is_initialized:
            self.initialize()
        return self._send_rpc(
            method="tools/call",
            params={"name": tool_name, "arguments": arguments or {}},
        )

    def close(self) -> None:
        """Ends the server with the programs it started, for good, and removes its empty start folder."""
        self._closed = True
        self._is_initialized = False
        self._end_process()
        folder, self._folder = self._folder, None
        if folder:
            folder.cleanup()

    def _end_process(self) -> Optional[int]:
        """Ends the process and every program it started that can be found. Returns its exit code."""
        process, self._process = self._process, None
        processes, self._processes = self._processes, None
        try:
            if process and processes and process.returncode is None:
                try:
                    processes.end(process)
                except OSError:
                    pass
        finally:
            if processes:
                processes.close()
        if process is None:
            return None
        try:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            logger.warning("MCP server '%s' could not be ended.", self.server_name)
        for stream in (process.stdin, process.stdout):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass
        return process.returncode


class SSEMCPClient(BaseMCPClient):
    """
    Connects to a remote MCP server via HTTP / Server-Sent Events (SSE).
    """

    def __init__(
        self,
        server_name: str,
        url: str,
        timeout: float = DEFAULT_RPC_TIMEOUT_SECONDS,
        headers: Optional[Dict[str, str]] = None,
    ):
        super().__init__(server_name=server_name, timeout=timeout)
        self.url = url
        self.headers = dict(headers or {})
        self._request_id = 0
        self._is_initialized = False
        self._client: Optional[Any] = None

    def connect(self) -> None:
        import httpx
        self._client = httpx.Client(timeout=self.timeout, headers=self.headers)

    def is_alive(self) -> bool:
        return self._client is not None

    def _send_rpc(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        import httpx

        if self._client is None:
            self.connect()

        self._request_id += 1
        req_id = self._request_id
        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params if params is not None else {},
        }

        quiet = _in_remote_call.set(True)
        try:
            resp = self._client.post(self.url, json=payload)
            resp.raise_for_status()
            data = resp.json()
        except httpx.TimeoutException as exc:
            raise MCPTimeoutError(
                f"HTTP request to MCP server '{self.server_name}' timed out after {self.timeout}s"
            ) from None
        except Exception as exc:
            # The library's own text can contain the full address or a header value.
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            raise MCPConnectionError(
                f"HTTP error communicating with MCP server '{self.server_name}': {status}"
            ) from None
        finally:
            _in_remote_call.reset(quiet)
        logger.info("MCP server '%s' answered '%s' with status %s", self.server_name, method, resp.status_code)

        if isinstance(data, dict):
            if "error" in data:
                raise rpc_error(data["error"])
            return data.get("result", {})

        return {}

    def initialize(self) -> Dict[str, Any]:
        result = check_result(self._send_rpc(
            method="initialize",
            params={
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "gptcraft", "version": "1.0.0"},
            },
        ))
        self._is_initialized = True
        return result

    def list_tools(self) -> List[Dict[str, Any]]:
        if not self._is_initialized:
            self.initialize()
        return check_tools(self._send_rpc(method="tools/list", params={}))

    def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        if not self._is_initialized:
            self.initialize()
        return self._send_rpc(
            method="tools/call",
            params={"name": tool_name, "arguments": arguments or {}},
        )

    def close(self) -> None:
        if self._client:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None
        self._is_initialized = False


class MCPManager:
    """
    Orchestrates the lifecycle of configured Model Context Protocol (MCP) clients,
    dynamically converts their discovered schemas to LangChain StructuredTools,
    and isolates the agent runtime from external process crashes or timeouts.
    """

    def __init__(self, config_path: Optional[Path | str] = None):
        self.config_path = Path(config_path) if config_path is not None else None
        self._clients: Dict[str, BaseMCPClient] = {}
        self._tools: Dict[str, StructuredTool] = {}
        self._tool_servers: Dict[str, str] = {}
        self._lock = threading.Lock()
        self._initialized = False

    def _explicit_config_path(self) -> Optional[Path]:
        """The file a person chose: in the constructor, else in MCP_SERVERS_CONFIG_PATH."""
        if self.config_path is not None:
            return self.config_path
        env_path = os.getenv("MCP_SERVERS_CONFIG_PATH", "").strip()
        return Path(env_path).resolve() if env_path else None

    def find_config_path(self) -> Path:
        """The chosen file, else the one of the installed backend. This file starts programs: search nowhere else."""
        return self._explicit_config_path() or get_backend_dir() / "mcp_servers.json"

    def load_config(self, path: Optional[Path | str] = None) -> Dict[str, Any]:
        """
        Parses mcp_servers.json into a dictionary of server configurations.
        A chosen file that is missing is an error. Without a choice, no file means no servers.
        """
        explicit = Path(path) if path is not None else self._explicit_config_path()
        target_path = explicit or self.find_config_path()
        if not target_path.is_file():
            if explicit is None:
                return {"mcpServers": {}}
            message = f"The MCP server configuration '{target_path}' does not exist or is not a file. No MCP server was started from it."
            # Logged here because the agent continues without these tools when this raises.
            logger.error(message)
            raise MCPError(message)

        try:
            with open(target_path, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if not content:
                    return {"mcpServers": {}}
                data = json.loads(content)
                servers = data.get("mcpServers", data) if isinstance(data, dict) else None
                if not isinstance(servers, dict):
                    logger.error("The MCP server configuration '%s' does not contain an object of servers.", target_path)
                    return {"mcpServers": {}}
                return data if "mcpServers" in data else {"mcpServers": data}
        except Exception as exc:
            logger.warning(
                "Failed to parse MCP server config from '%s': %s", target_path, exc
            )
            return {"mcpServers": {}}

    def register_server(
        self,
        name: str,
        config: Dict[str, Any],
        timeout: Optional[float] = None,
    ) -> List[StructuredTool]:
        """
        Instantiates, connects to, and adapts an individual MCP server definition.
        Returns the list of translated StructuredTool instances.
        """
        if is_mock_server_config(config) and is_production_env():
            logger.warning(
                "Refusing to spawn development mock MCP server '%s' in production.",
                name,
            )
            return []

        client: Optional[BaseMCPClient] = None
        # Connect and list tools with fault tolerance
        try:
            check_config(config)
            transport = config.get("transport", "stdio").lower()
            if transport == "stdio" and not host_tools_enabled():
                logger.warning("Host stdio disabled for %s", name)
                return []
            effective_timeout = (
                timeout
                if timeout is not None
                else config.get("timeout", DEFAULT_RPC_TIMEOUT_SECONDS)
            )
            if transport == "stdio":
                client = StdioMCPClient(
                    server_name=name,
                    command=config.get("command", "python"),
                    args=config.get("args"),
                    env=config.get("env"),
                    cwd=config.get("cwd"),
                    timeout=effective_timeout,
                )
            else:
                client = SSEMCPClient(
                    server_name=name,
                    url=config["url"],
                    timeout=effective_timeout,
                    headers=config.get("headers"),
                )
            client.connect()
            tools_list = client.list_tools()
        except Exception as exc:
            logger.warning(
                "Failed to connect or discover tools from MCP server '%s': %s",
                name,
                # Other errors can repeat a value from the configuration.
                exc if isinstance(exc, MCPError) else type(exc).__name__,
            )
            if isinstance(client, StdioMCPClient):
                logger.warning(
                    "MCP server '%s' did not get these settings of the backend. If it needs one, "
                    "add it to the server's 'env' block: %s",
                    name,
                    ", ".join(client.withheld_settings()),
                )
            if client:
                client.close()
            return []

        discovered_tools: List[StructuredTool] = []
        for tool_info in tools_list:
            try:
                st = mcp_tool_to_structured_tool(
                    client=client,
                    tool_info=tool_info,
                    server_name=name,
                    capability_tier=resolve_capability_tier(config.get("tier")),
                )
                discovered_tools.append(st)
            except Exception as exc:
                logger.warning(
                    "Failed to adapt tool '%s' from MCP server '%s': %s",
                    tool_info.get("name"),
                    name,
                    type(exc).__name__,
                )

        if tools_list and not discovered_tools:
            logger.warning("MCP server '%s' offers no usable tool. Skipping.", name)
            client.close()
            return []

        self._forget(name)
        self._clients[name] = client
        for st in discovered_tools:
            self._tools[st.name] = st
            self._tool_servers[st.name] = name
        return discovered_tools

    def _forget(self, name: str) -> None:
        """Closes a server's client, if it has one, and drops its tools."""
        client = self._clients.pop(name, None)
        if client:
            client.close()
        for tool_name in [tool for tool, server in self._tool_servers.items() if server == name]:
            del self._tool_servers[tool_name]
            self._tools.pop(tool_name, None)

    def initialize_servers(
        self, config_path: Optional[Path | str] = None
    ) -> Dict[str, StructuredTool]:
        """Loads configuration and initializes all declared MCP servers."""
        with self._lock:
            config = self.load_config(config_path)
            servers = config.get("mcpServers", {})

            for name, s_config in servers.items():
                if not isinstance(s_config, dict):
                    self.register_server(name, s_config)  # Reports it.
                    continue
                is_mock = is_mock_server_config(s_config)
                if is_mock and is_production_env():
                    logger.warning(
                        "Skipping development mock MCP server '%s' in production.",
                        name,
                    )
                    continue
                if s_config.get("disabled"):
                    if not (is_mock and is_mock_server_opt_in_enabled()):
                        continue
                if name not in self._clients:
                    self.register_server(name, s_config)

            self._initialized = True
            return self._tools

    def get_tools(self, force_reload: bool = False) -> List[StructuredTool]:
        """Returns the list of active LangChain StructuredTool instances from MCP."""
        if not self._initialized or force_reload:
            self.initialize_servers()
        return list(self._tools.values())

    def unregister_server(self, name: str) -> None:
        """Closes an active MCP server client and removes its registered tools."""
        with self._lock:
            self._forget(name)

    def close(self) -> None:
        """Closes all active MCP clients and releases resources."""
        with self._lock:
            for client in self._clients.values():
                try:
                    client.close()
                except Exception:
                    pass
            self._clients.clear()
            self._tools.clear()
            self._tool_servers.clear()
            self._initialized = False


# Global singleton instance
mcp_manager = MCPManager()

# Ensure background subprocesses are terminated upon process exit
atexit.register(mcp_manager.close)
