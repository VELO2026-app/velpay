"""WayForPay given by data keeps every outcome of its module (DM-371).

``GRID`` is what the module of DM-262 answered at velpay ``4657355``, taken by
running it before it was removed: a status and a code, asked by Check Status
and brought by a callback, both signed. The samples of the package and the
payment of the stand of 2026-12-22 follow, then the main race of the line and
the twin of a repeat, on the agent the package gives."""

import asyncio
import json
import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import yaml
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from starlette.types import ASGIApp

import app.main as main
from app.agents.interface import (
    CallbackRefused,
    NotOurs,
    OrderOdd,
    Unknown,
    Verified,
)
from app.configuration.loader import ConfigError, read_set
from app.database import make_engine
from app.main import create_app
from app.reconcile import Reconciler
from app.validate import check_package
from tests.agents.wayforpay.test_adapter import (
    ACCOUNT,
    KEY,
    PACKAGE,
    PAYMENT,
    _dumps,
    agent_set,
    answering,
    callback,
    found,
    make,
    params,
    raw,
    run,
    signed_by_hand,
)
from tests.conftest import TEST_ENV, make_settings, package_tariffs
from tests.fakes import channel, profile
from tests.test_settle import LATER, state
from tests.test_settle import make as make_payment

ODD = "odd"
UNKNOWN = "unknown"

GRID = [
    # transactionStatus, reasonCode, Check Status, a callback
    ("Approved", "1100", "approved", "approved"),
    ("Approved", Decimal(1100), "approved", "approved"),
    ("Approved", "1127", ODD, "approved"),
    ("Approved", "1127.0", ODD, "approved"),
    ("Declined", "1127", UNKNOWN, "declined"),
    ("Declined", Decimal(1127), UNKNOWN, "declined"),
    ("Declined", "1127.0", UNKNOWN, "declined"),
    ("Declined", "1.127E3", UNKNOWN, "declined"),
    ("Declined", "1125", "cancelled", "cancelled"),
    ("Declined", "1125.0", "declined", "declined"),
    ("Declined", "1124", "expired", "expired"),
    ("Declined", "", "declined", "declined"),
    ("InProcessing", Decimal(1131), "pending", "pending"),
    ("Settled", "1100", ODD, "form"),
    ("Settled", "1127", ODD, "form"),
]


def _word(answer: object) -> str:
    match answer:
        case Verified():
            assert (answer.amount, answer.currency) == (50_750, "UAH")
            assert answer.payment_id == PAYMENT
            return answer.result
        case Unknown():
            return UNKNOWN
        case OrderOdd():
            return ODD
        case CallbackRefused():
            return answer.reason
        case NotOurs():
            return "not_ours"
    raise AssertionError(answer)


@pytest.mark.parametrize(("status", "code", "asked", "called"), GRID)
def test_the_grid_of_the_module_is_the_data_s(
    status: str, code: object, asked: str, called: str
) -> None:
    fields = {"transactionStatus": status, "reasonCode": code}
    adapter, _ = make(answering(found(**fields)))
    assert _word(run(adapter.status(PAYMENT))) == asked
    assert _word(run(adapter.parse_callback(raw(callback(**fields))))) == called


@pytest.mark.parametrize(
    ("changed", "asked", "called"),
    [
        ({"merchantSignature": "0" * 32}, ODD, "unconfirmed"),
        ({"merchantAccount": "another_merchant"}, ODD, "form"),
        ({"orderReference": "DH783023"}, ODD, "not_ours"),
        # the reference is looked at before the status: another's order may
        # have a status velpay never saw
        ({"orderReference": "DH1", "transactionStatus": "New"}, ODD, "not_ours"),
        ({"amount": Decimal("507.505")}, ODD, "form"),
        ({"amount": ""}, ODD, "form"),
        ({"currency": "uah"}, ODD, "form"),
        ({"repayUrl": "x", "fee": {"a": 1}}, "approved", "approved"),
    ],
)
def test_the_rest_of_the_grid(
    changed: dict[str, object], asked: str, called: str
) -> None:
    adapter, _ = make(answering(found(**changed)))
    assert _word(run(adapter.status(PAYMENT))) == asked
    assert _word(run(adapter.parse_callback(raw(callback(**changed))))) == called


def test_a_signed_field_not_there_confirms_nothing_either_way() -> None:
    body = callback()
    del body["authCode"]
    adapter, _ = make(answering(body))
    assert run(adapter.status(PAYMENT)) == OrderOdd(payment_id=PAYMENT)
    assert run(adapter.parse_callback(raw(body))) == CallbackRefused(
        reason="unconfirmed"
    )


