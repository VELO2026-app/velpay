"""No callback without a signature that holds counts against the connection,
whatever kind of exception its body makes on the way to the signature, and
however long it takes (DM-287) -- the real adapter behind the real boundary,
and the app.

DM-278 caught the adapter's own refusals before the signature; the audit of
velpay@5ef7cec found two bodies that raised something else into the
boundary's trap, each counted: a ``merchantSignature`` of a character
``hmac.compare_digest`` does not take (``TypeError``), and a lone surrogate
in a signed field (``UnicodeEncodeError`` of ``sign``). Three of them from
outside -- the connection down, its channels hidden from every payer. Now any
``Exception`` before the signature holds is ``unconfirmed``; the class is
held by tests that make the steps on the way -- the text of a signed field,
``sign``, ``compare_digest`` -- raise kinds no code names. A Check Status
answer the same way is ``OrderOdd`` (DM-281), never an error. A parse that
blocked the loop is logged, and counts only when the signature held.

Each "not counted" goes with its pair "counted": a body the signature
confirms and whose form is not the agent's, a confirmed call that blocked.
"""

import asyncio
import hmac
import json
import logging
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents import boundary as boundary_module
from app.agents.boundary import ConnectionFailedError, Connections
from app.agents.bricks import adapter as module
from app.agents.bricks.money import from_agent
from app.agents.bricks.signature import sign
from app.agents.interface import (
    CallbackRefused,
    Connection,
    OrderOdd,
    RawRequest,
    Verified,
)
from app.configuration.loader import read_set, resolve
from app.main import create_app
from tests.agents.wayforpay.test_adapter import (
    FILE,
    KEY,
    PAYMENT,
    Params,
    Secrets,
    _dumps,
    agent_set,
    callback,
    found,
    params,
    raw,
)
from tests.conftest import TEST_ENV, make_settings, package_tariffs
from tests.fakes import tariffs_of

FAILURES = 3
"""The connection's ``health.failures``."""
TIMES = FAILURES + 2
"""Each body this many times: past the number that would take it down."""

NOT_ASCII = callback(merchantSignature="ж" * 32)
"""The audit's first body: ``compare_digest`` of a ``str`` not ASCII."""
SURROGATE = {**callback(), "cardPan": "\ud800"}
"""The audit's second body: a lone surrogate in a signed field, its
signature the one of the callback before -- ``sign`` cannot encode it."""


class UnnamedError(Exception):
    """A kind of exception no code of velpay names."""


RAISED = [ValueError("x"), LookupError("x"), ArithmeticError("x"), UnnamedError("x")]


def package(root: Path) -> Path:
    return agent_set(
        root,
        {
            "c1": {
                "type": "wayforpay",
                "enabled": True,
                "params": params(),
                "health": {"failures": FAILURES, "retry_s": 60},
                "attempt": {"lifetime_s": 900, "per_minute": 60},
                "reconcile": {"first_s": 60, "every_s": 30},
            }
        },
        {
            "p1": {
                "currency": "UAH",
                "channels": [
                    {
                        "id": "card",
                        "kind": "card",
                        "direction": "topup",
                        "connection": "c1",
                        "method": "card",
                        "limits": {"min": 100, "max": None},
                        "fee": {"percent": "0", "fixed": 0, "payer": "person"},
                    }
                ],
            }
        },
    )


SECRETS = {"c1": {"merchantSecretKey": KEY}}


class World:
    """The boundary over the real adapter of ``c1``; its client answers
    Check Status with ``self.answer``."""

    def __init__(self, root: Path) -> None:
        config = read_set(package(root), {})
        known = config.agents
        active = resolve(
            config,
            "p1",
            SECRETS,
            known,
            tariffs=tariffs_of(package(root)),
        )
        self.answer = httpx.Response(500)
        self.client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: self.answer)
        )
        self.connections = Connections(
            active.connections, active.adapters, known, self.client
        )

    def parse(self, document: object) -> object:
        request = document if isinstance(document, RawRequest) else raw(document)  # type: ignore[arg-type]
        return asyncio.run(self.connections.parse_callback("c1", request))

    def health(self) -> object:
        return self.connections.details()["c1"]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path / "set")
    yield made
    asyncio.run(made.client.aclose())


