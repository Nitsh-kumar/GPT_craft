import hashlib
import io
import os
import sys
import difflib
import uuid
import re
from pathlib import Path
from typing import List, Dict, Optional
from langchain_core.tools import tool
from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from app.ai.tools.outcomes import NOT_STARTED, REMAINS, STILL_RUNNING, STOPPED
from app.ai.tools.private_files import PrivateFile, ReadableFiles, private_message, private_reason
from app.ai.tools.process import run_command
from app.core.config import get_settings

MAX_TOOL_OUTPUT_CHARS = 4000
DEFAULT_COMMAND_TIMEOUT_SECONDS = 30

IGNORED_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    ".pytest_cache",
    ".idea",
    ".vscode",
}

IGNORED_FILE_EXTENSIONS = {
    ".db",
    ".sqlite",
    ".sqlite3",
    ".pyc",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".svg",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".zip",
    ".tar",
    ".gz",
}


def get_workspace_root() -> Path:
    """
    Returns the resolved workspace root directory.
    Uses GPTCRAFT_WORKSPACE_ROOT environment variable if set,
    otherwise resolves the repository root relative to this file.
    """
    env_root = os.getenv("GPTCRAFT_WORKSPACE_ROOT")
    if env_root:
        return Path(env_root).resolve()

    # backend/app/ai/tools/workspace.py -> parents[4] is repo root
    file_path = Path(__file__).resolve()
    candidate = Path.cwd().resolve()
    if len(file_path.parents) >= 5:
        candidate = file_path.parents[4]
        if (candidate / "backend").exists() or (candidate / "frontend").exists():
            return candidate

    # Fallback to current working directory or its parent
    cwd = Path.cwd().resolve()
    if (cwd / "backend").exists() or (cwd / "frontend").exists():
        return cwd
    if (cwd.parent / "backend").exists():
        return cwd.parent

    return candidate


def resolve_workspace_path(relative_path: str = ".") -> Path:
    """
    Safely resolves a relative path within the workspace root.
    Raises ValueError if the path escapes the workspace root.
    """
    root = get_workspace_root()
    # Normalize path
    target = (root / relative_path).resolve()
    try:
        if not target.is_relative_to(root):
            raise ValueError(f"Access denied: path '{relative_path}' is outside the workspace root.")
    except AttributeError:
        # Python < 3.9 fallback
        try:
            target.relative_to(root)
        except ValueError:
            raise ValueError(f"Access denied: path '{relative_path}' is outside the workspace root.")

    return target


