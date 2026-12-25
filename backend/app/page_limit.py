"""How often the page may be asked from outside (DM-419).

The machine's proxy bounds no rate, and the paths of the page need no key: the
bound is velpay's own, and there is no second one on the way. It holds only a
request that came through the proxy, by its ``X-Real-IP`` -- the client's
address, whatever the client sent itself in that header wiped by nginx; a
request without it is from inside the server and is not counted.

Two bounds, each a bucket that fills by itself (``Bucket``), in the memory of
the process:

* by address (``PageLimit``, a middleware before the body is read): every path
  but those of ``PATHS`` with ``None``. The callback of an agent is one: a
  refusal there is a payment lost (owner, 2026-12-25). ``GET /`` opens a new
  window and is refused first, while ``OPEN_RESERVE`` is left: a window opened
  already loads its files and pays to the end;
* by invoice (``PageLimits.invoice``): the three ``POST`` of the page together,
  counted after the signature -- so nobody spends the count of an invoice whose
  token he does not hold -- and before any connection to the database.

Over a bound: ``429`` with ``Retry-After`` in whole seconds and ``{"code":
"too_many_requests"}`` -- as the ``too_large`` of a ``413``, no code of the
contract: the page reads any status but 200 and 422 as a failure. A document
(``GET /``, the one of an embedded form) has no script of the page to say so,
so its refusal is a document of its own (``app.page_view.read_refused``).

Seen as ``page.throttled`` in the log and, past ``PANEL_REFUSED`` in a minute,
as a line of the Panel (``app.admin_warnings``): numbers alone, no address.

KNOWN CEILING -- a flood from many addresses, and a count that is forgotten.
1. Mechanics: each address, and each network ``/56`` of IPv6, has a bucket of
   its own, so a flood from thousands of them passes. Over ``KEYS_MOST`` keys
   the one not seen the longest is forgotten and begins full; a start of the
   process forgets all, and the two containers of an update count apart -- the
   bound is twice as wide while both are there.
2. Status: acknowledged by design (owner, 2026-12-25).
3. Task: none -- nothing inside one process tells such a flood from a crowd.
4. Trigger: ``page.throttled`` with ``keys`` in the hundreds, or a page that
   is slow with no such line.
5. Agreed fix: none agreed yet -- the trigger brings it to the owner.
6. Rejected: counters in the database -- each request, a refused one too,
   would be a write to what the bound protects; one bound of the whole process
   -- one address would close the page to everybody.
"""

import ipaddress
import logging
import math
import time
from collections import OrderedDict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Final, Literal

from fastapi.responses import JSONResponse, Response
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

REAL_IP: Final = b"x-real-ip"


@dataclass(frozen=True)
class Bucket:
    """``size`` requests at once, and ``per_s`` more every second."""

    size: float
    per_s: float


ADDRESS: Final = Bucket(size=2400, per_s=40)
"""Many people are behind one address: an operator of phones, an office. The
measure: 100 of them pay within one minute -- an assumption, nobody counted
them --, each a whole payment, 16 requests (8 to open the window, 8 to choose
and to load the agent's form), and one reload, 8 more. 40 a second is about 1%
of what the process serves without the database and 5% of what it serves with
it (measured, the gate of DM-419)."""
INVOICE: Final = Bucket(size=30, per_s=0.5)
"""A payment is three ``POST``: the invoice, the attempt, the form. 30 is ten
payments through in a row, or three ways to pay with their reloads."""
OPEN_RESERVE: Final = 240
"""What ``GET /`` leaves in the bucket of an address: a tenth, the rest of the
requests of 30 windows opened already."""
KEYS_MOST: Final = 10_000
"""The keys of each bound kept at once, about 2.5 MB. A bucket is full again
after a minute, so forgetting a key older than that changes nothing."""

ROOT: Final = "/"
EMBEDDED: Final = "/v1/page/embedded/"

PATHS: Final[Mapping[str, int | None]] = {
    ROOT: OPEN_RESERVE,
    "/v1/callback/*": None,
}
"""What a request leaves in the bucket of its address, by path, ``*`` --
everything below; ``None`` -- not bounded by address. A path of no row is
bounded to the last request: a new one is by itself."""

THROTTLED_LOG_S: Final = 60.0
"""The lines of the refusals: at most one in this long."""
PANEL_REFUSED: Final = 100
"""More refusals than this within ``THROTTLED_LOG_S`` are a line of the Panel:
no one person makes so many by hand."""
PANEL_S: Final = 3600.0
"""How long the Panel says so after the last such minute."""

By = Literal["address", "invoice"]


def reserve_of(path: str) -> int | None:
    """The row of ``PATHS`` of ``path``."""
    for row, left in PATHS.items():
        if path == row or (row.endswith("*") and path.startswith(row[:-1])):
            return left
    return 0


def real_ip(headers: Iterable[tuple[bytes, bytes]]) -> str | None:
    """The client's address as the machine's proxy gives it, ``None`` for a
    request from inside."""
    for name, value in headers:
        if name == REAL_IP:
            return value.decode("latin-1")
    return None


