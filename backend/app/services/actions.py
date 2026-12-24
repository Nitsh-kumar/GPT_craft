"""Carry out an approved action and keep what became of it.

The action runs in a task of its own, because the reply that asked for it may be
stopped, lose its connection or reach its time limit at any moment. Its outcome is
saved when it is known, whether or not anybody is still listening.
"""
import asyncio
import logging
from typing import Awaitable, Callable, Optional

from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp
from starlette.concurrency import run_in_threadpool

from app.ai.tools import truncate_tool_output
from app.ai.tools.outcomes import NOT_STARTED, UNKNOWN, action_outcome
from app.db.crud_chat import ChatCRUD
from app.db.models import AgentApproval
from app.db.session import SessionLocal

logger = logging.getLogger(__name__)

# How long a stopped reply waits for its action. Commands end well within this time.
STOP_WAIT_SECONDS = 5
_live: set[str] = set()  # Actions that this process is carrying out or about to.
_tasks: set[asyncio.Task] = set()  # Keeps running tasks from being garbage collected.


class ApprovedAction:
    """One approved action, from the accepted decision to its saved outcome."""

    def __init__(self, action_id: str, cancel: asyncio.Event):
        self.action_id = action_id
        self.outcome: Optional[str] = None
        self.message: Optional[ToolMessage] = None
        self.taken = False
        self._cancel = cancel
        self._known = asyncio.Event()
        _live.add(action_id)

    async def run(self, work: Callable[[], Awaitable[dict]]) -> dict:
        """Run the graph's tool step. If the caller is cancelled, the action is told to stop."""
        self.taken = True
        task = asyncio.create_task(self._carry_out(work))
        _tasks.add(task)
        task.add_done_callback(_forget)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            self._cancel.set()
            raise

    async def _carry_out(self, work) -> dict:
        try:
            if self._cancel.is_set():
                await self._save("not_run", NOT_STARTED)
                raise asyncio.CancelledError
            # Saved first: if this process dies, the action must not look as if it never began.
            await run_in_threadpool(_write, self.action_id, "running", None)
            step = asyncio.create_task(work())
            stop = asyncio.create_task(self._cancel.wait())
            try:
                await asyncio.wait({step, stop}, return_when=asyncio.FIRST_COMPLETED)
                if not step.done():
                    await asyncio.wait({step}, timeout=STOP_WAIT_SECONDS)
                if not step.done():
                    await self._save("unknown", UNKNOWN)
                # A thread cannot be ended from outside, so its result may still arrive.
                result = await step
            finally:
                stop.cancel()
            self.message = result["messages"][-1]
            await self._save(action_outcome(self.message), truncate_tool_output(str(self.message.content)))
            return result
        except GraphBubbleUp:
            await self._save("not_run", "Not run: the chat was no longer waiting for this action.")
            raise
        except Exception:
            await self._save("unknown", UNKNOWN)
            raise
        finally:
            _live.discard(self.action_id)
            self._known.set()

    async def _save(self, outcome: str, result: str) -> None:
        try:
            await run_in_threadpool(_write, self.action_id, outcome, result)
        except Exception as exc:  # The row still says "running", which reads as unknown later.
            logger.error("Outcome of an action could not be saved (%s)", type(exc).__name__)
        self.outcome, self.result = outcome, result
        self._known.set()

    async def wait(self) -> None:
        """Wait until the outcome is saved. An action that was never started is closed as not run."""
        if self.taken:
            await self._known.wait()
        elif self.outcome is None:
            self.taken = True
            await self._save("not_run", NOT_STARTED)
            _live.discard(self.action_id)


def _forget(task: asyncio.Task) -> None:
    _tasks.discard(task)
    if not task.cancelled():
        task.exception()  # Already saved; the caller may be gone, so mark it as seen.


def _write(action_id: str, outcome: str, result: Optional[str]) -> None:
    with SessionLocal() as db:
        ChatCRUD.save_outcome(db, action_id, outcome, result)


def action_status(approval: AgentApproval) -> str:
    """What is known now about a decided action. Never claims more than was recorded."""
    if approval.status == "reject":
        return "rejected"
    if approval.outcome not in (None, "running"):
        return approval.outcome
    return "running" if approval.id in _live else "unknown"


_DECIDED = {
    "rejected": "You already rejected this action. It was not run.",
    "running": "This action was already approved and is still running.",
    "completed": "This action was already approved and has finished.",
    "failed": "This action was already approved. It ran and reported a problem.",
    "stopped": "This action was already approved and was stopped before it finished. Anything it had already done remains.",
    "not_run": "This action was already approved, but the reply ended before it started. It was not run.",
    "unknown": "This action was already approved, but its result is not known. Check what it did before you try it again.",
}


def explain_decided(approval: AgentApproval) -> str:
    """Why another decision about this action is refused, in words for the user."""
    if approval.status == "superseded":
        return "This approval request is no longer current. The action was not run."
    return _DECIDED[action_status(approval)]