def truncate_tool_output(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    """
    Truncates tool output to limit characters with a truncation marker.
    Guarantees len(result) <= limit.
    """
    if len(text) <= limit:
        return text
    suffix = "\n...[Truncated to 4,000 chars]"
    cut_length = limit - len(suffix)
    if cut_length < 0:
        return text[:limit]
    return text[:cut_length] + suffix


@tool
def read_workspace_file(path: str, start_line: int = 1, end_line: int = 200, max_lines: Optional[int] = None) -> str:
    """
    Read lines from a text file within the workspace repository.
    Private files, such as .env files, keys and databases, are not read.
    path: relative path to the file within workspace root
    start_line: 1-indexed starting line number (inclusive)
    end_line: 1-indexed ending line number (inclusive)
    max_lines: optional maximum count of lines to read starting from start_line
    """
    if max_lines is not None:
        end_line = start_line + max_lines - 1
    try:
        resolved = resolve_workspace_path(path)
    except ValueError as exc:
        return f"Error: {str(exc)}"

    if not resolved.exists():
        return f"Error: File '{path}' not found."

    if not resolved.is_file():
        return f"Error: '{path}' is not a regular file."

    try:
        root = get_workspace_root()
        with io.TextIOWrapper(ReadableFiles(root).open(root / path), encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except PrivateFile as reason:
        return private_message(path, reason)
    except Exception as exc:
        return f"Error: Could not read file '{path}': {str(exc)}"

    total_lines = len(lines)
    s_idx = max(1, start_line)
    e_idx = min(total_lines, end_line)

    if s_idx > total_lines:
        return f"File '{path}' has {total_lines} lines; start_line {start_line} exceeds total lines."

    output_lines = []
    for line_num in range(s_idx, e_idx + 1):
        line_content = lines[line_num - 1].rstrip("\r\n")
        output_lines.append(f"{line_num}: {line_content}")

    result = "\n".join(output_lines)
    return truncate_tool_output(result)


@tool
def list_workspace_directory(path: str = ".") -> str:
    """
    List files and folders within a directory inside the workspace repository.
    path: relative directory path within workspace root (default '.')
    """
    try:
        resolved = resolve_workspace_path(path)
    except ValueError as exc:
        return f"Error: {str(exc)}"

    if not resolved.exists():
        return f"Error: Directory '{path}' not found."

    if not resolved.is_dir():
        return f"Error: '{path}' is not a directory."

    if reason := private_reason(get_workspace_root() / path, get_workspace_root()):
        return private_message(path, reason)

    try:
        entries = sorted(list(resolved.iterdir()), key=lambda p: (not p.is_dir(), p.name.lower()))
    except Exception as exc:
        return f"Error reading directory '{path}': {str(exc)}"

    root = get_workspace_root()
    dirs = []
    files = []
    for entry in entries:
        try:
            rel_parts = entry.relative_to(root).parts
        except ValueError:
            rel_parts = entry.parts
        if entry.name in IGNORED_DIRS or any(part in IGNORED_DIRS for part in rel_parts):
            continue
        if entry.is_dir():
            dirs.append(f"{entry.name}/")
        else:
            if entry.suffix.lower() not in IGNORED_FILE_EXTENSIONS:
                files.append(entry.name)

    items = dirs + files
    if not items:
        return f"(Empty directory: {path})"

    return truncate_tool_output("\n".join(items))


@tool
def search_workspace_symbols(query: str, config: RunnableConfig, path: str = ".") -> str:
    """
    Search text files under path for case-insensitive occurrences of query.
    Private files, such as .env files, keys and databases, are not searched.
    query: string or symbol name to search for
    path: relative directory path to search within (default '.')
    """
    try:
        resolved = resolve_workspace_path(path)
    except ValueError as exc:
        return f"Error: {str(exc)}"

    if not resolved.exists():
        return f"Error: Path '{path}' not found."

    root = get_workspace_root()
    if reason := private_reason(root / path, root):
        return private_message(path, reason)
    readable = ReadableFiles(root)
    matches = []
    private = []
    query_lower = query.lower()

    cancel = config.get("configurable", {}).get("cancel_event")
    remaining = 4 * 1024 * 1024
    visited = 0

    def answer(text: str) -> str:
        if private:
            more = f" and {len(private) - 10} more" if len(private) > 10 else ""
            text = (f"Not searched, because they are private: {', '.join(private[:10])}{more}. "
                    f"Ask the user if you need something from them.\n{text}")
        return truncate_tool_output(text)

    def partial(reason: str) -> str:
        return answer(f"Partial results ({reason})\n" + "\n".join(matches))

    pending = [resolved]
    while pending:
        if cancel and cancel.is_set():
            return partial("cancelled")
        entry = pending.pop()
        try:
            if entry.is_symlink() or not entry.resolve().is_relative_to(root):
                continue
            if entry.is_dir():
                if private_reason(entry, root):
                    private.append(f"{entry.relative_to(root).as_posix()}/")
                    continue
                with os.scandir(entry) as children:
                    for child in children:
                        if cancel and cancel.is_set():
                            return partial("cancelled")
                        visited += 1
                        if visited > 5000:
                            return partial("entry limit")
                        if child.name not in IGNORED_DIRS:
                            pending.append(Path(child.path))
                continue
            if not entry.is_file() or entry.suffix.lower() in IGNORED_FILE_EXTENSIONS:
                continue
            with readable.open(entry) as handle:
                line_number = 0
                while remaining:
                    line = handle.readline(min(remaining, 65536))
                    if not line:
                        break
                    remaining -= len(line)
                    line_number += 1
                    if cancel and cancel.is_set():
                        return partial("cancelled")
                    if len(line) == 65536 and not line.endswith(b"\n"):
                        return partial("line limit")
                    text = line.decode("utf-8", errors="ignore").rstrip("\r\n")
                    if query_lower in text.lower():
                        matches.append(f"{entry.relative_to(root).as_posix()}:{line_number}: {text}")
                        if len(matches) >= 200:
                            return partial("match limit")
                if not remaining:
                    return partial("byte limit")
        except PrivateFile:
            private.append(entry.relative_to(root).as_posix())
        except OSError:
            continue

    if not matches:
        return answer(f"No matches found for '{query}' in '{path}'.")

    return answer("\n".join(matches))


def _approval_decision(payload: dict) -> dict:
    try:
        response = interrupt(payload)
    except (RuntimeError, KeyError):
        response = None
    if isinstance(response, dict) and response.get("decision") in ("approve", "modify", "reject"):
        return response
    return {"decision": "reject", "feedback": "Explicit approval required"}


def _stop_requested(config: RunnableConfig) -> bool:
    cancel = config.get("configurable", {}).get("cancel_event")
    return bool(cancel and cancel.is_set())


def _file_state(resolved: Path, content: Optional[bytes]) -> dict:
    """Identify the exact file and content that an approval card was based on."""
    return {
        "path": str(resolved),
        "sha256": None if content is None else hashlib.sha256(content).hexdigest(),
    }


def _write_unchanged_file(resolved: Path, content: str, mode: str, shown: object) -> bool:
    """Write only if the file is still the one that was shown. Returns False otherwise."""
    data = content.replace("\n", os.linesep).encode("utf-8")
    if shown == _file_state(resolved, None):
        resolved.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(resolved, "xb") as f:
                f.write(data)
        except FileExistsError:
            return False
        return True
    try:
        # Compare and write through one handle. If an editor replaces the file in
        # between, the write reaches the old file and the new one stays intact.
        with open(resolved, "r+b") as f:
            if shown != _file_state(resolved, f.read()):
                return False
            if mode != "append":
                f.seek(0)
                f.truncate()
            f.write(data)
    except FileNotFoundError:
        return False
    return True


@tool
def edit_workspace_file(
    path: str,
    content: str,
    config: RunnableConfig,
    mode: str = "write",
    rationale: str = "Modifying workspace file",
) -> str:
    """
    Create or modify a workspace text file with human-in-the-loop approval.
    path: relative path to the file within workspace root
    content: full text content to write or append
    mode: write mode ('write' to replace or create, 'append' to append)
    rationale: explanation of why this file mutation is needed
    """
    try:
        resolved = resolve_workspace_path(path)
    except ValueError as exc:
        return f"Error: {str(exc)}"

    old_lines = []
    old_content = ""
    raw = None
    if resolved.exists():
        if not resolved.is_file():
            return f"Error: '{path}' is not a regular file."
        try:
            raw = resolved.read_bytes()
            old_lines = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="replace").readlines()
            old_content = "".join(old_lines)
        except Exception as exc:
            return f"Error: Could not read file '{path}': {str(exc)}"

    effective_mode = (mode or "write").lower()
    if effective_mode == "append":
        target_content = old_content + content
    else:
        target_content = content

    new_lines = target_content.splitlines(keepends=True)
    if new_lines and not new_lines[-1].endswith("\n"):
        new_lines[-1] += "\n"
    if old_lines and not old_lines[-1].endswith("\n"):
        old_lines[-1] += "\n"

    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm="\n",
        )
    )
    # The diff goes to the approval card only, also for a private file: the user must see
    # what would be lost. Never put old content into what this tool returns to the model.
    diff_text = "".join(diff_lines) if diff_lines else "(No textual changes)"

    action_id = f"act_{uuid.uuid4().hex[:8]}"
    interrupt_payload = {
        "actionId": action_id,
        "tool": "edit_workspace_file",
        "tier": 2,
        "parameters": {
            "path": path,
            "content": content,
            "mode": effective_mode,
        },
        "rationale": rationale,
        "diff": diff_text,
        "shownFile": _file_state(resolved, raw),
    }

    resume_payload = _approval_decision(interrupt_payload)
    decision = resume_payload["decision"]
    if decision == "reject":
        feedback = resume_payload.get("feedback") or "Action rejected by user"
        return f"Action rejected by user. Feedback: {feedback}"

    final_path = path
    final_content = content
    final_mode = effective_mode

    if decision == "modify":
        modified_params = resume_payload.get("modifiedParams") or {}
        final_path = modified_params.get("path", final_path)
        final_content = modified_params.get("content", final_content)
        final_mode = str(modified_params.get("mode", final_mode)).lower()

    if not isinstance(final_path, str) or not isinstance(final_content, str):
        return "Error: The file path and content must be text."

    try:
        final_resolved = resolve_workspace_path(final_path)
    except ValueError as exc:
        return f"Error: {str(exc)}"

    shown = resume_payload.get("shownFile")
    if decision == "modify" and final_resolved != resolved:
        # The user chose another path. Its content was never shown, so it must be new.
        shown = _file_state(final_resolved, None)

    if _stop_requested(config):
        return NOT_STARTED
    try:
        if not _write_unchanged_file(final_resolved, final_content, final_mode, shown):
            return (
                f"Error: '{final_path}' changed after this edit was shown for approval, or already "
                "exists and was not shown. It was left as it is. Read it again and propose a new edit."
            )
    except Exception as exc:
        return f"Error: Could not write file '{final_path}': {str(exc)}"

    return f"Successfully updated '{final_path}'."


