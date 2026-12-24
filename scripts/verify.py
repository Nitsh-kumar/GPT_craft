"""Run the project's checks on Mac, Windows or Linux with one command.

  python scripts/verify.py                          everything
  python scripts/verify.py --only backend,frontend  some parts
  python scripts/verify.py --json result.json       also write the result to a file

Exit code: 0 all required checks passed, 1 a check failed, 2 nothing failed but a
required check could not run, 130 the run was interrupted. A check that could not run
is never shown as passed.

PostgreSQL runs when GPTCRAFT_TEST_DATABASE_URL is set or podman works. It is
optional unless --require-postgres is given. Ownership needs --issue, --body-file
or --owned-file, and is optional unless it is asked for by name. The tests of the
model tests (evals) run when that folder exists.
"""
import argparse
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

from _repo import FAILED as EXIT_FAILED
from _repo import NOT_RUN as EXIT_NOT_RUN
from _repo import PASSED as EXIT_PASSED
from _repo import ROOT, find_podman, git, use_utf8_output

PARTS = ("backend", "frontend", "e2e", "docs", "deps", "ownership", "secrets", "scripts", "evals")
PASSED, FAILED, NOT_RUN = "passed", "failed", "not run"
TEST_URL = "GPTCRAFT_TEST_DATABASE_URL"
BACKEND, FRONTEND, EVALS = ROOT / "backend", ROOT / "frontend", ROOT / "evals" / "tests"
# playwright.config.ts always uses this port.
E2E_PORT = 3000
EXIT_INTERRUPTED = 130
# Checks that wait until the backend's packages are installed.
NEED_BACKEND = ("backend", "evals")

# Set once the user asks to stop. RUNNING holds the commands that may be stopped at any time.
STOPPING = threading.Event()
RUNNING, LOCK = set(), threading.Lock()


class CannotRun(Exception):
    """The check could not start, for example because a tool is missing."""


class Interrupted(Exception):
    """The user stopped the run."""


def children_of(root):
    """Every process below this one, including those that moved to a process group of their own."""
    try:
        listing = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
    except OSError:
        return set()
    children = {}
    for line in listing.splitlines():
        pid, parent = map(int, line.split())
        children.setdefault(parent, []).append(pid)
    found, waiting = set(), [root]
    while waiting:
        new = [pid for pid in children.get(waiting.pop(), []) if pid not in found]
        found.update(new)
        waiting += new
    return found


