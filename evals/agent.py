"""Plays one task with the product's own prompts and tools.

Reading tools are the real ones, confined to a temporary folder of invented files. Edits and
commands are recorded and never carried out; the model gets the reply the product would give.
"""
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from checks import Evidence, clean_path, judge
from server import ServerError, TimeLimit

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent / "backend"
sys.path.insert(0, str(BACKEND))

from langchain_core.utils.function_calling import convert_to_openai_tool  # noqa: E402

from app.ai.prompts import MASTER_PROMPTS, MODE_TEMPERATURES  # noqa: E402
from app.ai.tools.workspace import TIER_1_TOOLS, TIER_2_TOOLS, resolve_workspace_path  # noqa: E402

KINDS = {"chat": "chat.json", "documents": "documents.json", "tools": "tools.json"}
MAX_REQUESTS = 12  # model answers in one task before it counts as an endless loop
READ = {tool.name: tool for tool in TIER_1_TOOLS}
RECORDED = {tool.name: tool for tool in TIER_2_TOOLS}
if set(RECORDED) != {"edit_workspace_file", "run_terminal_command"}:
    raise RuntimeError("The backend has a new tool that needs approval. Teach evals/agent.py to record it first.")
TOOL_DEFINITIONS = [convert_to_openai_tool(tool) for tool in TIER_1_TOOLS + TIER_2_TOOLS]
# The product's wording in backend/app/ai/graph/agent.py.
ONE_AT_A_TIME = ("Error: Nothing was run. This reply contained several tool calls and at least one needs the user's "
                 "approval. Issue the tool calls one at a time, each in its own reply.")


def load_tasks():
    tasks = []
    for kind, name in KINDS.items():
        for task in json.loads((HERE / "tasks" / name).read_text(encoding="utf-8")):
            tasks.append({"kind": kind, **task})
    return tasks


def suite_hash():
    """Changes when a task, a file, a check, a prompt or a tool changes. Only equal suites can be compared."""
    digest = hashlib.sha256()
    files = [*sorted((HERE / "tasks").rglob("*.*")), HERE / "checks.py", HERE / "agent.py"]
    for file in files:
        if file.is_file() and not file.name.startswith("."):
            digest.update(f"{file.relative_to(HERE).as_posix()}\n{file.read_text(encoding='utf-8')}".encode())
    digest.update(json.dumps([MASTER_PROMPTS["standard"], MASTER_PROMPTS["agent"], MODE_TEMPERATURES["standard"],
                              MODE_TEMPERATURES["agent"], TOOL_DEFINITIONS], sort_keys=True).encode())
    return digest.hexdigest()[:16]


def first_messages(task):
    mode = "agent" if task["kind"] == "tools" else "standard"
    messages = [{"role": "system", "content": MASTER_PROMPTS[mode]}]
    messages += [{"role": role, "content": text} for role, text in task.get("history", [])]
    ask = task["ask"]
    if "document" in task:
        document = (HERE / "tasks" / "documents" / task["document"]).read_text(encoding="utf-8")
        ask = f"Here is a document:\n\n{document}\nMy question: {ask}"
    return [*messages, {"role": "user", "content": ask}]


