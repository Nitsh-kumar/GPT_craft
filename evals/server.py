"""A small client for OpenAI-compatible servers. It streams, so that waiting times can be measured."""
import json
import re
import statistics
import time
from dataclasses import dataclass, field

import httpx

THINKING = re.compile(r"<think>.*?(?:</think>|\Z)", re.S)
SPEED_PROMPT_TOKENS = 8000


class ServerError(Exception):
    """The server answered with an error, or broke off its answer."""


class TimeLimit(Exception):
    """The answer took longer than allowed. `reply` holds what had arrived."""

    def __init__(self, reply):
        super().__init__("time limit reached")
        self.reply = reply


class Unreachable(Exception):
    """Nothing answers at this address, or it refuses us."""


@dataclass
class Reply:
    raw_text: str = ""
    reasoning: str = ""
    tool_calls: list = field(default_factory=list)  # {"id", "name", "arguments" as text}
    finish: str | None = None
    first_token_s: float | None = None  # anything at all, also hidden reasoning
    first_word_s: float | None = None  # the first text a user would see
    last_token_s: float | None = None
    prompt_tokens: int | None = None
    output_tokens: int | None = None

    @property
    def text(self):
        return THINKING.sub("", self.raw_text).strip()

    def as_message(self):
        message = {"role": "assistant", "content": self.raw_text}
        if self.reasoning:
            message["reasoning_content"] = self.reasoning
        if self.tool_calls:
            message["tool_calls"] = [{"id": call["id"], "type": "function", "function": {
                "name": call["name"], "arguments": call["arguments"]}} for call in self.tool_calls]
        return message


class Server:
    def __init__(self, url, model, key=None, extra=None):
        base = url.rstrip("/").removesuffix("/v1") + "/v1"
        self.model, self.extra = model, extra or {}
        # Ignore proxy settings: the server is on this computer or addressed directly.
        self.http = httpx.Client(base_url=base, trust_env=False, timeout=10,
                                 headers={"Authorization": f"Bearer {key}"} if key else {})

    def answers(self):
        try:
            self.http.get("/models")
            return True
        except httpx.TransportError:
            return False

    def wait_until_ready(self, seconds, still_alive=lambda: True, connect_seconds=10):
        """Wait for a server that is still loading. Return the model ids it reports."""
        start = time.monotonic()
        while still_alive():
            waited = time.monotonic() - start
            try:
                answer = self.http.get("/models")
                if answer.status_code == 200:
                    return [str(model.get("id")) for model in answer.json().get("data") or []]
                if answer.status_code in (401, 403):
                    raise Unreachable("The server refuses the key. Set EVAL_API_KEY.")
                if answer.status_code != 503 or waited > seconds:
                    raise Unreachable(f"The server answers /v1/models with status {answer.status_code}.")
            except (httpx.TransportError, ValueError):
                if waited > min(seconds, connect_seconds):
                    raise Unreachable("No OpenAI-compatible server answers at this address.") from None
            time.sleep(0.2)
        raise Unreachable("The server stopped while it was starting.")

    def chat(self, messages, seconds, **options):
        """One streamed answer.

        The limit is checked at each piece that arrives. A server that goes silent is given up
        after the same time again at most.
        """
        body = {"model": self.model, "messages": messages, "stream": True,
                "stream_options": {"include_usage": True}, **options, **self.extra}
        reply, start = Reply(), time.monotonic()
        try:
            with self.http.stream("POST", "/chat/completions", json=body, timeout=seconds) as answer:
                if answer.status_code != 200:
                    answer.read()
                    raise ServerError(f"status {answer.status_code}: {answer.text[:200]}")
                for line in answer.iter_lines():
                    now = time.monotonic() - start
                    if line.startswith("data:"):
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        self._add(reply, data, now)
                    if now > seconds:
                        raise TimeLimit(reply)
        except httpx.TimeoutException:
            raise TimeLimit(reply) from None
        except httpx.TransportError as error:
            raise ServerError(f"connection lost: {type(error).__name__}") from None
        for number, call in enumerate(reply.tool_calls):
            call["id"] = call["id"] or f"call_{number}"
        return reply

    @staticmethod
    def _add(reply, data, now):
        try:
            event = json.loads(data)
            if event.get("error"):
                raise ServerError(f"error in the stream: {str(event['error'])[:200]}")
            usage = event.get("usage") or {}
            reply.prompt_tokens = usage.get("prompt_tokens", reply.prompt_tokens)
            reply.output_tokens = usage.get("completion_tokens", reply.output_tokens)
            for choice in event.get("choices") or []:
                reply.finish = choice.get("finish_reason") or reply.finish
                delta = choice.get("delta") or {}
                thought = delta.get("reasoning_content") or delta.get("reasoning") or ""
                text, calls = delta.get("content") or "", delta.get("tool_calls") or []
                if thought or text or calls:
                    reply.last_token_s = now
                    if reply.first_token_s is None:
                        reply.first_token_s = now
                reply.reasoning += thought
                reply.raw_text += text
                if text and reply.first_word_s is None and reply.text:
                    reply.first_word_s = now
                for part in calls:
                    Server._add_call(reply.tool_calls, part)
        except (ValueError, TypeError, AttributeError) as error:
            raise ServerError(f"unreadable stream: {type(error).__name__}") from None

    @staticmethod
    def _add_call(calls, part):
        function = part.get("function") or {}
        index = part.get("index")
        if index is None:
            index = len(calls) if function.get("name") else len(calls) - 1
        while len(calls) <= index:
            calls.append({"id": "", "name": "", "arguments": ""})
        call = calls[index]
        call["id"] = call["id"] or part.get("id") or ""
        call["name"] += function.get("name") or ""
        arguments = function.get("arguments") or ""
        call["arguments"] += arguments if isinstance(arguments, str) else json.dumps(arguments)


