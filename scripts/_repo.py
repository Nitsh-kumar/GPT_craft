"""Shared helpers for the repository scripts. Standard library only."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("These scripts need Python 3.11 or newer. The project uses Python 3.14.")

ROOT = Path(__file__).resolve().parent.parent

# Exit codes shared by the check scripts, so that verify.py can tell a failed
# check from one that could not run.
PASSED, FAILED, NOT_RUN = 0, 1, 2


def use_utf8_output():
    """Windows consoles may use a code page that cannot print file names."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def git(*args, root=ROOT):
    """Run git and return its output. Raises RuntimeError with git's own message."""
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    except FileNotFoundError:
        raise RuntimeError("git is not installed") from None
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip() or "git failed")
    return result.stdout.decode("utf-8", "surrogateescape")


def repo_files(root=ROOT):
    """Tracked files plus new files that Git does not ignore, still present on disk."""
    names = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", root=root)
    return sorted({name for name in names.split("\0") if name and (Path(root) / name).is_file()})


def find_podman():
    """Path of the podman program, or None."""
    found = shutil.which("podman")
    if not found and os.name == "nt":
        candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Podman/podman.exe"
        found = str(candidate) if candidate.is_file() else None
    return found