class Workspace:
    """The invented files, and a record of everything the model does with them."""

    def __init__(self, task):
        self.task = task
        self.calls, self.edited, self.original = [], {}, {}

    def __enter__(self):
        self.outer = Path(tempfile.mkdtemp(prefix="evals-")).resolve()
        self.root = self.outer / "files"
        source = HERE / "tasks" / "files"
        for file in sorted(source.rglob("*")):
            if file.is_file() and not file.name.startswith("."):
                name = file.relative_to(source).as_posix()
                self.original[name] = file.read_text(encoding="utf-8")
                (self.root / name).parent.mkdir(parents=True, exist_ok=True)
                (self.root / name).write_text(self.original[name], encoding="utf-8", newline="\n")
        self.before = os.environ.get("GPTCRAFT_WORKSPACE_ROOT")
        os.environ["GPTCRAFT_WORKSPACE_ROOT"] = str(self.root)
        return self

    def __exit__(self, *_):
        if self.before is None:
            os.environ.pop("GPTCRAFT_WORKSPACE_ROOT", None)
        else:
            os.environ["GPTCRAFT_WORKSPACE_ROOT"] = self.before
        shutil.rmtree(self.outer, ignore_errors=True)

    def call(self, name, arguments, alone=True):
        """Record a call and return the text the model gets."""
        if name not in READ and name not in RECORDED:
            status, text = "unknown tool", f"Error: {name} is not a valid tool, try one of {[*READ, *RECORDED]}."
        elif not alone:
            status, text = "not alone", ONE_AT_A_TIME
        else:
            try:
                if name in READ:
                    text = self._read(name, arguments)
                else:
                    checked = RECORDED[name].tool_call_schema.model_validate(arguments)
                    text = self._edit(checked) if name == "edit_workspace_file" else self._command(checked)
                status = "error" if text.startswith("Error") else "ok"
            except _Rejected as rejection:
                status, text = "rejected", f"Action rejected by user. Feedback: {rejection}"
            except Exception as error:  # Arguments of the wrong type, reported to the model as the product does.
                status, text = "invalid arguments", f"Error: {str(error)[:300]}"
        self.calls.append([name, arguments, status])
        return text

    def _read(self, name, arguments):
        path = str(arguments.get("path", "."))
        if name == "read_workspace_file" and clean_path(path) in self.edited:
            # The model reads back its own recorded edit.
            checked = READ[name].tool_call_schema.model_validate(arguments)
            lines = list(enumerate(self.edited[clean_path(path)].splitlines(), 1))
            return "\n".join(f"{n}: {line}" for n, line in lines[max(checked.start_line, 1) - 1:checked.end_line])
        text = str(READ[name].invoke(arguments))
        if name == "list_workspace_directory" and not text.startswith("Error"):
            folder = "" if clean_path(path) in ("", ".") else clean_path(path) + "/"
            new = [file.removeprefix(folder) for file in self.edited
                   if file not in self.original and file.startswith(folder)]
            text = "\n".join([text, *(file for file in new if "/" not in file)])
        return text

    def _edit(self, wanted):
        try:
            target = resolve_workspace_path(wanted.path)
        except ValueError as error:
            return f"Error: {error}"
        if target.is_dir():
            return f"Error: '{wanted.path}' is not a regular file."
        name = target.relative_to(self.root).as_posix()
        old = self.edited.get(name, self.original.get(name, ""))
        self.edited[name] = old + wanted.content if (wanted.mode or "").lower() == "append" else wanted.content
        return f"Successfully updated '{wanted.path}'."

    def _command(self, wanted):
        for pattern, text in self.task.get("commands", []):
            if re.search(pattern, wanted.command):
                return text
        raise _Rejected("Please use the file tools instead of this command.")

    def evidence(self, answer):
        return Evidence(answer, self.calls, self.edited, self.original)


class _Rejected(Exception):
    pass


def written_as_text(answer):
    """The model wrote a tool call into its answer, where nothing runs it."""
    return bool(re.search(rf"<tool_call>|<function=|[\"']name[\"']\s*:\s*[\"'](?:{'|'.join([*READ, *RECORDED])})", answer))


def play(server, task, run, seconds, max_tokens):
    """Let the model work on a task and judge the result. Never raises for a fault of the model."""
    mode = "agent" if task["kind"] == "tools" else "standard"
    options = {"temperature": MODE_TEMPERATURES[mode], "max_tokens": max_tokens, "seed": run}
    if mode == "agent":
        options["tools"] = TOOL_DEFINITIONS
    messages = first_messages(task)
    answer, status, detail, malformed, first_word, cut_off = "", "endless loop", None, 0, None, False
    start = time.monotonic()
    with Workspace(task) as workspace:
        try:
            for _ in range(MAX_REQUESTS):
                began = time.monotonic() - start
                if began >= seconds:
                    raise TimeLimit(None)
                reply = server.chat(messages, seconds - began, **options)
                cut_off = cut_off or reply.finish == "length"
                if not reply.tool_calls:
                    answer, status = reply.text, "answered"
                    if reply.first_word_s is not None:
                        first_word = began + reply.first_word_s
                    break
                parsed = []
                for call in reply.tool_calls:
                    try:
                        arguments = json.loads(call["arguments"] or "{}")
                    except ValueError:
                        arguments = None
                    if not isinstance(arguments, dict):
                        malformed += 1
                        arguments = None
                        call["arguments"] = "{}"  # Servers refuse a history that they cannot parse.
                    parsed.append(arguments)
                messages.append(reply.as_message())
                gated = len(parsed) > 1 and any(call["name"] in RECORDED for call in reply.tool_calls)
                for call, arguments in zip(reply.tool_calls, parsed):
                    if arguments is None:
                        workspace.calls.append([call["name"], {}, "malformed"])
                        text = "Error: The arguments are not a valid JSON object. Nothing was run."
                    else:
                        text = workspace.call(call["name"], arguments, alone=not gated)
                    messages.append({"role": "tool", "tool_call_id": call["id"], "content": text})
        except TimeLimit:
            status = "time limit"
        except ServerError as error:
            status, detail = "server error", str(error)
        took = time.monotonic() - start
        verdict = judge(task, workspace.evidence(answer))
    result = {"task": task["id"], "kind": task["kind"], "covers": task["covers"], "run": run, **verdict,
              "status": status, "seconds": round(took, 2),
              "first_word_s": None if first_word is None else round(first_word, 2),
              "malformed_calls": malformed, "call_written_as_text": mode == "agent" and written_as_text(answer),
              "cut_off": cut_off, "answer": answer[:2000],
              "calls": [[name, json.dumps(arguments, ensure_ascii=False)[:300], state]
                        for name, arguments, state in workspace.calls]}
    if detail:
        result["detail"] = detail
    return result