def address_key(address: str) -> str:
    """Whose bucket: an IPv4 address, whole -- also one written within IPv6;
    of IPv6 the network ``/56``: a subscriber is given one, with 256 networks
    ``/64`` in it, each of which would be a full bucket of the same person. A
    value of no address is one key for all of them."""
    try:
        found = ipaddress.ip_address(address)
    except ValueError:
        return "none"
    if isinstance(found, ipaddress.IPv6Address):
        if found.ipv4_mapped is None:
            return f"{int(found) >> 72:x}/56"
        found = found.ipv4_mapped
    return str(found)


class Buckets:
    """A ``Bucket`` for each key, at most ``KEYS_MOST`` of them."""

    def __init__(self, bucket: Bucket) -> None:
        self._bucket = bucket
        self._left: OrderedDict[str, tuple[float, float]] = OrderedDict()
        """What was left and when, the key not seen the longest first."""

    def __len__(self) -> int:
        return len(self._left)

    def take(self, key: str, reserve: int = 0) -> int:
        """One request of ``key``: 0, or, with ``reserve`` left or nothing at
        all, in how many whole seconds there is one more for it."""
        now, size = time.monotonic(), self._bucket.size
        left, at = self._left.pop(key, (size, now))
        left = min(size, left + (now - at) * self._bucket.per_s)
        need = max(reserve, 1)
        taken = left >= need
        self._left[key] = (left - 1 if taken else left, now)
        if len(self._left) > KEYS_MOST:
            self._left.popitem(last=False)
        return 0 if taken else math.ceil((need - left) / self._bucket.per_s)


class Throttled:
    """The refusals: a line at most once in ``THROTTLED_LOG_S``, the first at
    once, with their number by each bound and the number of keys since the last
    line; and whether the Panel hears of them (``over``)."""

    def __init__(self) -> None:
        self._logged: float | None = None
        self._count: dict[By, int] = {"address": 0, "invoice": 0}
        self._keys: set[tuple[By, str]] = set()
        self._latest: deque[float] = deque(maxlen=PANEL_REFUSED + 1)
        self._over: float | None = None

    def add(self, by: By, key: str) -> None:
        now = time.monotonic()
        self._latest.append(now)
        many = len(self._latest) > PANEL_REFUSED
        if many and now - self._latest[0] < THROTTLED_LOG_S:
            self._over = now
        self._count[by] += 1
        if len(self._keys) < KEYS_MOST:
            self._keys.add((by, key))
        if self._logged is not None and now - self._logged < THROTTLED_LOG_S:
            return
        ctx = {
            "address": self._count["address"],
            "invoice": self._count["invoice"],
            "keys": len(self._keys),
        }
        logger.warning(
            "requests to the page refused: %(address)d by address,"
            " %(invoice)d by invoice, of %(keys)d keys",
            ctx,
            extra={"event": "page.throttled", "ctx": ctx},
        )
        self._logged = now
        self._count = {"address": 0, "invoice": 0}
        self._keys.clear()

    def over(self) -> bool:
        """Whether more than ``PANEL_REFUSED`` were refused within a minute in
        the last ``PANEL_S``."""
        return self._over is not None and time.monotonic() - self._over < PANEL_S


def too_many(after: int) -> JSONResponse:
    """The refusal: the page shows its failure, and asks again by nobody but
    the person (DM-284)."""
    return JSONResponse(
        {"code": "too_many_requests"},
        status_code=429,
        headers={"Retry-After": str(after)},
    )


@dataclass(frozen=True)
class PageLimits:
    """The two bounds and their refusals, one for the whole app."""

    addresses: Buckets = field(default_factory=lambda: Buckets(ADDRESS))
    invoices: Buckets = field(default_factory=lambda: Buckets(INVOICE))
    throttled: Throttled = field(default_factory=Throttled)

    def address(self, address: str, reserve: int) -> int:
        key = address_key(address)
        after = self.addresses.take(key, reserve)
        if after:
            self.throttled.add("address", key)
        return after

    def invoice(self, request: Request, key: str) -> JSONResponse | None:
        """The refusal of a ``POST`` of the page over the bound of the invoice
        ``key``, whose signature was checked; ``None`` -- go on."""
        if real_ip(request.scope["headers"]) is None:
            return None
        after = self.invoices.take(key)
        if not after:
            return None
        self.throttled.add("invoice", key)
        return too_many(after)


@dataclass(frozen=True)
class Refused:
    """The refusal of a document: its body and its headers by path -- ``/``
    or one of an embedded form."""

    body: bytes
    root: dict[str, str]
    embedded: dict[str, str]

    def answer(self, path: str, after: int) -> Response:
        return Response(
            self.body,
            status_code=429,
            media_type="text/html; charset=utf-8",
            headers={
                **(self.root if path == ROOT else self.embedded),
                "Retry-After": str(after),
            },
        )


class PageLimit:
    """The bound by address, before the body is read (the module's
    docstring)."""

    def __init__(self, app: ASGIApp, limits: PageLimits, refused: Refused) -> None:
        self.app = app
        self.limits = limits
        self.refused = refused

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        after, path = 0, scope.get("path", "")
        if scope["type"] == "http":
            address, left = real_ip(scope["headers"]), reserve_of(path)
            if address is not None and left is not None:
                after = self.limits.address(address, left)
        if not after:
            await self.app(scope, receive, send)
            return
        document = path == ROOT or path.startswith(EMBEDDED)
        answer = self.refused.answer(path, after) if document else too_many(after)
        await answer(scope, receive, send)