HEALTHY = {"state": "healthy", "failures": 0}


# -- the audit's two bodies ---------------------------------------------------------


@pytest.mark.parametrize("body", [NOT_ASCII, SURROGATE], ids=["not_ascii", "surrogate"])
def test_the_audit_s_bodies_never_count(world: World, body: dict[str, object]) -> None:
    for _ in range(TIMES):
        assert world.parse(body) == CallbackRefused(reason="unconfirmed")
    assert world.health() == HEALTHY
    assert world.connections.available() == {"c1"}


def test_a_confirmed_body_not_of_the_form_is_not_counted_either(world: World) -> None:
    """The signature holds, the status is not the agent's. Changed by DM-314
    (TZ 10.8): it counted; the signing key of the test merchant is public,
    and the agent does not send it again on our 503 -- not counted."""
    for _ in range(FAILURES):
        assert world.parse(callback(transactionStatus="Settled")) == CallbackRefused(
            reason="form", payment_id=PAYMENT
        )
    assert world.health() == HEALTHY


# -- the class: any kind on the way to the signature ---------------------------------


def _raising(error: Exception) -> object:
    def fail(*_: object, **__: object) -> object:
        raise error

    return fail


@pytest.mark.parametrize("error", RAISED, ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("step", ["_text", "sign"])
def test_any_kind_raised_before_the_signature_never_counts(
    world: World, monkeypatch: pytest.MonkeyPatch, step: str, error: Exception
) -> None:
    monkeypatch.setattr(module, step, _raising(error))
    for _ in range(TIMES):
        assert world.parse(callback()) == CallbackRefused(reason="unconfirmed")
    assert world.health() == HEALTHY


@pytest.mark.parametrize("error", RAISED, ids=lambda e: type(e).__name__)
def test_any_kind_raised_by_compare_digest_never_counts(
    world: World, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    monkeypatch.setattr(hmac, "compare_digest", _raising(error))
    for _ in range(TIMES):
        assert world.parse(callback()) == CallbackRefused(reason="unconfirmed")
    assert world.health() == HEALTHY


def test_a_cancellation_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """``CancelledError`` is no ``Exception``: not taken for unconfirmed."""
    monkeypatch.setattr(module, "sign", _raising(asyncio.CancelledError()))  # type: ignore[arg-type]
    adapter = module.Agent(
        FILE,
        Connection(
            id="c1",
            params=Params.model_validate(params()),
            secrets=Secrets.model_validate({"merchantSecretKey": KEY}),
        ),
        httpx.AsyncClient(),
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(adapter.parse_callback(raw(callback())))


# -- Check Status ---------------------------------------------------------------------


def _answer(body: dict[str, object]) -> httpx.Response:
    return httpx.Response(200, content=_dumps(body).encode())


@pytest.mark.parametrize(
    "body",
    [found(merchantSignature="ж" * 32), {**found(), "cardPan": "\ud800"}],
    ids=["not_ascii", "surrogate"],
)
def test_check_status_before_the_signature_is_one_odd_order(
    world: World, body: dict[str, object]
) -> None:
    world.answer = _answer(body)
    for _ in range(TIMES):
        verdict = asyncio.run(world.connections.status("c1", PAYMENT))
        assert verdict == OrderOdd(payment_id=PAYMENT)
    assert world.health() == HEALTHY


@pytest.mark.parametrize("error", RAISED, ids=lambda e: type(e).__name__)
def test_check_status_any_kind_before_the_signature_is_one_odd_order(
    world: World, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    monkeypatch.setattr(module, "_text", _raising(error))
    world.answer = _answer(found())
    verdict = asyncio.run(world.connections.status("c1", PAYMENT))
    assert verdict == OrderOdd(payment_id=PAYMENT)
    assert world.health() == HEALTHY


def test_check_status_not_200_is_still_the_connection_s_error(world: World) -> None:
    """The pair: the agent did not answer as the agent -- counted, as before."""
    world.answer = httpx.Response(502)
    with pytest.raises(ConnectionFailedError):
        asyncio.run(world.connections.status("c1", PAYMENT))
    assert world.health() == {"state": "healthy", "failures": 1}


def test_check_status_confirmed_answers_as_before(world: World) -> None:
    world.answer = _answer(found())
    verdict = asyncio.run(world.connections.status("c1", PAYMENT))
    assert verdict == Verified(
        payment_id=PAYMENT, result="approved", amount=50_750, currency="UAH"
    )


# -- a parse that blocked the loop ----------------------------------------------------


@pytest.fixture
def slow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    """The world with the core's timeout of a parse cut to 0.05 s."""
    monkeypatch.setattr(
        boundary_module,
        "TIMEOUTS",
        {**boundary_module.TIMEOUTS, "parse_callback": 0.05},
    )
    made = World(tmp_path / "set")
    yield made
    asyncio.run(made.client.aclose())


def _sleeping(inner: object) -> object:
    def slow(*args: object, **kwargs: object) -> object:
        time.sleep(0.1)
        return inner(*args, **kwargs)  # type: ignore[operator]

    return slow


def blocked(caplog: pytest.LogCaptureFixture) -> list[object]:
    return [
        r.ctx  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == "connection.blocked"
    ]


def test_an_unconfirmed_parse_that_blocked_is_logged_never_counted(
    slow: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(module, "sign", _sleeping(sign))
    with caplog.at_level(logging.WARNING, logger="app.agents.boundary"):
        for _ in range(TIMES):
            assert slow.parse(NOT_ASCII) == CallbackRefused(reason="unconfirmed")
    assert slow.health() == HEALTHY
    assert (
        blocked(caplog)
        == [{"connection": "c1", "call": "parse_callback", "error": "blocked"}] * TIMES
    )


def test_a_confirmed_parse_that_blocked_is_not_counted_either(
    slow: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The signature held, the loop stood still: logged, refused, not counted.
    Changed by DM-314 (TZ 10.8): a parse not finished never counts."""
    monkeypatch.setattr(module, "from_agent", _sleeping(from_agent))
    with (
        caplog.at_level(logging.WARNING, logger="app.agents.boundary"),
        pytest.raises(ConnectionFailedError),
    ):
        slow.parse(callback())
    assert slow.health() == {"state": "healthy", "failures": 0}
    assert blocked(caplog) == [
        {"connection": "c1", "call": "parse_callback", "error": "blocked"}
    ]


# -- in the app -----------------------------------------------------------------------


@pytest.fixture
def app(
    tmp_path: Path, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    async def idle(self: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("app.reconcile.Reconciler.run", idle)
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(package(tmp_path / "set")),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(package(tmp_path / "set")),
            "VELPAY_CONNECTION_SECRETS": json.dumps(SECRETS),
        }
    )
    with TestClient(create_app(settings, migrated_db)) as client:
        yield client


@pytest.mark.parametrize("body", [NOT_ASCII, SURROGATE], ids=["not_ascii", "surrogate"])
def test_the_audit_s_bodies_change_nothing_in_the_app(
    app: TestClient, body: dict[str, object]
) -> None:
    before = app.get("/").headers["content-security-policy"]
    assert "secure.wayforpay.com" in before
    for _ in range(TIMES):
        response = app.post("/v1/callback/c1", content=raw(body).body)
        assert (response.status_code, response.content) == (503, b"")
    health = app.get("/health").json()["details"]["connections"]
    assert health == {"c1": HEALTHY}
    assert app.get("/").headers["content-security-policy"] == before
