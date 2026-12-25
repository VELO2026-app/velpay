"""The extra origins the payment page may be framed in, read once at the start
(DM-404; contract for products 1.4, 3.4).

The page is framed by the product's frontend (``VELPAY_PRODUCT_ORIGIN``). A
browser checks ``frame-ancestors`` against every frame above the page, not the
nearest alone: where the frontend is itself open in a frame of a platform,
the platform's origin has to be allowed too, or the page does not open. Which
platforms -- the instance's data, never the code's: one parameter of the
passport, ``VELPAY_FRAME_ANCESTORS``, a JSON list of strings on one line. The
machine takes no parameter absent or empty, so "none" is written ``[]``.

Each entry is exactly ``https://`` and a DNS name in lower case of two labels
or more: no port, no IP address, no ``/`` at the end, no path, no ``*``; at
most ``MOST`` entries; one written twice is one. Anything else in the list, or
a text that is no list, and nothing of it is taken: the page is framed as with
``[]``, by the frontend alone, and it is said loudly -- a line ``error``
(``ancestors.malformed``: the number of the entry and what is wrong, never the
value), ``details.ancestors`` and a line of ``warnings`` in ``/health``
(``app.admin_warnings``). It never stops the start: elsewhere the page opens as
before. No text at all -- a direct run without the variable, ``app.config`` --
is ``[]``.

The signals of the window go to the frontend alone whatever is here (contract
3.5): this list is in the policies of the documents and nowhere else.

A price: ``frame-ancestors`` names origins, not their order, so an origin
allowed may also frame the page with no frontend between. It gets no signal,
and without the token of an invoice such a page starts no payment.
"""

import json
import logging
import re
from dataclasses import dataclass
from typing import Final

from pydantic import JsonValue

logger = logging.getLogger(__name__)

MOST: Final = 10
"""The entries of the list at most: the header is on every load of the page."""

ORIGIN: Final = re.compile(
    r"https://(?=.{1,253}\Z)"
    r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z]([a-z0-9-]{0,61}[a-z0-9])?"
)
"""An origin of the list. The last label starts with a letter: an address of
IPv4 is no name."""


@dataclass(frozen=True)
class FrameAncestors:
    """The parameter as read: the origins taken, in their order, and what was
    wrong -- with anything wrong, no origin."""

    origins: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()

    @property
    def malformed(self) -> bool:
        return bool(self.problems)

    def details(self) -> dict[str, JsonValue]:
        """``details.ancestors`` of ``/health``: no secret in an origin."""
        return {"malformed": self.malformed, "origins": [*self.origins]}

    def log(self) -> None:
        """The line of the start, an ``error``."""
        if self.malformed:
            logger.error(
                "the extra origins the page may be framed in are not of the form",
                extra={
                    "event": "ancestors.malformed",
                    "ctx": {"problems": [*self.problems]},
                },
            )


def read(text: str) -> FrameAncestors:
    """The origins of ``text``, all or none; an empty text has none."""
    if text == "":
        return FrameAncestors()
    try:
        found: object = json.loads(text)
    except (ValueError, RecursionError):  # not JSON, or nested too deep
        return FrameAncestors(problems=("(the list): not JSON",))
    if not isinstance(found, list):
        return FrameAncestors(problems=("(the list): not a list",))
    if len(found) > MOST:
        return FrameAncestors(problems=(f"(the list): more than {MOST} entries",))
    origins: dict[str, None] = {}
    problems: list[str] = []
    for number, entry in enumerate(found, start=1):
        if not isinstance(entry, str):
            problems.append(f"{number}: not a string")
        elif ORIGIN.fullmatch(entry) is None:
            problems.append(f"{number}: not https:// and a host name alone")
        else:
            origins[entry] = None
    if problems:
        return FrameAncestors(problems=tuple(problems))
    return FrameAncestors(origins=tuple(origins))
