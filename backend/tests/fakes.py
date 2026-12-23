"""A type of agent for the tests only, and packages of configuration.

The core's paths that go through an adapter's declaration -- a connection's
params, a channel's method, the words of an agent, the secrets each adapter
gets -- are tested with ``AGENTS``, not with the build's adapters (DM-262 brought
the first; its own tests are under tests/agents/),
given to the loader and to ``create_app`` in place of the registry. It lives
here, never in ``app/`` nor in the runtime image (DM-255, the answer to the
gate, 10). Its adapter is a strict fake driven by a ``Script`` per connection
(DM-258): its timeouts are lowered to 0.3 s, as an agent's type may.

Changed by DM-347: a test whose fake does work of its own inside a call --
a transaction in the database while the agent is asked -- takes
``PATIENT_AGENTS``: the same fake with the core's timeout for that call.
Under 0.3 s a loaded runner cancelled such work midway (``wait_for``), and
the test failed on its own fixture, not on velpay.

Changed by DM-369: ``status`` takes the agent's id of the order. A call with
none is expected as before, by the payment alone; one with an id is expected
as the pair ``(payment, id)`` -- so a plan by the payment alone fails on an
id nobody announced, and the other way round.

Changed by DM-370: ``REPEATING_AGENTS`` -- the same fake as an agent that
knows its orders by its own id alone and repeats a creation; its ``repeat``
goes to the script as any call, its input the whole request.
"""

import asyncio
import json
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from app.agents.boundary import TIMEOUTS
from app.agents.interface import (
    AgentType,
    Call,
    CallbackRefused,
    Connection,
    HttpClient,
    NotAsked,
    NotOurs,
    Ordered,
    OrderOdd,
    PageAction,
    PaymentRequest,
    RawReply,
    RawRequest,
    Unknown,
    Verified,
)
from app.agents.registry import Known
from app.iso4217 import minor_units

ANY = object()
"""An expectation that takes any input."""


@dataclass
class Expect:
    """One planned call of the strict fake and what it does."""

    call: str
    given: object = ANY
    returns: object = None
    raises: BaseException | None = None
    hangs: bool = False
    blocks_s: float = 0.0
    runs: Callable[[], Awaitable[None]] | None = None
    """Run while the call is in progress, before it answers -- what happens
    elsewhere while the agent is being called (DM-260)."""


@dataclass
class Script:
    """The strict fake of one connection's agent (par0 6.7): the calls it
    expects, in order. An unplanned call, or one with another input, is a
    violation; an expectation left at the end is one too. The fake keeps its
    violations itself: raised inside the boundary's trap, they would count as
    errors of the connection and the test would pass -- the fixture of the
    tests (conftest ``strict_agents``) fails on them in its teardown."""

    connection: str
    expected: deque[Expect] = field(default_factory=deque)
    violations: list[str] = field(default_factory=list)
    taken: list[tuple[str, object]] = field(default_factory=list)
    """Every planned call made, with its input, in order (DM-260)."""

    def expect(self, call: str, **how: object) -> "Script":
        self.expected.append(Expect(call, **how))  # type: ignore[arg-type]
        return self

    async def take(self, call: str, given: object) -> object:
        if not self.expected:
            self.violations.append(f"{self.connection}: unplanned {call}({given!r})")
            raise AssertionError(self.violations[-1])
        planned = self.expected.popleft()
        self.taken.append((call, given))
        if planned.call != call or (
            planned.given is not ANY and planned.given != given
        ):
            self.violations.append(
                f"{self.connection}: {call}({given!r}), planned"
                f" {planned.call}({planned.given!r})"
            )
            raise AssertionError(self.violations[-1])
        if planned.runs is not None:
            await planned.runs()
        if planned.blocks_s:
            # blocks the loop on purpose: the adapter the KNOWN CEILING names
            time.sleep(planned.blocks_s)  # noqa: ASYNC251
        if planned.hangs:
            await asyncio.sleep(3600)
        if planned.raises is not None:
            raise planned.raises
        return planned.returns

    def problems(self) -> list[str]:
        left = [f"{self.connection}: not called: {e.call}" for e in self.expected]
        return [*self.violations, *left]


