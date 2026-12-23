"""Runs the spike and checks it from outside. Usage: python check.py <app> <python> --seconds N [--throttle off]"""
import argparse, json, os, pathlib, subprocess, sys, tempfile, time
import psutil
a = argparse.ArgumentParser(); a.add_argument("app"); a.add_argument("python"); a.add_argument("--seconds", type=int, default=30); a.add_argument("--throttle", default="default"); a = a.parse_args()
here = pathlib.Path(__file__).parent; ms = 50; n = a.seconds * 1000 // ms
def launch(hold, count):
    out = pathlib.Path(tempfile.mkdtemp()) / "out.json"
    env = {**os.environ, "SPIKE_PYTHON": os.path.abspath(a.python), "SPIKE_AGENT": str((here / "agent/agent.py").resolve()), "SPIKE_OUT": str(out),
           "SPIKE_N": str(count), "SPIKE_MS": str(ms), "SPIKE_HOLD": hold, "SPIKE_THROTTLE": a.throttle, "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.Popen([os.path.abspath(a.app)], env=env), out
def read(p):
    try: return json.loads(p.read_text())
    except Exception: return {}
def until(f, s):
    end = time.time() + s
    while time.time() < end:
        if f(): return True
        time.sleep(.25)
    return False
def ports(pid):
    try: ps = [psutil.Process(pid)] + psutil.Process(pid).children(recursive=True)
    except psutil.Error: return ["process gone"]
    return [c.laddr.port for p in ps for c in p.net_connections() if c.status == psutil.CONN_LISTEN]
def tree(pid):
    try: p = psutil.Process(pid); return [p] + p.children(recursive=True)
    except psutil.Error: return []
def alive(ps):
    out = []
    for p in ps:
        try:
            if p.is_running() and p.status() != psutil.STATUS_ZOMBIE: out.append(p.name())
        except psutil.Error: pass
    return out
r = {"os": sys.platform, "throttle": a.throttle, "expected": n}
p, out = launch("0", n)
until(lambda: "chat" in read(out), 90); d = read(out); r["agent_ports"] = ports(d["agent_pid"]) if "agent_pid" in d else "agent never started"
T1 = tree(d.get("agent_pid", -1)); r["agent_processes"] = [[x.name(), round(x.memory_info().rss / 1e6)] for x in T1]; r["ports_checked_on"] = len(T1)
r["finished"] = until(lambda: read(out).get("done"), a.seconds * 1.6 + 60); d = read(out)
until(lambda: p.poll() is not None, 10); r["clean_exit"] = p.poll(); r["agent_gone_after_quit"] = bool(T1) and until(lambda: not alive(T1), 5)
r.update({k: d.get(k) for k in ("agent_ready_ms", "ui_ready_ms", "chat", "sent", "received", "gaps", "max_gap_ms", "hidden", "window_visible")})
if p.poll() is None: p.kill()
p, out = launch("1", 100000); until(lambda: "chat" in read(out), 60); T2 = tree(read(out).get("agent_pid", -1)); p.kill(); t = time.time()
r["agent_gone_after_force_kill"] = bool(T2) and until(lambda: not alive(T2), 5); r["force_kill_s"] = round(time.time() - t, 2); r["left_over"] = alive(T2)
starts = []
for _ in range(4):
    p, out = launch("1", 100000); until(lambda: "agent_ready_ms" in read(out) and "ui_ready_ms" in read(out) and "chat" in read(out), 60); x = read(out); starts.append([x.get("ui_ready_ms"), x.get("agent_ready_ms")]); p.kill(); time.sleep(1)
r["starts_ui_agent_ms"] = starts
r["PASS"] = bool(r["finished"] and r["received"] == n and r["gaps"] == 0 and r["agent_ports"] == [] and r["agent_gone_after_quit"] and r["agent_gone_after_force_kill"] and r["window_visible"] is False and (r["chat"] or {}).get("has_text"))
print(json.dumps(r)); print(f"::notice title=desktop-spike {sys.platform} {a.seconds}s throttle={a.throttle}::{json.dumps(r)}"); sys.exit(0 if r["PASS"] else 1)