# -- the stand of 2026-12-22 (DM-263) ----------------------------------------------

STAND_ORDER = uuid.UUID("69d737a5-c3c9-4f64-b1bb-3e286ac6d425")


@pytest.mark.parametrize(
    ("status", "code", "result"),
    [("InProcessing", 1131, "pending"), ("Approved", 1100, "approved")],
)
def test_the_payment_of_the_stand_of_2026_12_22(
    status: str, code: int, result: str
) -> None:
    """Put together by the documentation, not recorded: the log of the stand
    keeps the status, the code and 1.00 UAH, hides the person's fields and
    drops the signature, so the bodies cannot be had back byte for byte."""
    fields = {
        "orderReference": str(STAND_ORDER),
        "amount": Decimal(1),
        "transactionStatus": status,
        "reasonCode": Decimal(code),
    }
    verdict = Verified(STAND_ORDER, result, 100, "UAH")  # type: ignore[arg-type]
    adapter, _ = make(answering(found(**fields)))
    assert run(adapter.status(STAND_ORDER)) == verdict
    assert run(adapter.parse_callback(raw(callback(**fields)))) == verdict


# -- the package -------------------------------------------------------------------


def test_the_agent_names_no_bound_of_an_order(tmp_path: Path) -> None:
    """[P] ``orderLifetime``: neither a least nor a most (DM-409): said in
    the file, so any the core takes is taken."""
    root = _set(tmp_path)
    path = root / "connections.yaml"
    document = yaml.safe_load(path.read_text())
    for seconds in (20, 31_536_000):
        for each in document["connections"].values():
            each["attempt"]["lifetime_s"] = seconds
        path.write_text(yaml.safe_dump(document))
        assert check_package(root) == 0


def _set(root: Path) -> Path:
    return agent_set(
        root,
        {
            "c1": {
                "type": "wayforpay",
                "enabled": True,
                "params": params(),
                "health": {"failures": 3, "retry_s": 30},
                "attempt": {"lifetime_s": 900, "per_minute": 60},
                "reconcile": {"first_s": 60, "every_s": 30},
            }
        },
        {"p1": profile(channel(method="card"), currency="UAH")},
    )


def test_the_package_of_the_agent_passes_the_check(tmp_path: Path) -> None:
    assert check_package(_set(tmp_path)) == 0


def test_the_samples_are_the_recorded_bodies_and_the_two_of_12_22() -> None:
    """Changed by DM-392: the answers to a creation, with no money, are apart
    (``test_refusal.py``)."""
    given = yaml.safe_load(
        (PACKAGE / "agents/wayforpay.samples.yaml").read_text(encoding="utf-8")
    )
    found = [
        (s["source"], s["verdict"], s["amount"])
        for s in given["samples"]
        if s["call"] != "create"
    ]
    assert found == [
        ("recorded", "unknown", None),
        ("recorded", "declined", 2000),
        ("recorded", "declined", 100),
        ("documented", "pending", 100),
        ("documented", "approved", 100),
    ]
    assert given["params"]["merchantAccount"] == ACCOUNT
    assert given["secrets"] == {"merchantSecretKey": KEY}


@pytest.mark.parametrize(
    ("was", "now"),
    [
        (
            "{ status: Declined }, then: declined",
            "{ status: Declined }, then: approved",
        ),
        (
            "{ status: Refunded }, then: declined",
            "{ status: Refunded }, then: approved",
        ),
        ("{ status: InProcessing }, then: p", "{ status: Processing }, then: p"),
        ("number: 1127", "number: 1105"),
        ('separator: ";"', 'separator: ","'),
        ("kind: decimal", "kind: minor"),
        ("- cardPan\n        - transactionStatus", "- transactionStatus"),
    ],
)
def test_a_misprint_of_money_in_the_file_is_caught_by_the_samples(
    tmp_path: Path, was: str, now: str
) -> None:
    root = _set(tmp_path)
    path = root / "agents" / "wayforpay.yaml"
    text_ = path.read_text(encoding="utf-8")
    assert text_.count(was) == 1
    path.write_text(text_.replace(was, now), encoding="utf-8")
    with pytest.raises(ConfigError, match=r"wayforpay\.samples\.yaml: samples\.\d"):
        read_set(root, {})


# -- on the server's path ----------------------------------------------------------


class Agent:
    """The agent's side: Check Status answers ``body`` once ``free`` is set."""

    def __init__(self) -> None:
        self.asked = asyncio.Event()
        self.free = asyncio.Event()
        self.body = b""

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.wayforpay.com/api"
        self.asked.set()
        await self.free.wait()
        return httpx.Response(200, content=self.body)