SCRIPTS: dict[str, Script] = {}
"""The scripts of the connections a test made, by connection id."""


def script(connection: str) -> Script:
    """The script of ``connection``, made on first use."""
    return SCRIPTS.setdefault(connection, Script(connection))


class FakeAdapter:
    """The adapter of the fake agent: every call goes to its script."""

    def __init__(self, connection: Connection, client: HttpClient) -> None:
        self.connection = connection
        self.client = client
        self.script = script(connection.id)

    async def create_payment(self, request: PaymentRequest) -> PageAction:
        return await self.script.take("create_payment", request)  # type: ignore[return-value]

    async def parse_callback(
        self, request: RawRequest
    ) -> Verified | NotOurs | CallbackRefused:
        return await self.script.take("parse_callback", request)  # type: ignore[return-value]

    async def callback_reply(self, verdict: Verified | NotOurs) -> RawReply:
        return await self.script.take("callback_reply", verdict)  # type: ignore[return-value]

    async def status(
        self, payment_id: uuid.UUID, agent_order: str | None = None
    ) -> Verified | Unknown | OrderOdd | NotAsked:
        given = payment_id if agent_order is None else (payment_id, agent_order)
        return await self.script.take("status", given)  # type: ignore[return-value]

    async def probe(self) -> None:
        return await self.script.take("probe", None)  # type: ignore[return-value]

    async def repeat(self, request: PaymentRequest) -> Ordered | Unknown | OrderOdd:
        return await self.script.take("repeat", request)  # type: ignore[return-value]


