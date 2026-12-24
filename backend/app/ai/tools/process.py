"""Run a shell command, and end it together with every program it started that can be found.

This is not a sandbox. On a Mac and on Linux a program can detach itself from its command
and close everything it inherited. Nothing then connects the two, so it goes on running
unseen. Callers must say so and never claim that everything has ended.

POSIX: the command gets its own process group. It also inherits one end of a pipe, which
stays open while a program holds it, so most programs that left the group are noticed.
Linux can also find and end those; macOS cannot.
Windows: the command is put in a job object before it runs its first instruction. Every
program it starts belongs to the job.
"""
import ctypes
import locale
import os
import select
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, NamedTuple, Optional

from app.core.child_env import child_environment

MAX_CAPTURED_BYTES = 1024 * 1024
POLL_SECONDS = 0.05
END_GRACE_SECONDS = 1.0  # Between asking processes to end and forcing them.
END_WAIT_SECONDS = 2.0


@dataclass(frozen=True)
class CommandResult:
    returncode: Optional[int]
    stdout: str
    stderr: str
    ended_by: Optional[str]  # "stop", "timeout", or None if the command finished by itself.
    left_running: bool  # A process it started was seen and could not be ended.
    background_ended: bool  # It finished, and processes it had left behind were ended.


class Ended(NamedTuple):
    gone: bool  # No process is known to be running.
    interrupted: bool  # The command itself was still running when it was ended.
    others: bool  # It had exited by itself, and processes it had left behind were running.


class PosixProcesses:
    def __init__(self):
        self._alive, self._held = os.pipe()
        self._poll = select.poll()
        self._poll.register(self._alive, select.POLLIN | select.POLLHUP)
        self.options = {"start_new_session": True, "pass_fds": (self._held,)}
        self._root = None

    def started(self, process) -> None:
        self._root = process.pid
        os.close(self._held)
        self._held = None

    def running(self) -> bool:
        while self._poll.poll(0):
            if not os.read(self._alive, 4096):
                return False
        return True

    def _members(self) -> set[int]:
        """The group and all descendants, also those that moved to another group."""
        if sys.platform == "linux":  # Small containers have no ps.
            rows, members = self._read_proc()
        else:
            listing = subprocess.run(
                ["ps", "-A", "-o", "pid=,ppid=,pgid="], capture_output=True, text=True, timeout=5)
            rows, members = [tuple(map(int, line.split())) for line in listing.stdout.splitlines()], set()
        members |= {pid for pid, _, group in rows if group == self._root}
        found = members | {self._root}
        while found:
            found = {pid for pid, parent, _ in rows if parent in found} - members
            members |= found
        return members

    def _read_proc(self) -> tuple[list[tuple[int, int, int]], set[int]]:
        """Return (pid, parent, group) of every process, and the ids of those that hold the pipe."""
        pipe, rows, holders = os.readlink(f"/proc/self/fd/{self._alive}"), [], set()
        for entry in os.listdir("/proc"):
            if not entry.isdigit() or int(entry) == os.getpid():
                continue
            try:
                with open(f"/proc/{entry}/stat", encoding="utf-8", errors="replace") as stat:
                    parent, group = stat.read().rpartition(")")[2].split()[1:3]
                rows.append((int(entry), int(parent), int(group)))
                if any(os.readlink(fd.path) == pipe for fd in os.scandir(f"/proc/{entry}/fd")):
                    holders.add(int(entry))
            except OSError:
                continue  # It has exited, or it belongs to another user.
        return rows, holders

    def _send(self, number, others: set[int]) -> None:
        try:
            os.killpg(self._root, number)
        except (ProcessLookupError, PermissionError):
            pass  # PermissionError is what macOS answers when only finished processes remain.
        for pid in others:
            try:
                os.kill(pid, number)
            except (ProcessLookupError, PermissionError):
                pass

    def exited(self, process) -> bool:
        """Whether the command has exited. It is not reaped, which keeps its id from being reused."""
        return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None

    def _freeze(self, process) -> bool:
        """Pause the group. Returns False if the command had already exited by itself."""
        self._send(signal.SIGSTOP, set())
        deadline = time.monotonic() + END_GRACE_SECONDS
        while time.monotonic() < deadline:
            state = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WSTOPPED | os.WNOHANG | os.WNOWAIT)
            if state is not None:
                return state.si_code == os.CLD_STOPPED
            time.sleep(0.001)
        return True

    def end(self, process) -> Ended:
        """End every process that can be found."""
        def outside() -> set[int]:
            try:
                return self._members() - {self._root}
            except (OSError, ValueError, subprocess.SubprocessError):
                return set()  # The group is still ended.

        interrupted = self._freeze(process)
        others = not interrupted and self.running()
        self._send(signal.SIGTERM, outside())
        self._send(signal.SIGCONT, set())
        gone = self._gone(process, END_GRACE_SECONDS)
        if not gone:
            # Look again: a process may have started another one in the meantime.
            self._send(signal.SIGKILL, outside())
            gone = self._gone(process, END_WAIT_SECONDS)
        return Ended(gone, interrupted, others)

    def _gone(self, process, seconds) -> bool:
        deadline = time.monotonic() + seconds
        while not self.exited(process) or self.running():
            if time.monotonic() >= deadline:
                return False
            time.sleep(POLL_SECONDS / 5)
        return True

    def close(self) -> None:
        for fd in (self._alive, self._held):
            if fd is not None:
                os.close(fd)


