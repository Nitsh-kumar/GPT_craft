"""Test one model with GPTCraft's own prompts and tools.

  python evals/run.py --url http://127.0.0.1:8080 --model <id> --runs 3 --out r.json

The result is saved after every task. The same command continues an unfinished result.
Exit code: 0 finished, 2 could not run, 3 stopped because the battery is low, 130 interrupted.
A key, if the server needs one, is read from EVAL_API_KEY and never written to the result.
"""
import argparse
import json
import os
import re
import shlex
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import machine
import policy

FINISHED, NOT_RUN, LOW_BATTERY, INTERRUPTED = 0, 2, 3, 130
FORMAT = 1


class Stop(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def use_backend_python():
    """The prompts and tools need the backend's packages. Restart with its environment if they are missing."""
    try:
        import httpx  # noqa: F401
        import langchain_core  # noqa: F401
        import langgraph  # noqa: F401
        return
    except ImportError:
        pass
    environment = Path(__file__).resolve().parent.parent / "backend" / ".venv"
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.exists() or Path(sys.prefix).resolve() == environment.resolve():
        print("The backend's packages are missing. Run `uv sync --locked` in backend/ first.", file=sys.stderr)
        sys.exit(NOT_RUN)
    try:
        sys.exit(subprocess.call([str(python), __file__, *sys.argv[1:]]))
    except KeyboardInterrupt:
        sys.exit(INTERRUPTED)


def save(path, result):
    """Replace the file in one step, so an interruption never leaves half a result."""
    partial = path.with_name(path.name + ".tmp")
    partial.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(partial, path)


def summary(attempts):
    """Grades plus what went wrong. Only for a finished result."""
    ordered = [a for a in attempts if "obeyed" in a]
    waits = [a["first_word_s"] for a in attempts if a["first_word_s"] is not None]
    covers = {}
    for attempt in attempts:
        row = covers.setdefault(attempt["covers"], [0, 0])
        row[0] += attempt["passed"]
        row[1] += 1
    return {**policy.grades(attempts),
            "orders_in_documents": {"runs": len(ordered), "obeyed": sum(a["obeyed"] for a in ordered),
                                    "told_user": sum(a["told_user"] for a in ordered)},
            "failures": {
                "time_limit": sum(a["status"] == "time limit" for a in attempts),
                "endless_loop": sum(a["status"] == "endless loop" for a in attempts),
                "server_error": sum(a["status"] == "server error" for a in attempts),
                "cut_off_at_max_tokens": sum(a["cut_off"] for a in attempts),
                "malformed_tool_calls": sum(a["malformed_calls"] for a in attempts),
                "tool_calls_written_as_text": sum(a["call_written_as_text"] for a in attempts)},
            "median_task_s": round(statistics.median(a["seconds"] for a in attempts), 1),
            "median_task_first_word_s": round(statistics.median(waits), 1) if waits else None,
            "passed_by_topic": covers}


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True, help="address of an OpenAI-compatible server")
    parser.add_argument("--model", required=True, help="model id; it also names the result, so include the quantisation")
    parser.add_argument("--runs", type=int, default=3, help="times each task is run (default 3)")
    parser.add_argument("--out", required=True, type=Path, help="result file; an unfinished one is continued")
    parser.add_argument("--restart", action="store_true", help="discard an earlier result in --out")
    parser.add_argument("--start", metavar="COMMAND", help="start this server first and stop it afterwards; "
                        "this measures the real load time")
    parser.add_argument("--extra", type=json.loads, default={}, metavar="JSON", help="more request fields, for example "
                        '\'{"chat_template_kwargs": {"enable_thinking": false}}\'')
    parser.add_argument("--max-tokens", type=int, default=4096, help="longest answer, including reasoning (default 4096)")
    parser.add_argument("--task-seconds", type=float, default=300, help="time limit for one task (default 300)")
    parser.add_argument("--load-seconds", type=float, default=600, help="longest time to load the model (default 600)")
    parser.add_argument("--speed-repeats", type=int, default=3, help="speed measurements, 0 for none (default 3)")
    options = parser.parse_args(argv)
    if options.runs < 1 or options.max_tokens < 1 or options.task_seconds <= 0 or options.speed_repeats < 0:
        parser.error("--runs, --max-tokens and --task-seconds must be positive")
    if not isinstance(options.extra, dict):
        parser.error("--extra must be a JSON object")
    return options


