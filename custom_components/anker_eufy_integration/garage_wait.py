"""A garage door's open or close waits until the camera takes the command.

Upstream's cover starts the command in the background and returns at once, so a state
read that fails before the command (nothing sent) shows only a log line. Here the
service call waits until the camera takes the command (the library's COMMAND change,
the door showing opening or closing) or the command ends, so that failure reaches the
caller as an error. The door's report after the move is still not waited for.
"""

from __future__ import annotations

import asyncio


async def async_wait_taken(task: asyncio.Task[None], taken: asyncio.Event) -> None:
    """Return once ``taken`` is set or ``task`` ends; raise the error ``task`` ended with."""
    waiter = asyncio.create_task(taken.wait())
    try:
        await asyncio.wait((task, waiter), return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiter.cancel()
    if task.done() and not task.cancelled() and (err := task.exception()) is not None:
        raise err