def paid(ident: uuid.UUID, **changed: object) -> dict[str, object]:
    """The agent's word of a payment of ``tests.test_settle``."""
    return callback(
        orderReference=str(ident), amount=Decimal("507.5"), currency="EUR", **changed
    )


@pytest.fixture
def agent(monkeypatch: pytest.MonkeyPatch) -> Iterator[Agent]:
    made = Agent()
    monkeypatch.setattr(
        main,
        "HttpClient",
        lambda **how: httpx.AsyncClient(transport=httpx.MockTransport(made), **how),
    )
    yield made


def _app(root: Path, url: str) -> ASGIApp:
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(_set(root)),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps({"c1": {"merchantSecretKey": KEY}}),
        }
    )
    return create_app(settings, url, clock=lambda: LATER)


def _inside(app: object) -> object:
    """The ``FastAPI`` object under the middlewares of the factory."""
    while not hasattr(app, "state"):
        app = app.app  # type: ignore[attr-defined]
    return app


def test_the_callback_against_the_reconciliation_is_one_payment(
    tmp_path: Path, migrated_db: str, agent: Agent
) -> None:
    """The main race of the line on the agent the package gives: the
    reconciliation has the agent's ``Approved`` in hand and the callback
    comes with it; both wait for the invoice, held by the test, then go: one
    transition, one fact, the agent's ``accept`` for its callback."""
    ident = make_payment(migrated_db)
    app = _app(tmp_path, migrated_db)
    page = _inside(app).state.page  # type: ignore[attr-defined]
    agent.body = _dumps(paid(ident)).encode()

    async def waiting(watch: AsyncConnection, count: int) -> None:
        """Until ``count`` backends wait for a lock of the test's. Each look is
        a transaction of its own: within one, ``pg_stat_activity`` is the
        picture of the first look for ever."""
        statement = text(
            "SELECT count(*) FROM pg_stat_activity WHERE datname ="
            " current_database() AND wait_event_type = 'Lock'"
        )
        for _ in range(500):
            waits = (await watch.execute(statement)).scalar_one()
            await watch.rollback()
            if waits >= count:
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the two did not come to the invoice")

    async def go() -> httpx.Response:
        engine = make_engine(migrated_db)
        reconciler = Reconciler(
            page.engine, page.connections, page.active, lambda: LATER
        )
        transport = httpx.ASGITransport(app=app)
        try:
            async with (
                engine.connect() as hold,
                engine.connect() as watch,
                httpx.AsyncClient(transport=transport, base_url="http://t") as client,
            ):
                await hold.execute(text("SELECT 1 FROM invoices FOR UPDATE"))
                step = asyncio.create_task(reconciler.reconcile())
                await agent.asked.wait()
                call = asyncio.create_task(
                    client.post("/v1/callback/c1", content=raw(paid(ident)).body)
                )
                agent.free.set()
                await waiting(watch, 2)
                await hold.rollback()
                await step
                return await call
        finally:
            await engine.dispose()
            await page.engine.dispose()

    response = asyncio.run(go())
    assert response.status_code == 200
    body = response.json()
    assert (body["orderReference"], body["status"]) == (str(ident), "accept")
    assert body["signature"] == signed_by_hand(str(ident), "accept", str(body["time"]))
    after = state(migrated_db)
    assert (after["payment"], after["invoice"]) == ("approved", "paid")
    assert after["journal"] == ["payment:pending>approved", "invoice:open>paid"]
    assert [f[0] for f in after["facts"]] == ["invoice.paid"]  # type: ignore[attr-defined]


def test_the_same_callback_twice_is_one_payment(
    tmp_path: Path, migrated_db: str, agent: Agent
) -> None:
    """Twin REPEAT: both taken with ``accept``, one transition, one fact; the
    refund after it is taken and changes nothing."""
    ident = make_payment(migrated_db)
    app = _app(tmp_path, migrated_db)
    page = _inside(app).state.page  # type: ignore[attr-defined]
    bodies = [
        raw(paid(ident)).body,
        raw(paid(ident)).body,
        raw(paid(ident, transactionStatus="Refunded")).body,
    ]

    async def go() -> list[int]:
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://t"
            ) as client:
                return [
                    (await client.post("/v1/callback/c1", content=body)).status_code
                    for body in bodies
                ]
        finally:
            await page.engine.dispose()

    assert asyncio.run(go()) == [200, 200, 200]
    after = state(migrated_db)
    assert after["journal"] == ["payment:pending>approved", "invoice:open>paid"]
    assert [f[0] for f in after["facts"]] == ["invoice.paid"]  # type: ignore[attr-defined]