def harbour_text(sentences, seed):
    """Invented prose. The seed comes first, so no server can reuse an earlier prompt from its cache."""
    ships, goods = ("Heron", "Marlin", "Osprey", "Petrel", "Tern"), ("apples", "grain", "paper", "steel", "timber")
    lines = [f"Record {seed} of the harbour office."]
    for i in range(sentences):
        lines.append(f"On day {i + 1} the ship {ships[(i * 3 + i // 7) % 5]} came to berth {i * 5 % 9 + 1} and "
                     f"unloaded {i * 37 % 400 + 20} crates of {goods[(i * 2 + i // 5) % 5]} before the evening tide.")
    return " ".join(lines) + "\n\nWrite a story of about 150 words about this harbour."


def measure_speed(server, repeats, seconds, max_tokens, before_each=lambda: None):
    """Median of some answers to a new prompt of about 8,000 tokens, as in the advisor spec."""
    before_each()
    seed = time.time_ns()
    small = 50
    probe = server.chat([{"role": "user", "content": harbour_text(small, seed)}], seconds, max_tokens=1)
    per_sentence = (probe.prompt_tokens or small * 24) / small
    rows, problems = [], []
    for repeat in range(1, repeats + 1):
        before_each()
        text = harbour_text(round(SPEED_PROMPT_TOKENS / per_sentence), seed + repeat)
        try:
            reply = server.chat([{"role": "user", "content": text}], seconds, max_tokens=max_tokens, temperature=0)
        except TimeLimit as limit:
            problems.append("time limit")
            reply = limit.reply
        except ServerError as error:
            problems.append(str(error))
            continue
        writing = (reply.last_token_s or 0) - (reply.first_token_s or 0)
        rate = (reply.output_tokens - 1) / writing if (reply.output_tokens or 0) > 1 and writing > 0 else None
        rows.append((reply.prompt_tokens, reply.first_token_s, reply.first_word_s, rate))

    def middle(column, digits):
        known = [row[column] for row in rows if row[column] is not None]
        return round(statistics.median(known), digits) if known else None

    return {"prompt_tokens": middle(0, 0), "first_token_s": middle(1, 2), "first_word_s": middle(2, 2),
            "write_tokens_per_s": middle(3, 1), "answers": len(rows), "problems": problems}
