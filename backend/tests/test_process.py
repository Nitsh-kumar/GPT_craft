"""A command ends together with everything it started."""
import ctypes
import io
import os
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from app.ai.tools import process
from app.ai.tools.process import run_command

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="uses POSIX processes")


def python(code):
    return f'"{sys.executable}" -c "{code}"'


def stop_after(path):
    return lambda: path.exists()


def test_output_and_exit_code_are_kept(tmp_path):
    done = run_command(python("import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"), str(tmp_path), 20)
    assert (done.returncode, done.stdout, done.stderr) == (3, "out\n", "err\n")
    assert (done.ended_by, done.left_running, done.background_ended) == (None, False, False)


def test_long_output_does_not_block_the_command(tmp_path):
    done = run_command(python("print('x' * 5_000_000)"), str(tmp_path), 20)
    assert done.returncode == 0 and len(done.stdout) == process.MAX_CAPTURED_BYTES


@posix_only
@pytest.mark.parametrize("command", [
    "touch begun; sleep 1.5; touch late",
    "(touch begun; sleep 1.5; touch late) & wait",
    "(touch begun; sleep 1.5; touch late) >/dev/null 2>&1 & sleep 5",
    "trap '' TERM; touch begun; sleep 1.5; sleep 1.5; touch late",
    python("import subprocess; subprocess.Popen(['sh', '-c', 'touch begun; sleep 1.5; touch late'], "
           "start_new_session=True).wait()"),
], ids=["simple", "waiting", "background", "ignores-requests", "own-group"])
def test_stop_ends_every_process(tmp_path, command):
    done = run_command(command, str(tmp_path), 20, stop_after(tmp_path / "begun"))
    assert (done.ended_by, done.left_running) == ("stop", False)
    time.sleep(3.2 if "trap" in command else 1.7)
    assert not (tmp_path / "late").exists()


@posix_only
def test_command_that_ended_before_the_stop_keeps_its_result(tmp_path, monkeypatch):
    """The command exits by itself after Stop was seen, but before a signal is sent."""
    find = process.PosixProcesses.end

    def late(self, *args):
        time.sleep(0.5)
        return find(self, *args)

    monkeypatch.setattr(process.PosixProcesses, "end", late)
    done = run_command("touch begun; sleep 0.2; exit 3", str(tmp_path), 20, stop_after(tmp_path / "begun"))
    assert (done.ended_by, done.returncode, done.left_running) == (None, 3, False)


@posix_only
def test_command_that_answers_the_request_to_end_was_stopped(tmp_path):
    done = run_command("trap 'exit 0' TERM; touch begun; sleep 5 & wait", str(tmp_path), 20,
                       stop_after(tmp_path / "begun"))
    assert (done.ended_by, done.returncode) == ("stop", 0)