CREATE_SUSPENDED = 0x4
ENDED_BY_US = 0xE0470001  # An exit code that no command returns by itself.
KILL_ON_JOB_CLOSE = 0x2000
BASIC_ACCOUNTING, EXTENDED_LIMITS = 1, 9


# Fixed-width fields, so that the layout does not depend on the system reading this file.
class _BasicLimits(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", ctypes.c_uint32),
                ("minimum", ctypes.c_size_t), ("maximum", ctypes.c_size_t), ("active_limit", ctypes.c_uint32),
                ("affinity", ctypes.c_size_t), ("priority", ctypes.c_uint32), ("scheduling", ctypes.c_uint32)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("basic", _BasicLimits), ("io", ctypes.c_uint64 * 6), ("process_memory", ctypes.c_size_t),
                ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]


class _Accounting(ctypes.Structure):
    _fields_ = [("times", ctypes.c_int64 * 4), ("faults", ctypes.c_uint32), ("total", ctypes.c_uint32),
                ("active", ctypes.c_uint32), ("terminated", ctypes.c_uint32)]


class JobApi:
    """The Windows calls that are needed, with failures turned into OSError."""

    def __init__(self):
        kernel, handle, uint, pointer = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
        self._resume = ctypes.WinDLL("ntdll").NtResumeProcess
        self._resume.argtypes, self._resume.restype = [handle], ctypes.c_int32
        kernel.CreateJobObjectW.argtypes, kernel.CreateJobObjectW.restype = [pointer, ctypes.c_wchar_p], handle
        kernel.SetInformationJobObject.argtypes = [handle, ctypes.c_int, pointer, uint]
        kernel.QueryInformationJobObject.argtypes = [handle, ctypes.c_int, pointer, uint, pointer]
        kernel.AssignProcessToJobObject.argtypes = [handle, handle]
        kernel.TerminateJobObject.argtypes = [handle, uint]
        kernel.CloseHandle.argtypes = [handle]
        self._kernel = kernel

    def _check(self, worked):
        if not worked:
            raise ctypes.WinError(ctypes.get_last_error())
        return worked

    def create(self):
        job = self._check(self._kernel.CreateJobObjectW(None, None))
        limits = _ExtendedLimits()
        limits.basic.flags = KILL_ON_JOB_CLOSE
        self._check(self._kernel.SetInformationJobObject(
            job, EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)))
        return job

    def assign(self, job, process):
        self._check(self._kernel.AssignProcessToJobObject(job, process))

    def resume(self, process):
        if self._resume(process) < 0:
            raise OSError("The command could not be started")

    def active(self, job) -> int:
        found = _Accounting()
        self._check(self._kernel.QueryInformationJobObject(
            job, BASIC_ACCOUNTING, ctypes.byref(found), ctypes.sizeof(found), None))
        return found.active

    def terminate(self, job, code):
        self._check(self._kernel.TerminateJobObject(job, code))

    def close(self, job):
        self._kernel.CloseHandle(job)


