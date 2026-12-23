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
r = {"os": sys.platform, "throttle": a.throttle, "expected": n}
p, out = launch("0", n)
until(lambda: "chat" in read(out), 90); d = read(out); r["agent_ports"] = ports(d["agent_pid"]) if "agent_pid" in d else "agent never started"
r["memory_mb"] = {k: round(psutil.Process(d[k]).memory_info().rss / 1e6) for k in ("app_pid", "agent_pid") if k in d}
r["finished"] = until(lambda: read(out).get("done"), a.seconds * 1.6 + 60); d = read(out)
until(lambda: p.poll() is not None, 10); r["clean_exit"] = p.poll(); r["agent_gone_after_quit"] = until(lambda: not psutil.pid_exists(d.get("agent_pid", -1)), 5)
r.update({k: d.get(k) for k in ("agent_ready_ms", "ui_ready_ms", "chat", "sent", "received", "gaps", "max_gap_ms", "hidden")})
if p.poll() is None: p.kill()
p, out = launch("1", 100000); until(lambda: "chat" in read(out), 60); pid = read(out).get("agent_pid", -1); p.kill(); t = time.time()
r["agent_gone_after_force_kill"] = pid > 0 and until(lambda: not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE, 5); r["force_kill_s"] = round(time.time() - t, 2)
r["PASS"] = bool(r["finished"] and r["received"] == n and r["gaps"] == 0 and r["agent_ports"] == [] and r["agent_gone_after_quit"] and r["agent_gone_after_force_kill"] and (r["chat"] or {}).get("has_text"))
print(json.dumps(r)); print(f"::notice title=desktop-spike {sys.platform} {a.seconds}s throttle={a.throttle}::{json.dumps(r)}"); sys.exit(0 if r["PASS"] else 1)
