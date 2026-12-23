"""Facts about this computer that affect a result: power, memory use, processor. No names or serial numbers."""
import csv
import os
import platform
import re
import shutil
import subprocess
from urllib.parse import urlsplit

STOP_BELOW_PERCENT = 40


def output(*command):
    if not shutil.which(command[0]):
        return ""
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def power():
    """{"source": mains, battery or unknown, "percent": number or None}. Known on a Mac only."""
    text = output("pmset", "-g", "batt")
    source = "battery" if "'Battery Power'" in text else "mains" if "'AC Power'" in text else "unknown"
    percent = re.search(r"(\d+)%", text)
    return {"source": source, "percent": int(percent[1]) if percent else None}


def too_low(state):
    return state["source"] == "battery" and state["percent"] is not None and state["percent"] < STOP_BELOW_PERCENT


def description():
    chip = output("sysctl", "-n", "machdep.cpu.brand_string").strip() or platform.processor() or None
    memory = output("sysctl", "-n", "hw.memsize").strip()
    if not memory and hasattr(os, "sysconf") and "SC_PHYS_PAGES" in os.sysconf_names:
        memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return {"system": platform.system(), "arch": platform.machine(), "chip": chip,
            "memory_gb": round(int(memory) / 2**30) if memory else None}


def listening_pid(url):
    """The process behind a server on this computer, if we are allowed to see it."""
    parts = urlsplit(url)
    if parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        return None
    found = output("lsof", "-nP", f"-iTCP:{parts.port or 80}", "-sTCP:LISTEN", "-t").split()
    return int(found[0]) if found else None


def memory_mb(pid):
    """Resident memory of a process and everything it started, or None."""
    if pid is None:
        return None
    if os.name == "nt":
        rows = list(csv.reader(output("tasklist", "/FO", "CSV", "/NH", "/FI", f"PID eq {pid}").splitlines()))
        digits = re.sub(r"\D", "", rows[0][4]) if rows and len(rows[0]) > 4 else ""
        return round(int(digits) / 1024) if digits else None
    size, children = {}, {}
    for line in output("ps", "-A", "-o", "pid=,ppid=,rss=").splitlines():
        process, parent, kilobytes = (int(part) for part in line.split())
        size[process] = kilobytes
        children.setdefault(parent, []).append(process)
    total, waiting = 0, [pid] if pid in size else []
    while waiting:
        process = waiting.pop()
        total += size[process]
        waiting += children.get(process, [])
    return round(total / 1024) or None
