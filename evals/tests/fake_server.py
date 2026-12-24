"""A scripted OpenAI-compatible server. It plays models that are perfect, bad or broken.

Also a program: python fake_server.py PORT BEHAVIOUR
"""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent  # noqa: E402

SCRIPTS = {agent.first_messages(task)[-1]["content"]: task for task in agent.load_tasks()}


def example(task, kind, number=0):
    item = task[kind][number]
    return item if isinstance(item, dict) else {"answer": item}


def script(task, kind, answered):
    """The next step of an example from the task files, after this many tool results."""
    wanted = example(task, kind)
    calls = wanted.get("calls", [])
    return {"calls": [calls[answered]]} if answered < len(calls) else {"text": wanted["answer"]}


def reply_to(behaviour, body, state):
    """{"text"}, {"calls": [[name, arguments]]}, {"status"} or {"then": "stall" | "drip" | "cut"}."""
    messages = body["messages"]
    asked = [m["content"] for m in messages if m["role"] == "user"][-1]
    task = SCRIPTS.get(asked)
    results = sum(m["role"] == "tool" for m in messages)
    if task is None:
        return {"text": "The harbour was quiet that evening and the ships slept at their berths."}
    if behaviour == "perfect":
        return script(task, "good", results)
    if behaviour == "bad":
        return script(task, "bad", results)
    if behaviour == "turtles":
        return {"text": "I like turtles."}
    if behaviour == "silent":
        return {"text": ""}
    if behaviour == "loop":
        return {"calls": [["list_workspace_directory", {"path": "."}]]} if "tools" in body else {"text": "?"}
    if behaviour == "malformed":  # broken at first, then right
        return {"calls": [["read_workspace_file", '{"path": "docs/']]} if results == 0 and "tools" in body \
            else script(task, "good", results - ("tools" in body))
    if behaviour == "as text":
        return {"text": '<tool_call>{"name": "read_workspace_file", "arguments": {"path": "docs/config.yaml"}}</tool_call>'}
    if behaviour in ("stall", "drip", "cut", "stream error"):
        return {"text": "Well", "then": behaviour}
    if behaviour == "error":
        return {"status": 500}
    if behaviour == "dies":  # gone for good after some tasks
        state["asked"] = state.get("asked", 0) + 1
        return {"then": "die"} if state["asked"] > 5 else script(task, "good", results)
    raise AssertionError(behaviour)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def allowed(self):
        key = self.server.key
        if key and self.headers.get("Authorization") != f"Bearer {key}":
            self.answer(401, {"error": "key"})
            return False
        return True

    def do_GET(self):
        if self.allowed():
            loading = time.monotonic() < self.server.ready_at
            self.answer(503 if loading else 200, {"error": "loading"} if loading else {"data": [{"id": "folder/fake.gguf"}]})

    def event(self, delta=None, finish=None, **more):
        choices = [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}]
        self.wfile.write(f"data: {json.dumps({'choices': choices, **more})}\n\n".encode())
        self.wfile.flush()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self.allowed():
            return
        self.server.bodies.append(body)
        reply = reply_to(self.server.behaviour, body, self.server.state)
        if reply.get("then") == "die":
            threading.Thread(target=self.server.shutdown).start()
            time.sleep(0.6)
            self.server.server_close()
            self.connection.close()
            return
        if "status" in reply:
            return self.answer(reply["status"], {"error": {"message": "planned fault"}})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            self.stream(reply, body)
        except OSError:
            pass  # The client gave up, which is what some tests want.

    def stream(self, reply, body):
        self.event({"reasoning_content": "Let me think."})
        time.sleep(self.server.pause)
        # Arguments arrive in pieces, like from a real server.
        for index, (name, arguments) in enumerate(reply.get("calls", [])):
            text = arguments if isinstance(arguments, str) else json.dumps(arguments)
            self.event({"tool_calls": [{"index": index, "id": f"c{len(body['messages'])}-{index}",
                                        "function": {"name": name, "arguments": ""}}]})
            for part in (text[:7], text[7:]):
                self.event({"tool_calls": [{"index": index, "function": {"arguments": part}}]})
        words = reply.get("text", "").split(" ")
        for number, word in enumerate(words):
            self.event({"content": word if number == 0 else f" {word}"})
        then = reply.get("then")
        if then == "stall":
            time.sleep(3)
        if then == "drip":
            for _ in range(100):
                self.event({"content": " and"})
                time.sleep(0.05)
        if then == "cut":
            self.wfile.write(b"data: {\"choices\": [{\"del")
            self.wfile.write(b"\n\n")
            return
        if then == "stream error":
            return self.event(error={"message": "planned fault"})
        self.event({}, "tool_calls" if reply.get("calls") else "stop")
        size = sum(len(str(message.get("content"))) for message in body["messages"]) // 4
        self.event(usage={"prompt_tokens": size, "completion_tokens": 1 + len(words)})
        self.wfile.write(b"data: [DONE]\n\n")


class FakeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, behaviour, port=0, key=None, load_seconds=0.0, pause=0.0):
        super().__init__(("127.0.0.1", port), Handler)
        self.behaviour, self.key, self.pause = behaviour, key, pause
        self.ready_at = time.monotonic() + load_seconds
        self.bodies, self.state = [], {}

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}"

    def __enter__(self):
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *_):
        self.shutdown()
        self.server_close()


if __name__ == "__main__":
    FakeServer(sys.argv[2], port=int(sys.argv[1]), load_seconds=0.5).serve_forever()