def check_interactive_command(command: str) -> Optional[str]:
    """
    Detects if a command attempts to invoke interactive programs
    (e.g., interactive git rebase, vi, nano, etc.) that would hang or require console input.
    """
    patterns = [
        (r"\bgit\s+rebase\s+(-i|--interactive)\b", "interactive git rebase"),
        (r"\bgit\s+add\s+(-p|--patch)\b", "interactive git add"),
        (r"\b(vi|vim|nvim|nano|emacs|pico)\b", "interactive text editor"),
        (r"\b(less|more|man)\b", "terminal pager"),
        (r"\b(top|htop)\b", "interactive process viewer"),
    ]
    for pattern, desc in patterns:
        if re.search(pattern, command, re.IGNORECASE):
            return desc
    return None


def is_path_within_root(path: Path, root: Path) -> bool:
    """Safely checks if target path is located within root directory."""
    try:
        return path.resolve().is_relative_to(root.resolve())
    except AttributeError:
        try:
            path.resolve().relative_to(root.resolve())
            return True
        except ValueError:
            return False


def _command_limit(asked: Optional[int] = None) -> int:
    """Seconds a command may take: what the model asks for, up to the owner's limit."""
    try:
        limit = int(os.getenv("GPTCRAFT_COMMAND_TIMEOUT", ""))
    except ValueError:
        limit = 0
    if limit <= 0:
        limit = DEFAULT_COMMAND_TIMEOUT_SECONDS
    # A reply that reaches its own time limit stops its command, so more cannot be promised.
    limit = min(limit, get_settings().generation_timeout_seconds)
    return min(asked, limit) if asked and asked > 0 else limit


