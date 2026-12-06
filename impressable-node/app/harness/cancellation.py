"""Tell a cancelled sub-call apart from a cancelled task.

``asyncio.CancelledError`` is a BaseException, so it passes every ``except Exception`` on its
way up. That is right when the task itself was cancelled (shutdown, a parent being torn down)
and wrong when a call the task awaited was cancelled under it: a client dropping a model call,
a cancel scope closing in a library. On 2026-10-11 one such Gemini judge call ended the GPU
worker process. The rule here: a CancelledError seen while the current task has no pending
cancellation request is that call's own failure and becomes ``CallCancelled``, an ordinary
exception the usual fallbacks handle; a real cancellation of the task propagates untouched.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import TypeVar

T = TypeVar("T")


class CallCancelled(RuntimeError):
    """A call was cancelled while the task awaiting it was not: an ordinary call failure."""


def task_is_being_cancelled() -> bool:
    """True when the current task has a cancellation request pending (``cancel()`` was called
    on it and not undone). Outside a task, False. On a Python without ``Task.cancelling()``
    (before 3.11) every cancellation counts as real, which is the old behaviour."""
    task = asyncio.current_task()
    if task is None:
        return False
    cancelling = getattr(task, "cancelling", None)
    return True if cancelling is None else cancelling() > 0


def as_call_failure(exc: BaseException, what: str = "call") -> Exception:
    """The exception a handler should go on with: ``exc`` itself for an ordinary exception, a
    ``CallCancelled`` for a stray cancellation. A cancellation of the current task itself, and
    any other BaseException, is re-raised here, so a handler can be written as
    ``except (Exception, asyncio.CancelledError) as caught: exc = as_call_failure(caught)``."""
    if isinstance(exc, asyncio.CancelledError):
        if task_is_being_cancelled():
            raise exc
        failure = CallCancelled(f"{what} cancelled by its client, not by this task")
        failure.__cause__ = exc
        return failure
    if isinstance(exc, Exception):
        return exc
    raise exc


async def fail_on_stray_cancellation(awaitable: Awaitable[T], what: str = "call") -> T:
    """Await ``awaitable``; a cancellation that is not this task's own surfaces as ``CallCancelled``."""
    try:
        return await awaitable
    except asyncio.CancelledError as exc:
        raise as_call_failure(exc, what) from exc