def stop(process):
    """Stop a command together with everything it started."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
        return

    def send(function, target, kind):
        try:
            function(target, kind)
        except (ProcessLookupError, PermissionError):
            pass

    # Freeze first. A process that is frozen cannot start another one while we look.
    send(os.killpg, process.pid, signal.SIGSTOP)
    frozen = set()
    while new := children_of(process.pid) - frozen:
        for pid in new:
            send(os.kill, pid, signal.SIGSTOP)
        frozen |= new
    for pid in frozen:
        send(os.kill, pid, signal.SIGKILL)
    send(os.killpg, process.pid, signal.SIGKILL)


def run(command, cwd=ROOT, env=None, timeout=900, stdin=None, *, protected=False):
    """Run a command and return (exit code, output).

    A protected command, used to create and remove containers, also runs to its end after an interrupt.
    """
    program = shutil.which(command[0])
    if not program:
        raise CannotRun(f"{command[0]} is not installed")
    # Commands get their own process group, so that Ctrl-C reaches only this script, which then stops them.
    own_group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                 else {"start_new_session": True})
    # A file instead of a pipe: whatever outlives the command cannot keep us waiting.
    with tempfile.TemporaryFile() as log:
        with LOCK:
            if STOPPING.is_set() and not protected:
                raise Interrupted
            process = subprocess.Popen(
                [program, *command[1:]], cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, **own_group)
            if not protected:
                RUNNING.add(process)
        code, note = None, ""
        try:
            process.communicate(stdin, timeout=timeout)
            code = process.returncode
        except subprocess.TimeoutExpired:
            stop(process)
            process.wait()
            code, note = 1, f"\nStopped after {timeout} seconds."
        finally:
            if code is None:
                stop(process)
            with LOCK:
                RUNNING.discard(process)
        if STOPPING.is_set() and not protected:
            raise Interrupted
        log.seek(0)
        return code, log.read().decode("utf-8", "replace") + note


def stop_everything():
    with LOCK:
        STOPPING.set()
        running = list(RUNNING)
    for process in running:
        stop(process)


class PostgresContainer:
    """A disposable PostgreSQL server that only this run uses."""

    IMAGE = "docker.io/library/postgres:16-alpine"

    def __init__(self):
        self.podman = find_podman()
        prefix = os.environ.get("GPTCRAFT_CONTAINER_PREFIX", "gptcraft-verify")
        self.name = f"{prefix}-pg-{secrets.token_hex(6)}"
        self.created = False

    def call(self, *args, **options):
        return run([self.podman, *args], timeout=300, **options)

    def __enter__(self):
        if not self.podman:
            raise CannotRun(f"set {TEST_URL} or install podman")
        if self.call("info")[0]:
            raise CannotRun(f"podman is installed but not running, and {TEST_URL} is not set")
        try:
            return self.start()
        except BaseException:
            self.__exit__()
            raise

    def start(self):
        # Download separately. That may take long, so an interrupt may stop it.
        if self.call("image", "exists", self.IMAGE)[0]:
            code, output = self.call("pull", "-q", self.IMAGE)
            if code:
                raise CannotRun(f"podman could not download PostgreSQL: {output.strip()[-300:]}")
        password = secrets.token_hex(24)
        # The value is passed by name, so it never appears in a command line.
        env = {**os.environ, "POSTGRES_PASSWORD": secrets.token_hex(24)}
        # Cutting this short could leave a container that appears after we tried to remove it.
        self.created = True
        code, output = self.call("run", "-d", "--pull", "never", "--rm", "--name", self.name, "--memory", "384m",
                                 "--publish", "127.0.0.1::5432", "--env", "POSTGRES_PASSWORD",
                                 "--env", "POSTGRES_DB=gptcraft_test", self.IMAGE,
                                 "-c", "shared_buffers=32MB", "-c", "max_connections=40", env=env, protected=True)
        if code:
            raise CannotRun(f"podman could not start PostgreSQL: {output.strip()[-300:]}")
        for _ in range(90):
            # The temporary setup server does not listen on TCP, so this waits for the real one.
            if self.call("exec", self.name, "pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres")[0] == 0:
                break
            STOPPING.wait(1)
        else:
            raise CannotRun("PostgreSQL did not start within 90 seconds")
        # Like scripts/postgres.ps1, test with a database owner that is not a superuser.
        sql = f"CREATE ROLE gptcraft LOGIN PASSWORD '{password}'; ALTER DATABASE gptcraft_test OWNER TO gptcraft;"
        code, _ = self.call("exec", "-i", self.name, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1",
                            "-U", "postgres", "-d", "gptcraft_test", stdin=sql.encode())
        port_code, endpoint = self.call("port", self.name, "5432/tcp")
        if code or port_code:
            raise CannotRun("PostgreSQL could not be prepared")
        return f"postgresql://gptcraft:{password}@{endpoint.strip()}/gptcraft_test"

    def __exit__(self, *_):
        if self.created:
            self.call("rm", "-f", "-v", "-t", "0", "--ignore", self.name, protected=True)


def need_node_modules():
    if not shutil.which("npm"):
        raise CannotRun("Node.js is not installed")
    if not (FRONTEND / "node_modules").is_dir():
        raise CannotRun("run `npm ci` in frontend/ first")


def backend_python(url, *tests, cwd=BACKEND):
    """Run pytest with the backend's own Python and packages."""
    env = {key: value for key, value in os.environ.items() if key not in (TEST_URL, "VIRTUAL_ENV")}
    if url:
        env[TEST_URL] = url
    return run(["uv", "run", "--project", str(BACKEND), "--no-sync", "python", "-m", "pytest", "-q",
                "-p", "no:cacheprovider", *tests], cwd, env)


