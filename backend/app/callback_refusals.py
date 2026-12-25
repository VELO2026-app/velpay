"""How often the log says that a callback was refused (DM-419).

The path of the callback is not bounded by address: a refusal there is a
payment lost (owner, 2026-12-25). So anybody may send what nothing confirms
without a pause, and a line for each -- there are two and three of them --
pushes everything else out of the log. The answer stays as it was; the lines
are written once in ``REFUSAL_LOG_S``.
"""

from collections.abc import Collection
from typing import Final, Literal

REFUSAL_LOG_S: Final = 60.0
"""The lines of one kind of refusal of one connection: at most one in this
long, for each of the lines a callback has."""

Refusal = Literal["unknown_connection", "unconfirmed", "not_ours"]
"""Why velpay does nothing by a callback: no adapter of the connection its
address names; no signature that holds; confirmed, of no payment of velpay. A
callback confirmed that is not of the agent's form is none of them: only who
holds the key makes it, and each is worth its line."""


class Refusals:
    """The count of the refusals of callbacks by line, connection and kind: the
    first at once, then one line at most once in ``REFUSAL_LOG_S``, with the
    number since the last one, itself counted. The connections velpay does not
    know are one: their names are whatever anybody writes in the address. The
    memory of the process: a log, not a rule."""

    def __init__(self, known: Collection[str]) -> None:
        self._known = frozenset(known)
        self._last: dict[tuple[str, str | None, Refusal], tuple[float, int]] = {}

    def due(self, line: str, ident: str, kind: Refusal, at: float) -> int | None:
        """The number for the line now; ``None`` -- no line, only counted."""
        key = (line, ident if ident in self._known else None, kind)
        last = self._last.get(key)
        if last is not None and at - last[0] < REFUSAL_LOG_S:
            self._last[key] = (last[0], last[1] + 1)
            return None
        self._last[key] = (at, 0)
        return 1 if last is None else last[1] + 1
