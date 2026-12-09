"""Waiting for an event with a limit (DM-277): not a module of HTTP.

The feed's long poll waits for a fact (``app.feed``); the publisher of the
profile waits between its tries (``app.profile``). Both wait the same way,
from here.
"""

import asyncio


async def woken_within(event: asyncio.Event, seconds: float) -> bool:
    """Whether ``event`` is set within ``seconds``: waiting out the time is
    an answer, not an error."""
    waiter = asyncio.ensure_future(event.wait())
    done, _ = await asyncio.wait({waiter}, timeout=seconds)
    if not done:
        waiter.cancel()
    return bool(done)