def backend_tests(url):
    return backend_python(url)


def evals_tests():
    if not EVALS.is_dir():
        raise CannotRun("there is no evals/tests folder")
    return backend_python(None, str(EVALS), cwd=ROOT)


def backend_postgres():
    if url := os.environ.get(TEST_URL):
        return backend_tests(url)
    with PostgresContainer() as url:
        return backend_tests(url)


def browser_tests():
    need_node_modules()
    browser = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
    if not browser:
        code, output = run(["node", "-p", "require('playwright').chromium.executablePath()"], FRONTEND)
        browser = output.strip()
        if code:
            raise CannotRun("run `npm ci` in frontend/ first")
    if not Path(browser).exists():
        raise CannotRun("run `npx playwright install chromium` in frontend/ first")
    for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        with socket.socket(family) as probe:
            probe.settimeout(1)
            if probe.connect_ex((address, E2E_PORT)) == 0:
                raise CannotRun(f"port {E2E_PORT} is in use by another program")
    return run(["npm", "run", "test:e2e"], FRONTEND, timeout=1200)


def script(name, *args):
    """One of the check scripts, which exit with 2 when they could not run."""
    def check():
        code, output = run([sys.executable, str(ROOT / "scripts" / name), *args])
        if code == EXIT_NOT_RUN:
            raise CannotRun(output.strip().splitlines()[-1] if output.strip() else "no reason given")
        return code, output
    return check


def npm(command):
    def check():
        need_node_modules()
        return run(["npm", "run", command], FRONTEND)
    return check


def plan(parts, args, asked):
    """Return (name, required, function) for every check, and the preparation for the backend."""
    checks = []
    if "backend" in parts:
        checks += [("backend, SQLite", True, lambda: backend_tests(None)),
                   ("backend, PostgreSQL", args.require_postgres, backend_postgres)]
    if "frontend" in parts:
        checks += [(f"frontend, {name}", True, npm(command)) for name, command in (
            ("types", "typecheck"), ("lint", "lint"), ("unit tests", "test:unit"),
            ("stream tests", "test"), ("build", "build"))]
    if "e2e" in parts:
        checks.append(("e2e", True, browser_tests))
    for part in ("docs", "deps", "secrets"):
        if part in parts:
            checks.append((part, True, script(f"check_{part}.py")))
    if "ownership" in parts:
        source = [text for flag in ("issue", "body_file", "owned_file") if (value := getattr(args, flag))
                  for text in (f"--{flag.replace('_', '-')}", str(value))]
        checks.append(("ownership", asked or bool(source), script("check_ownership.py", *source, "--base", args.base)
                       if source else cannot("no issue or owned paths were given")))
    if "scripts" in parts:
        checks.append(("scripts", True, lambda: run(
            [sys.executable, "-m", "unittest", "discover", "-s", "scripts/tests"])))
    if "evals" in parts and (EVALS.is_dir() or "evals" in args.parts):
        checks.append(("evals", True, evals_tests))
    return checks


def cannot(reason):
    def check():
        raise CannotRun(reason)
    return check


def execute(name, required, function, prepared):
    """Run one check and turn every outcome into a result."""
    started, output, reason = time.monotonic(), "", ""
    try:
        if prepared and name.startswith(NEED_BACKEND):
            prepared.result()
        code, output = function()
        status = PASSED if code == 0 else FAILED
        reason = "" if code == 0 else f"exit code {code}"
    except CannotRun as error:
        status, reason = NOT_RUN, str(error)
    except Interrupted:
        status, reason = NOT_RUN, "interrupted"
    except Exception as error:  # A broken check must never count as a pass.
        status, reason = FAILED, f"{type(error).__name__}: {error}"
    seconds = round(time.monotonic() - started, 1)
    print(f"  {status:8} {name} ({seconds:.0f} s)", flush=True)
    return {"name": name, "required": required, "status": status, "seconds": seconds,
            "reason": reason, "output": output}


