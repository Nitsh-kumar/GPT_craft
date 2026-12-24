"""Notice a reply that the provider ended without saying that it was complete."""
import re

import httpx

# Providers mark the end with a finish reason, with [DONE], or with both.
_DONE = re.compile(rb"(?:^|[\r\n])data: ?\[DONE\]")


class ReplyBrokeOff(Exception):
    """The connection closed without an error, but also without either end mark."""


class _WatchedBody(httpx.AsyncByteStream):
    def __init__(self, body, watch):
        self._body, self._watch = body, watch

    async def __aiter__(self):
        tail = b"\n"
        async for data in self._body:
            tail += data
            self._watch.saw_done = self._watch.saw_done or bool(_DONE.search(tail))
            tail = tail[-32:]
            yield data

    async def aclose(self):
        await self._body.aclose()


class ReplyWatch:
    """Watches the replies of one HTTP client. Use `hooks` as its event hooks."""

    def __init__(self):
        self.streamed = False
        self.saw_done = False
        self.hooks = {"response": [self._watch]}

    async def _watch(self, response: httpx.Response) -> None:
        if "text/event-stream" not in response.headers.get("content-type", ""):
            return
        if response.headers.get("content-encoding", "identity") != "identity":
            return  # The end mark cannot be read here, so nothing is claimed about it.
        self.streamed = True
        response.stream = _WatchedBody(response.stream, self)

    def check(self, message) -> None:
        if self.streamed and not self.saw_done and not message.response_metadata.get("finish_reason"):
            raise ReplyBrokeOff