class WindowsProcesses:
    def __init__(self, api=None):
        self._api = api or JobApi()
        self._job = self._api.create()
        self.options = {"creationflags": CREATE_SUSPENDED}

    def started(self, process) -> None:
        # The process is still suspended, so nothing has run if one of these fails.
        self._api.assign(self._job, int(process._handle))
        self._api.resume(int(process._handle))

    def running(self) -> bool:
        return self._api.active(self._job) > 0

    def exited(self, process) -> bool:
        return process.poll() is not None

    def end(self, process) -> Ended:
        gone = self._terminate()
        try:
            interrupted = process.wait(timeout=END_WAIT_SECONDS) == ENDED_BY_US
        except subprocess.TimeoutExpired:
            interrupted = True
        return Ended(gone, interrupted, False)

    def _terminate(self) -> bool:
        try:
            self._api.terminate(self._job, ENDED_BY_US)
            deadline = time.monotonic() + END_WAIT_SECONDS
            while self.running():
                if time.monotonic() >= deadline:
                    return False
                time.sleep(POLL_SECONDS / 5)
        except OSError:
            return False
        return True

    def close(self) -> None:
        self._api.close(self._job)  # Also ends whatever is left in the job.


class _Output(threading.Thread):
    """Keeps the start of a stream and reads on, so that the command never waits for a reader."""

    def __init__(self, stream):
        super().__init__(daemon=True)
        self._stream, self._kept = stream, bytearray()
        self.start()

    def run(self):
        with self._stream:
            while data := self._stream.read1(65536):
                self._kept += data[:MAX_CAPTURED_BYTES - len(self._kept)]

    def text(self) -> str:
        self.join(1)  # A process that could not be ended may still hold the stream.
        text = bytes(self._kept).decode(locale.getencoding(), errors="replace")
        return text.replace("\r\n", "\n").replace("\r", "\n")


def run_command(command: str, cwd: str, timeout: float, stopped: Callable[[], bool] = lambda: False) -> CommandResult:
    """Run a command to its end, until `stopped` answers True, or until the time limit."""
    processes = WindowsProcesses() if sys.platform == "win32" else PosixProcesses()
    try:
        process = subprocess.Popen(command, shell=True, cwd=cwd, env=child_environment(), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, **processes.options)
        outputs = [_Output(process.stdout), _Output(process.stderr)]
        try:
            processes.started(process)
        except BaseException:
            process.kill()
            process.wait()
            raise
        deadline = time.monotonic() + timeout
        ended_by = None
        while not processes.exited(process) or any(output.is_alive() for output in outputs):
            if stopped():
                ended_by = "stop"
            elif time.monotonic() >= deadline:
                ended_by = "timeout"
            if ended_by:
                break
            time.sleep(POLL_SECONDS)
        ended = Ended(gone=True, interrupted=False, others=False)
        # What is left in the background is ended too, because a later stop would not reach it.
        if ended_by or (processes.running() and not _ends_soon(processes)):
            ended = processes.end(process)
        if not ended.interrupted:
            ended_by = None  # It finished by itself just before it would have been ended.
        return CommandResult(
            returncode=process.poll(), stdout=outputs[0].text(), stderr=outputs[1].text(), ended_by=ended_by,
            left_running=not ended.gone, background_ended=ended.others and ended.gone)
    finally:
        processes.close()


def _ends_soon(processes) -> bool:
    """Processes of a finished command may need a moment to exit."""
    deadline = time.monotonic() + 0.2
    while processes.running():
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SECONDS / 5)
    return True
