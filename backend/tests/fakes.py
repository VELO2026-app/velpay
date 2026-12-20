"""A type of agent for the tests only, and packages of configuration.

The core's paths that go through an adapter's declaration -- a connection's
params, a channel's method, the words of an agent, the secrets each adapter
gets -- are tested with ``AGENTS``, not with the build's adapters (DM-262 brought
the first; its own tests are under tests/agents/),
given to the loader and to ``create_app`` in place of the registry. It lives
here, never in ``app/`` nor in the runtime image (DM-255, the answer to the
gate, 10). Its adapter is a strict fake driven by a ``Script`` per connection
(DM-258): its timeouts are lowered to 0.3 s, as an agent's type may.
"""

import asyncio
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from app.agents.interface import (
    AgentType,
    CallbackRefused,
    Connection,
    HttpClient,
    OrderOdd,
    PageAction,
    PaymentRequest,
    RawReply,
    RawRequest,
    Unknown,
    Verified,
)
from app.agents.registry import Known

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

    async def parse_callback(self, request: RawRequest) -> Verified | CallbackRefused:
        return await self.script.take("parse_callback", request)  # type: ignore[return-value]

    async def callback_reply(self, verdict: Verified) -> RawReply:
        return await self.script.take("callback_reply", verdict)  # type: ignore[return-value]

    async def status(self, payment_id: uuid.UUID) -> Verified | Unknown | OrderOdd:
        return await self.script.take("status", payment_id)  # type: ignore[return-value]

    async def probe(self) -> None:
        return await self.script.take("probe", None)  # type: ignore[return-value]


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
    },
)
AGENTS = {"fakeagent": Known(FAKE, frozenset({"fakeagent", "fakeword"}))}

MANIFEST = 'schema: 1\ncontract: "1.0"\n'


def connection(
    enabled: bool = True,
    account: str = "acc-1",
    failures: int = 3,
    retry_s: int = 60,
    lifetime_s: int = 900,
    per_minute: int = 60,
) -> dict[str, object]:
    return {
        "type": "fakeagent",
        "enabled": enabled,
        "params": {"account": account},
        "health": {"failures": failures, "retry_s": retry_s},
        "attempt": {"lifetime_s": lifetime_s, "per_minute": per_minute},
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


def write_set(
    root: Path,
    connections: dict[str, object] | None = None,
    profiles: dict[str, object] | None = None,
) -> Path:
    """A package in ``root``: the manifest, ``connections`` (none by default)
    and ``profiles`` by label (``p1`` with no channel by default)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "primer-package.yaml").write_text(MANIFEST, encoding="utf-8")
    (root / "connections.yaml").write_text(
        yaml.safe_dump({"connections": connections or {}}), encoding="utf-8"
    )
    (root / "profiles").mkdir(exist_ok=True)
    for label, document in (profiles or {"p1": profile()}).items():
        (root / "profiles" / f"{label}.yaml").write_text(
            yaml.safe_dump(document), encoding="utf-8"
        )
    return root