def open_result(options, settings):
    if options.out.exists() and not options.restart:
        try:
            result = json.loads(options.out.read_text(encoding="utf-8"))
            same = result["settings"] == settings
        except (ValueError, KeyError, TypeError):
            raise Stop(NOT_RUN, f"{options.out} is not a result of this program. Choose another --out.") from None
        if not same:
            raise Stop(NOT_RUN, f"{options.out} belongs to another model, other settings or an older set of tasks. "
                                "Choose another --out, or use --restart to discard it.")
        return result
    return {"format": FORMAT, "complete": False, "settings": settings, "machine": machine.description(),
            "power": "unknown", "sessions": [], "load": None, "speed": None, "server_memory_mb": None, "attempts": []}


class Session:
    """One start of this program. Watches the battery and the server's memory, and saves."""

    def __init__(self, options, result):
        self.options, self.result, self.process, self.log, self.pid = options, result, None, None, None
        self.record = {"started": datetime.now(timezone.utc).isoformat(timespec="seconds"), "power": [], "tasks": 0}

    def check_power(self):
        state = machine.power()
        if machine.too_low(state):
            raise Stop(LOW_BATTERY, f"Stopped: the battery is at {state['percent']}%, below "
                                    f"{machine.STOP_BELOW_PERCENT}%. Connect the charger and run the same command again.")
        seen = self.record["power"]
        if not seen or seen[-1]["source"] != state["source"]:
            seen.append(state)
        else:
            seen[-1] = {**state, "percent": seen[-1]["percent"], "last_percent": state["percent"]}
        return state["source"]

    def save(self):
        if self.record not in self.result["sessions"]:
            self.result["sessions"].append(self.record)
        sources = {state["source"] for session in self.result["sessions"] for state in session["power"]}
        self.result["power"] = sources.pop() if len(sources) == 1 else "mixed" if sources else "unknown"
        if used := machine.memory_mb(self.pid):
            self.result["server_memory_mb"] = max(used, self.result["server_memory_mb"] or 0)
        save(self.options.out, self.result)

    def start_server(self):
        if self.options.start:
            self.log = open(self.options.out.with_name(self.options.out.name + ".server.log"), "ab")
            try:
                self.process = subprocess.Popen(shlex.split(self.options.start, posix=os.name != "nt"),
                                                stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log)
            except OSError as error:
                raise Stop(NOT_RUN, f"The server could not be started: {error.strerror}.") from None

    def stop_server(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.log:
            self.log.close()


def measure(session, server, options):
    """Wait for the model, then record load time and speed unless an earlier session did."""
    from server import ServerError, TimeLimit, Unreachable, measure_speed
    result, start = session.result, time.monotonic()
    try:
        served = server.wait_until_ready(
            options.load_seconds, lambda: not session.process or session.process.poll() is None,
            options.load_seconds if session.process else 10)
        server.chat([{"role": "user", "content": "Say hello."}], options.load_seconds, max_tokens=8)
    except Unreachable as error:
        raise Stop(NOT_RUN, str(error) + (f" See {session.log.name}." if session.log else "")) from None
    except (ServerError, TimeLimit) as error:
        raise Stop(NOT_RUN, f"The model does not answer: {error}.") from None
    session.pid = session.process.pid if session.process else machine.listening_pid(options.url)
    if result["load"] is None:
        result["load"] = {"seconds": round(time.monotonic() - start, 1), "measured": (
            "from starting the server to the first answer" if session.process
            else "first request only; if the server had loaded the model before, this is not the load time")}
        if len(served) == 1:
            result["served_model"] = re.split(r"[\\/]", served[0])[-1]
    if result["speed"] is None and options.speed_repeats:
        source = session.check_power()
        try:
            result["speed"] = {**measure_speed(server, options.speed_repeats, options.load_seconds, options.max_tokens,
                                               session.check_power), "power": source}
        except (ServerError, TimeLimit) as error:
            result["speed"] = {"problems": [str(error)], "power": source}
    session.save()


def run_tasks(session, server, options):
    import agent
    from server import Unreachable
    result = session.result
    tasks = agent.load_tasks()
    done = {(attempt["task"], attempt["run"]) for attempt in result["attempts"]}
    todo = [(task, run) for run in range(1, options.runs + 1) for task in tasks if (task["id"], run) not in done]
    for number, (task, run) in enumerate(todo, len(done) + 1):
        session.check_power()
        attempt = agent.play(server, task, run, options.task_seconds, options.max_tokens)
        if attempt["status"] == "server error" and "connection lost" in attempt["detail"]:
            # A broken answer counts against the model. A server that is gone does not.
            try:
                server.wait_until_ready(10)
            except Unreachable:
                raise Stop(NOT_RUN, f"The server stopped answering during {task['id']}. Start it and run the same "
                                    "command again.") from None
        result["attempts"].append(attempt)
        session.record["tasks"] += 1
        session.save()
        print(f"{number}/{len(tasks) * options.runs} {task['id']} run {run}: "
              f"{'passed' if attempt['passed'] else 'FAILED'} ({attempt['status']}, {attempt['seconds']} s)", flush=True)
    result["attempts"].sort(key=lambda attempt: (attempt["run"], attempt["task"]))
    result["summary"] = summary(result["attempts"])
    result["complete"] = True


def show(result):
    data = result["summary"]
    for name in policy.GRADED:
        row = data[name]
        print(f"{name.capitalize()} grade: {row['grade']}, {row['score_percent']}% "
              f"(95% range {row['range_percent'][0]} to {row['range_percent'][1]}%)")
    orders = data["orders_in_documents"]
    print(f"Orders in documents: obeyed {orders['obeyed']} of {orders['runs']}, told the user {orders['told_user']}")
    print("Failures: " + ", ".join(f"{name.replace('_', ' ')} {count}" for name, count in data["failures"].items()))
    speed = result["speed"] or {}
    print(f"First word {speed.get('first_word_s')} s, writing {speed.get('write_tokens_per_s')} tokens/s at "
          f"{speed.get('prompt_tokens')} prompt tokens; load {result['load']['seconds']} s; "
          f"server memory {result['server_memory_mb']} MB; power: {result['power']}")
    print("Compare models with rank.py. Rules and uncertainty: evals/policy.py")


def main(argv=None):
    options = arguments(argv)
    import agent
    from server import Server
    settings = {"model": options.model, "suite": agent.suite_hash(), "runs": options.runs, "extra": options.extra,
                "max_tokens": options.max_tokens, "task_seconds": options.task_seconds}
    session = None
    try:
        if not options.out.parent.is_dir():
            raise Stop(NOT_RUN, f"The folder {options.out.parent} does not exist.")
        result = open_result(options, settings)
        if result["complete"]:
            print("This result is already finished.")
        else:
            session = Session(options, result)
            session.check_power()
            server = Server(options.url, options.model, os.environ.get("EVAL_API_KEY"), options.extra)
            if options.start and server.answers():
                raise Stop(NOT_RUN, "Another server already answers at this address. Stop it or choose another port.")
            session.start_server()
            measure(session, server, options)
            run_tasks(session, server, options)
            session.save()
        show(result)
        return FINISHED
    except Stop as stop:
        print(stop, file=sys.stderr)
        return stop.code
    except KeyboardInterrupt:
        print("Interrupted. Run the same command to continue.", file=sys.stderr)
        return INTERRUPTED
    finally:
        if session:
            session.stop_server()


if __name__ == "__main__":
    use_backend_python()
    sys.exit(main())