@posix_only
def test_group_is_signalled_only_while_its_id_is_reserved(tmp_path, monkeypatch):
    """Until the command is reaped, the system cannot give its id to another program."""
    states, kill = [], os.killpg

    def checked(group, number):
        states.append(os.waitid(os.P_PID, group, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None)
        return kill(group, number)

    monkeypatch.setattr(process.os, "killpg", checked)
    run_command("sleep 20 >/dev/null 2>&1 & exit 0", str(tmp_path), 20)
    assert states and all(states)


@posix_only
def test_background_process_ends_with_its_command(tmp_path):
    done = run_command("(sleep 1; touch late) >/dev/null 2>&1 & echo ready", str(tmp_path), 20)
    assert (done.returncode, done.stdout, done.background_ended) == (0, "ready\n", True)
    time.sleep(1.2)
    assert not (tmp_path / "late").exists()


@posix_only
def test_process_that_detached_itself_is_not_reported_as_ended(tmp_path):
    detach = ("import os, time; os.fork() and os._exit(0); os.setsid(); os.fork() and os._exit(0); "
              "open('pid', 'w').write(str(os.getpid())); os.rename('pid', 'begun'); time.sleep(20)")
    try:
        done = run_command(python(detach) + " ; sleep 20", str(tmp_path), 20, stop_after(tmp_path / "begun"))
        # Linux can find it by the pipe it holds. Elsewhere it is reported instead.
        assert (done.ended_by, done.left_running) == ("stop", sys.platform != "linux")
    finally:
        try:
            os.kill(int((tmp_path / "begun").read_text()), signal.SIGKILL)
            assert sys.platform != "linux"
        except ProcessLookupError:
            assert sys.platform == "linux"


@posix_only
def test_time_limit_ends_every_process(tmp_path):
    began = time.monotonic()
    done = run_command("(sleep 2; touch late) & sleep 2; touch late", str(tmp_path), 0.5)
    assert (done.ended_by, done.left_running) == ("timeout", False) and time.monotonic() - began < 2
    time.sleep(2)
    assert not (tmp_path / "late").exists()


@posix_only
def test_other_programs_are_left_alone(tmp_path):
    other = subprocess.Popen(["sleep", "20"])
    try:
        run_command("touch begun; sleep 20", str(tmp_path), 20, stop_after(tmp_path / "begun"))
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


@posix_only
def test_nothing_is_left_open(tmp_path):
    def open_files():
        return len(os.listdir("/dev/fd"))

    run_command("true", str(tmp_path), 20)
    before = open_files()
    for _ in range(5):
        run_command("true", str(tmp_path), 20)
    with pytest.raises(OSError):
        run_command("true", str(tmp_path / "missing"), 20)
    assert open_files() == before


# Windows: the calls and their order. These tests do not replace a run on Windows.


class FakeJobs:
    def __init__(self, processes=1, fail=None):
        self.log, self.processes, self.fail = [], processes, fail

    def __getattr__(self, name):
        def record(*args):
            self.log.append((name, *args))
            if name == self.fail:
                raise OSError(name)
            if name == "terminate":
                self.processes = 0
            return {"create": "job", "active": self.processes}.get(name)
        return record


def test_windows_command_is_in_its_job_before_it_runs():
    api = FakeJobs()
    job = process.WindowsProcesses(api)
    assert job.options["creationflags"] & process.CREATE_SUSPENDED
    job.started(SimpleNamespace(_handle=7))
    assert api.log == [("create",), ("assign", "job", 7), ("resume", 7)]
    assert job.running() and job.end(SimpleNamespace(wait=lambda timeout: process.ENDED_BY_US)).gone and not job.running()
    assert ("terminate", "job", process.ENDED_BY_US) in api.log


@pytest.mark.parametrize("code,stopped", [(0, False), (1, False), (process.ENDED_BY_US, True)])
def test_windows_result_tells_whether_the_command_was_ended(code, stopped):
    ended = process.WindowsProcesses(FakeJobs()).end(SimpleNamespace(wait=lambda timeout: code))
    assert ended.interrupted is stopped


def test_windows_failure_to_end_is_not_reported_as_ended():
    assert process.WindowsProcesses(FakeJobs(fail="terminate")).end(SimpleNamespace(wait=lambda timeout: 0)).gone is False


@pytest.mark.parametrize("fail", ["assign", "resume"])
def test_windows_command_that_cannot_be_controlled_is_never_started(monkeypatch, tmp_path, fail):
    api, killed = FakeJobs(fail=fail), threading.Event()

    class Suspended:
        _handle = 7
        stdout, stderr = io.BufferedReader(io.BytesIO()), io.BufferedReader(io.BytesIO())
        kill = staticmethod(killed.set)
        wait = staticmethod(lambda: 1)

    monkeypatch.setattr(process, "sys", SimpleNamespace(platform="win32"))
    job = process.WindowsProcesses(api)
    monkeypatch.setattr(process, "WindowsProcesses", lambda: job)
    monkeypatch.setattr(process.subprocess, "Popen", lambda *args, **options: Suspended())
    with pytest.raises(OSError):
        run_command("echo", str(tmp_path), 5)
    assert killed.is_set() and api.log[-1] == ("close", "job")


def test_windows_structures_have_the_documented_size():
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(process._ExtendedLimits) == 144
        assert ctypes.sizeof(process._Accounting) == 48
