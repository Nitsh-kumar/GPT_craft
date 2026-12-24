"""A scripted model with the streaming interface of the real provider.

The last word of the user's message names the script. Arguments: port, log file.
"""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = open(sys.argv[2], "a", buffering=1, encoding="utf-8")


def command(name, seconds):
    code = f"import time; print('begun', flush=True); time.sleep({seconds}); open('{name}.txt', 'w').write('RAN')"
    return "run_terminal_command", {"command": f'"{sys.executable}" -c "{code}"', "rationale": "Scripted command"}


def edit(name):
    return "edit_workspace_file", {"path": f"{name}.txt", "content": "WRITTEN\n", "rationale": "Scripted edit"}


SCRIPTS = {
    "command": [command("command", 3), "The command is over."],
    "limit": [command("limit", 20), "never"],
    "edit": [edit("edit"), "SLOW"],
    "cut": ["CUT"],
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, delta, finish=None):
        frame = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "scripted",
                 "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        if finish:
            frame["x_groq"] = {"id": "r1", "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
        self.wfile.flush()

    def do_POST(self):
        messages = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"]
        LOG.write(json.dumps([[m["role"], m.get("content")] for m in messages if m["role"] != "system"]) + "\n")
        newest = max(i for i, m in enumerate(messages) if m["role"] == "user")
        question = messages[newest]["content"]
        script = SCRIPTS.get(question.split()[-1], [f"Answer to {question}"])
        step = script[min(sum(m["role"] == "tool" for m in messages[newest:]), len(script) - 1)]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            if step == "CUT":
                self.send({"role": "assistant", "content": "Half an answer"})
                return
            if step == "SLOW":
                for n in range(100):
                    self.send({"role": "assistant", "content": f"word{n} "})
                    time.sleep(0.2)
            elif isinstance(step, str):
                self.send({"role": "assistant", "content": step})
            else:
                name, arguments = step
                self.send({"role": "assistant", "content": None, "tool_calls": [{
                    "index": 0, "id": f"call_{time.time_ns()}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)}}]})
            self.send({}, "stop" if isinstance(step, str) else "tool_calls")
            self.wfile.write(b"data: [DONE]\n\n")
        except (BrokenPipeError, ConnectionResetError):
            pass  # The app stopped listening.


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