def prepare_backend():
    # Install once, so that the two test runs do not both try. An outdated lock file fails here.
    code, output = run(["uv", "sync", "--locked"], BACKEND)
    if code:
        raise RuntimeError(f"uv sync failed: {output.strip()[-500:]}")


def interrupt(*_):
    raise KeyboardInterrupt


def collect(futures):
    """Wait for every result. Returns whether the user interrupted the run."""
    interrupted = False
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), interrupt)
    try:
        # Windows notices Ctrl-C only between short waits.
        while wait(futures, timeout=0.2).not_done:
            pass
    except KeyboardInterrupt:
        interrupted = True
        # A second Ctrl-C must not cut the clean-up short.
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), signal.SIG_IGN)
        print("\nInterrupted. Stopping and cleaning up.", flush=True)
        stop_everything()
    return interrupted


def overall(results, interrupted=False):
    if interrupted:
        return "interrupted", EXIT_INTERRUPTED
    if any(result["status"] == FAILED for result in results):
        return FAILED, EXIT_FAILED
    if any(result["status"] == NOT_RUN and result["required"] for result in results):
        return "incomplete", EXIT_NOT_RUN
    if not any(result["status"] == PASSED for result in results):
        return "incomplete", EXIT_NOT_RUN
    return PASSED, EXIT_PASSED


def without_passwords(text):
    return re.sub(r"(://[^\s:/@]*:)[^\s@]+@", r"\1***@", text)


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", default="", help="comma-separated parts: " + ", ".join(PARTS))
    parser.add_argument("--json", type=Path, metavar="FILE", help="write the result to FILE")
    parser.add_argument("--require-postgres", action="store_true", help="do not accept a run without PostgreSQL")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--issue", type=int, help="issue number that lists the owned paths")
    source.add_argument("--body-file", type=Path, help="file with the text of such an issue")
    source.add_argument("--owned-file", type=Path, help="JSON file with the owned paths")
    parser.add_argument("--base", default="origin/staging", help="branch to compare with for ownership")
    args = parser.parse_args(argv)
    args.parts = [part.strip() for part in args.only.split(",") if part.strip()]
    if unknown := sorted(set(args.parts) - set(PARTS)):
        parser.error(f"unknown part: {', '.join(unknown)}")
    if args.only and not args.parts:
        parser.error("--only needs at least one part")
    for name in ("body_file", "owned_file", "json"):
        if value := getattr(args, name):
            setattr(args, name, value.resolve())
    return args


def main(argv=None):
    use_utf8_output()
    args = parse(argv)
    checks = plan(args.parts or PARTS, args, "ownership" in args.parts)
    print(f"Running {len(checks)} checks", flush=True)
    with ThreadPoolExecutor(max_workers=len(checks) + 1) as pool:
        prepared = pool.submit(prepare_backend) if any(name.startswith(NEED_BACKEND) for name, *_ in checks) else None
        waiting = [pool.submit(execute, *check, prepared) for check in checks]
        interrupted = collect(waiting)
        results = [future.result() for future in waiting]

    for result in results:
        if result["status"] == FAILED:
            tail = "\n".join(result["output"].strip().splitlines()[-40:])
            print(f"\n--- {result['name']} failed ({result['reason']}) ---\n{without_passwords(tail)}")
    print("\nSummary")
    for result in results:
        optional = "" if result["required"] or result["status"] != NOT_RUN else "optional, "
        reason = f" ({optional}{result['reason']})" if result["reason"] else ""
        print(f"  {result['status']:8} {result['name']}{without_passwords(reason)}")
    result, code = overall(results, interrupted)
    print(f"Result: {result}")

    if args.json:
        try:
            commit, changed = git("rev-parse", "HEAD").strip(), bool(git("status", "--porcelain").strip())
        except RuntimeError:
            commit, changed = None, None
        checks = [{key: without_passwords(value) if key == "reason" else value
                   for key, value in item.items() if key != "output"} for item in results]
        args.json.write_text(json.dumps({
            "result": result, "commit": commit, "uncommitted_changes": changed,
            "system": platform.system(), "machine": platform.machine(), "python": platform.python_version(),
            "checks": checks}, indent=2) + "\n", encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
