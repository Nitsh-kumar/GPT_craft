"""An interrupted run stops everything it started, says so, and still removes its container."""
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import verify

# Browser tests move their helpers to a process group of their own. Those are found through `ps`,
# which some sandboxes forbid. There the grandchild stays in its parent's group.
CAN_LIST_PROCESSES = os.name != "nt" and bool(verify.children_of(1))
RUNNER = """
import os, sys
sys.path.insert(0, sys.argv[1])
import verify
grandchild = ("import sys, time\\n"
              "while True:\\n    open(sys.argv[1], 'a').write('x'); time.sleep(0.05)")
child = ("import subprocess, sys, time, os\\n"
         "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]], start_new_session=sys.argv[3] == 'True')\\n"
         "time.sleep(120)")
verify.plan = lambda *_: [
    ("quick", True, lambda: (0, "")),
    ("slow", True, lambda: verify.run([sys.executable, "-c", child, grandchild, sys.argv[2], sys.argv[4]]))]
sys.exit(verify.main(["--json", sys.argv[3]]))
"""


class Interrupt(unittest.TestCase):
    def test_everything_stops_promptly(self):
        with tempfile.TemporaryDirectory() as folder:
            beats, report = Path(folder, "beats"), Path(folder, "report.json")
            windows = os.name == "nt"
            runner = subprocess.Popen(
                [sys.executable, "-c", RUNNER, str(SCRIPTS), str(beats), str(report), str(CAN_LIST_PROCESSES)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if windows else 0)
            self.addCleanup(runner.stdout.close)
            self.addCleanup(runner.kill)
            deadline = time.monotonic() + 30
            while not beats.exists():
                self.assertLess(time.monotonic(), deadline, "the check did not start")
                time.sleep(0.05)
            started = time.monotonic()
            runner.send_signal(signal.CTRL_BREAK_EVENT if windows else signal.SIGINT)
            output, _ = runner.communicate(timeout=20)
            self.assertLess(time.monotonic() - started, 10)
            self.assertEqual(130, runner.returncode, output)
            self.assertIn("Result: interrupted", output)
            self.assertIn('"result": "interrupted"', report.read_text("utf-8"))
            size = beats.stat().st_size
            time.sleep(0.5)
            self.assertEqual(size, beats.stat().st_size, "a grandchild is still running")

    def test_container_is_removed_and_its_creation_is_never_cut_short(self):
        calls = []

        def run(command, *, protected=False, **_):
            calls.append((command[1], protected))
            if command[1] == "exec":
                verify.STOPPING.set()
                raise verify.Interrupted
            return 0, ""

        self.addCleanup(verify.STOPPING.clear)
        with mock.patch.object(verify, "find_podman", return_value="podman"), mock.patch.object(verify, "run", run):
            with self.assertRaises(verify.Interrupted), verify.PostgresContainer():
                self.fail("the container was never ready")
        self.assertIn(("run", True), calls)
        self.assertEqual(("rm", True), calls[-1])

    def test_nothing_new_starts_after_an_interrupt(self):
        verify.STOPPING.set()
        self.addCleanup(verify.STOPPING.clear)
        with self.assertRaises(verify.Interrupted):
            verify.run([sys.executable, "-c", ""])
        self.assertEqual(0, verify.run([sys.executable, "-c", ""], protected=True)[0])


if __name__ == "__main__":
    unittest.main()
