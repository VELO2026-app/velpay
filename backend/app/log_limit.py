"""The log does not grow by a line of each request (DM-421).

A flood of requests must not push out of the log what is looked for in it, so
no line is written for each of them:

* the access log of uvicorn is off (``logging.json``, ``uvicorn.access`` with
  no handler: uvicorn does not even make its line). What velpay says of a
  request is a line of its own, with the id of the request; a request answered
  well has none (the owner, 2026-12-26);
* a line of one kind is written at once and then at most once in ``REPEAT_S``,
  with the number of its kind since the last one (``Repeats``): the lines of
  the feed (``app.feed``), and the two of ``MALFORMED``;
* the failure of a request (``request.failed`` of ``primer_report``, its
  traceback some 10 KB) and a refusal (``request.refused``,
  ``app.refusal_log``) are written each time while ``FAILURES`` and
  ``REFUSALS`` hold (``Bounded``): one alone keeps its line with its id, a
  flood of them does not.

``LogLimit`` is the filter that holds the lines velpay does not write itself.
``logging.json`` sets it on the two loggers that do; ``primer_report`` is a
copy and is not changed (par0 12).

Lines still written each time: a callback the agent signed, a call of the agent
to create a payment (its connection bounds them), an attempt or a callback the
database did not keep -- money --, and those with a bound of their own.
"""

import logging
import time
from collections.abc import Hashable
from typing import Final

from app.page_limit import Bucket, Buckets
from primer_report import FAILED_EVENT

REPEAT_S: Final = 60.0
"""The lines of one kind: at most one in this long."""

FAILURES: Final = Bucket(size=30, per_s=1 / 60)
"""The lines ``request.failed`` of one class of error: 30 at once, then one a
minute. Two people who fail in one minute are both found by their ids."""

REFUSALS: Final = Bucket(size=30, per_s=1 / 60)
"""The lines ``request.refused`` of one kind, as of the failures (DM-424)."""

MALFORMED: Final = frozenset(
    {"Invalid HTTP request received.", "Unsupported upgrade request."}
)
"""What uvicorn says of a request that is not one of HTTP: a byte no path has, a
method nobody named. The machine's nginx lets it through, and uvicorn answers
it before the app and its bounds (``app.page_limit``): no id, any rate."""


class Repeats:
    """The lines of each kind: the first at once, then one at most once in
    ``REPEAT_S``, with their number since the last one, itself counted. The
    kinds are velpay's own, never a word of a request: a memory of each would
    be the sender's to fill. The memory of the process: a log, not a rule."""

    def __init__(self) -> None:
        self._last: dict[Hashable, tuple[float, int]] = {}

    def due(self, kind: Hashable) -> int | None:
        """The number for the line now; ``None`` -- no line, only counted."""
        now = time.monotonic()
        last = self._last.get(kind)
        if last is not None and now - last[0] < REPEAT_S:
            self._last[kind] = (last[0], last[1] + 1)
            return None
        self._last[kind] = (now, 0)
        return 1 if last is None else last[1] + 1


class Bounded:
    """The lines of each kind while its ``bucket`` holds. The kinds are
    velpay's own, as those of ``Repeats``. The memory of the process."""

    def __init__(self, bucket: Bucket) -> None:
        self._buckets = Buckets(bucket)
        self._skipped: dict[Hashable, int] = {}

    def take(self, kind: Hashable) -> int | None:
        """How many of ``kind`` had no line since the last one, for the line
        now; ``None`` -- no line, only counted."""
        if self._buckets.take(repr(kind)):
            self._skipped[kind] = self._skipped.get(kind, 0) + 1
            return None
        return self._skipped.pop(kind, 0)


class LogLimit(logging.Filter):
    """The filter of ``logging.json`` (the module's docstring); any other line
    of its loggers passes as it is."""

    def __init__(self) -> None:
        super().__init__()
        self._repeats = Repeats()
        self._failures = Bounded(FAILURES)

    def filter(self, record: logging.LogRecord) -> bool:
        if record.msg in MALFORMED:
            count = self._repeats.due(record.msg)
            if count is not None:
                record.ctx = {"requests": count}
            return count is not None
        if record.__dict__.get("event") == FAILED_EVENT:
            return self._failure(record)
        return True

    def _failure(self, record: logging.LogRecord) -> bool:
        error = record.exc_info[0] if record.exc_info else None
        skipped = self._failures.take("" if error is None else error.__name__)
        if skipped:
            record.ctx = {"skipped": skipped}
        return skipped is not None