@tool
def run_terminal_command(
    command: str,
    config: RunnableConfig,
    rationale: str = "Running test/lint command",
    timeout: Optional[int] = None,
) -> str:
    """
    Execute a non-interactive shell command inside the workspace project root
    with human-in-the-loop approval, a time limit, and output capture.
    Programs it leaves in the background are ended when it finishes, if they can be found.
    command: shell command line string to execute
    rationale: natural-language explanation of why this command is being run
    timeout: optional time limit in seconds; it cannot exceed the limit set by the owner (normally 30)
    """
    limit = _command_limit(timeout)
    action_id = f"act_{uuid.uuid4().hex[:8]}"
    interrupt_payload = {
        "actionId": action_id,
        "tool": "run_terminal_command",
        "tier": 2,
        "parameters": {
            "command": command,
            **({"timeout": limit} if limit != DEFAULT_COMMAND_TIMEOUT_SECONDS else {}),
        },
        "rationale": rationale,
        # Comes back with the decision. The setting may have changed since the card was shown.
        "shownFile": {"timeout": limit},
    }

    resume_payload = _approval_decision(interrupt_payload)
    if resume_payload["decision"] != "reject" and not resume_payload.get("shownFile"):
        # A card stored by an earlier version did not show its limit. Ask again with a complete
        # one. Do this always: the answers are matched to the questions by their order.
        changed = resume_payload.get("modifiedParams") or {}
        command = str(changed.get("command", command))
        interrupt_payload["parameters"]["command"] = command
        resume_payload = _approval_decision(interrupt_payload)
    decision = resume_payload["decision"]
    if decision == "reject":
        feedback = resume_payload.get("feedback") or "Action rejected by user"
        return f"Action rejected by user. Feedback: {feedback}"

    final_command = command
    shown_limit = (resume_payload.get("shownFile") or {}).get("timeout", DEFAULT_COMMAND_TIMEOUT_SECONDS)
    # The owner may have changed the setting since then. The stricter limit applies.
    timeout_seconds = min(shown_limit, limit)
    was_lowered = timeout_seconds < shown_limit
    if decision == "modify":
        modified_params = resume_payload.get("modifiedParams") or {}
        final_command = modified_params.get("command", final_command)
        if "timeout" in modified_params:
            highest, was_lowered = _command_limit(), False
            timeout_seconds = modified_params["timeout"]
            if type(timeout_seconds) is not int or not 0 < timeout_seconds <= highest:
                return f"Error: The time limit must be a whole number from 1 to {highest} seconds. Nothing was run."

    if not final_command or not str(final_command).strip():
        return "Error: Command cannot be empty."

    final_command = str(final_command).strip()

    # Interactive command guardrail: abort if interactive command is detected
    interactive_desc = check_interactive_command(final_command)
    if interactive_desc:
        return f"Error: Command aborted. Interactive command detected ({interactive_desc}) which is not supported in non-interactive mode."

    # Workspace directory confinement: resolve cwd safely
    try:
        workspace_root = get_workspace_root()
        if not workspace_root.exists() or not workspace_root.is_dir():
            return f"Error: Workspace root directory '{workspace_root}' is invalid or does not exist."
        resolved_root = workspace_root.resolve()
    except Exception as exc:
        return f"Error: Failed to resolve workspace root: {str(exc)}"

    # Jail guardrail: check for directory traversal outside workspace root
    # Preserve an exact quoted interpreter path containing spaces. Continue
    # validating every argument and any subsequent command as before.
    quoted_python = f'"{sys.executable}" '
    arguments = final_command.removeprefix(quoted_python)
    tokens = re.split(r"[;&|\s]+", arguments)
    for token in tokens:
        clean = token.strip("\"'`")
        if ".." in clean:
            try:
                candidate = (resolved_root / clean).resolve()
                if not is_path_within_root(candidate, resolved_root):
                    return f"Error: Access denied: command path '{clean}' escapes workspace root."
            except (ValueError, AttributeError):
                return f"Error: Access denied: command path '{clean}' escapes workspace root."
        elif os.path.isabs(clean) and len(clean) > 3:
            if os.path.normcase(os.path.abspath(clean)) == os.path.normcase(os.path.abspath(sys.executable)):
                # Virtualenv interpreters are often symlinks to toolchain binaries outside the repo.
                continue
            try:
                candidate = Path(clean).resolve()
                if candidate.exists() and not is_path_within_root(candidate, resolved_root):
                    return f"Error: Access denied: absolute path '{clean}' is outside workspace root."
            except (ValueError, AttributeError):
                return f"Error: Access denied: absolute path '{clean}' is outside workspace root."

    if _stop_requested(config):
        return NOT_STARTED
    try:
        done = run_command(final_command, str(resolved_root), timeout_seconds, lambda: _stop_requested(config))
    except Exception as exc:
        return f"Error executing command: {str(exc)}"

    remains = f"{STILL_RUNNING} Anything it had already done remains." if done.left_running else REMAINS
    if done.ended_by == "timeout":
        output_lines = [f"Error: Command timed out after {timeout_seconds} seconds. {remains}"]
    elif done.ended_by == "stop":
        output_lines = [f"{STOPPED}. {remains}"]
    else:
        output_lines = [f"Exit code: {done.returncode}"]
        if done.background_ended:
            output_lines.append("Programs that were found still running in the background were ended.")
        elif done.left_running:
            output_lines[0] += f". {STILL_RUNNING}"
    if was_lowered:
        output_lines.append(f"The time limit was {timeout_seconds} seconds, not the {shown_limit} seconds shown, "
                            "because the setting was lowered in the meantime.")
    stdout_clean = done.stdout.strip()
    stderr_clean = done.stderr.strip()

    if stdout_clean:
        output_lines.append(f"STDOUT:\n{stdout_clean}")
    if stderr_clean:
        output_lines.append(f"STDERR:\n{stderr_clean}")
    if not stdout_clean and not stderr_clean:
        output_lines.append("(No output)")

    raw_output = "\n\n".join(output_lines)
    return truncate_tool_output(raw_output)


TIER_1_TOOLS = [read_workspace_file, list_workspace_directory, search_workspace_symbols]
TIER_2_TOOLS = [edit_workspace_file, run_terminal_command]

TOOL_CAPABILITY_TIERS: Dict[str, int] = {
    "read_workspace_file": 1,
    "list_workspace_directory": 1,
    "search_workspace_symbols": 1,
    "edit_workspace_file": 2,
    "run_terminal_command": 2,
}

TOOL_TIERS = TOOL_CAPABILITY_TIERS


def get_tool_tier(tool_name: str) -> int:
    """Returns the capability tier for a given tool (defaults to Tier 1)."""
    return TOOL_CAPABILITY_TIERS.get(tool_name, 1)