class FakeParams(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    account: str


class FakeSecrets(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    key: str


FAKE = AgentType(
    name="fakeagent",
    params=FakeParams,
    secrets=FakeSecrets,
    methods=frozenset({"m-card", "m-qr"}),
    external_hosts=frozenset({"pay.fake-agent.example", "qr.fake-agent.example"}),
    factory=FakeAdapter,
    person_fields=frozenset({"person", "email", "phone", "card"}),
    dropped_fields=frozenset({"again_token"}),
    timeouts={
        "create_payment": 0.3,
        "status": 0.3,
        "probe": 0.3,
        "parse_callback": 0.3,
        "callback_reply": 0.3,
        "repeat": 0.3,
    },
)
AGENTS = {"fakeagent": Known(FAKE, frozenset({"fakeagent", "fakeword"}))}


def agents_with(
    timeouts: Mapping[Call, float], repeats: bool = False
) -> dict[str, Known]:
    """``AGENTS`` with the fake's timeouts of ``timeouts`` changed; every
    other call keeps its 0.3 s; ``repeats`` -- ``repeats_creation``."""
    known = AGENTS["fakeagent"]
    agent = replace(
        known.agent,
        timeouts={**known.agent.timeouts, **timeouts},
        repeats_creation=repeats,
    )
    return {"fakeagent": replace(known, agent=agent)}


PATIENT_AGENTS = agents_with(
    {"status": TIMEOUTS["status"], "create_payment": TIMEOUTS["create_payment"]}
)
"""The fake with the core's timeouts of ``status`` and ``create_payment``
(10 s, the most an agent's type may have): for a test whose fake does work
of its own -- in the database -- inside those calls (DM-347). The order of
the events is the test's; the timeout is a bound, never a wait."""

REPEATING_AGENTS = agents_with(
    {
        "status": TIMEOUTS["status"],
        "create_payment": TIMEOUTS["create_payment"],
        "repeat": TIMEOUTS["repeat"],
    },
    repeats=True,
)
"""The fake that knows its orders by its own id alone (DM-370), patient as
``PATIENT_AGENTS``."""

MANIFEST = 'schema: 1\ncontract: "1.0"\n'


def connection(
    enabled: bool = True,
    account: str = "acc-1",
    failures: int = 3,
    retry_s: int = 60,
    lifetime_s: int = 900,
    per_minute: int = 60,
    first_s: int = 60,
    every_s: int = 30,
) -> dict[str, object]:
    return {
        "type": "fakeagent",
        "enabled": enabled,
        "params": {"account": account},
        "health": {"failures": failures, "retry_s": retry_s},
        "attempt": {"lifetime_s": lifetime_s, "per_minute": per_minute},
        "reconcile": {"first_s": first_s, "every_s": every_s},
    }


def channel(**changed: object) -> dict[str, object]:
    """A channel of a valid form on the connection ``c1``; ``changed``
    replaces fields, ``None`` leaves one out."""
    found: dict[str, object] = {
        "id": "card",
        "kind": "card",
        "direction": "topup",
        "connection": "c1",
        "method": "m-card",
        "limits": {"min": 100, "max": None},
        "fee": {"percent": "0", "fixed": 0, "payer": "person"},
    }
    found.update(changed)
    return {key: value for key, value in found.items() if value is not None}


def profile(*channels: dict[str, object], currency: str = "EUR") -> dict[str, object]:
    return {"currency": currency, "channels": list(channels)}


TARIFFS_FILE = ".tariffs.json"
"""Where ``write_set`` keeps the tariffs of the channels it wrote: a name the
package never reads (an entry starting with ``.``), read back by
``tariffs_of`` and by ``tests.conftest.make_settings`` (DM-330)."""


def _major(amount: int, currency: str) -> str:
    """Minor units -> the major units of the parameter, every decimal of the
    currency written (``750`` EUR -> ``"7.50"``)."""
    digits = minor_units(currency)
    assert digits is not None
    return format(Decimal(amount).scaleb(-digits), f".{digits}f")


def tariff_row(channel: dict[str, object], currency: str) -> dict[str, str]:
    """The row of ``VELPAY_CHANNEL_TARIFFS`` of a channel of the tests'
    form: its ``fee`` and ``limits`` in minor units, as the package carried
    them before DM-330, written as the passport writes them."""
    fee = channel["fee"]
    limits = channel["limits"]
    assert isinstance(fee, dict) and isinstance(limits, dict)
    most = limits["max"]
    return {
        "percent": str(fee["percent"]),
        "fixed": _major(int(fee["fixed"]), currency),
        "min": _major(int(limits["min"]), currency),
        "max": "" if most is None else _major(int(most), currency),
    }


def write_set(
    root: Path,
    connections: dict[str, object] | None = None,
    profiles: dict[str, object] | None = None,
) -> Path:
    """A package in ``root``: the manifest, ``connections`` (none by default)
    and ``profiles`` by label (``p1`` with no channel by default).

    Changed by DM-330: a channel of the tests carries its ``fee`` and
    ``limits`` (``channel()``); the package gets the channel without them --
    its structure -- and the tariffs of every channel of every profile go to
    ``TARIFFS_FILE``, the rows of ``VELPAY_CHANNEL_TARIFFS``. A channel of
    the tests without ``fee`` or ``limits`` gets no row: a channel with no
    tariff."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "primer-package.yaml").write_text(MANIFEST, encoding="utf-8")
    (root / "connections.yaml").write_text(
        yaml.safe_dump({"connections": connections or {}}), encoding="utf-8"
    )
    (root / "profiles").mkdir(exist_ok=True)
    rows: dict[str, dict[str, str]] = {}
    for label, document in (profiles or {"p1": profile()}).items():
        written = document
        if isinstance(document, dict) and isinstance(document.get("channels"), list):
            currency = str(document.get("currency"))
            structure: list[object] = []
            for each in document["channels"]:
                tariffed = isinstance(each, dict) and {"id", "fee", "limits"} <= set(
                    each
                )
                if tariffed and isinstance(each, dict):
                    rows[str(each["id"])] = tariff_row(each, currency)
                structure.append(
                    {k: v for k, v in each.items() if k not in ("fee", "limits")}
                    if isinstance(each, dict)
                    else each
                )
            written = {**document, "channels": structure}
        (root / "profiles" / f"{label}.yaml").write_text(
            yaml.safe_dump(written), encoding="utf-8"
        )
    (root / TARIFFS_FILE).write_text(json.dumps(rows), encoding="utf-8")
    return root


def tariffs_of(root: Path) -> dict[str, object]:
    """The rows ``write_set`` wrote for the package in ``root``."""
    found: dict[str, object] = json.loads(
        (root / TARIFFS_FILE).read_text(encoding="utf-8")
    )
    return found
