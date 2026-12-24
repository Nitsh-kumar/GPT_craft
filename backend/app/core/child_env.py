"""The environment for programs that the app starts: commands and MCP servers.

They get what programs need to run, and none of the backend's own settings. This is an
allowlist on purpose: a new secret in the environment stays private without further work.
"""
import os
from collections.abc import Mapping

ALLOWED = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "LANG", "LANGUAGE", "TZ", "TMPDIR",
    # Windows programs do not start or find their folders without these.
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERNAME", "USERPROFILE",
    "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMW6432", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS",
})


def child_environment(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """`extra` holds variables that the user set for this one program."""
    # Windows ignores the case of names, so compare in one case everywhere.
    kept = {name: value for name, value in os.environ.items()
            if name.upper() in ALLOWED or name.upper().startswith("LC_")}
    return {**kept, **(extra or {})}
