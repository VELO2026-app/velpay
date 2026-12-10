"""Nothing from the browser changes an outcome (DM-260, TZ 5.7, par0 6.4).

Every input of velpay's two page endpoints is sent -- tokens good and bad,
repeated, channels offered and not, the agent answering, failing, hanging --
and the database is measured: payments only ``created``, ``pending`` or
``failed`` (velpay's own call failing), invoices only ``open`` or
``refused``, no fact of an outcome. The pair: one callback of the agent
then makes the invoice ``paid`` with its fact.
"""

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents.interface import PageAction, RawReply, Verified
from tests.conftest import client_for, query_scalar
from tests.fakes import ANY, script
from tests.test_invoice_page import CHANNELS, NOW, make_app, raw_token, token

ACTION = PageAction(kind="external", url="https://pay.fake-agent.example/pay/1")
TOKENS = [
    token(),
    token(key="k-2", amount=10_000),
    token(key="k-3", amount=10),
    token(key="k-4", currency="USD"),
    token(key="k-5", exp=int(NOW.timestamp()) - 1),
    raw_token("[]"),
    "x.y",
    "",
]


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


def everything_a_browser_can_send(client: TestClient) -> None:
    for tok in TOKENS:
        client.post("/v1/page/invoice", json={"token": tok})
        client.post("/v1/page/invoice", json={"token": tok})
    for channel in ("nope", "qr"):
        client.post(
            "/v1/page/payment",
            json={"token": token(key="k-2", amount=10_000), "channel": channel},
        )
    # Changed by DM-281: the last choice repeats the first (k-1, card) while
    # its attempt lives -- it answers with that attempt, the agent is not
    # called: three orders, not four.
    script("c1").expect("create_payment", returns=ACTION).expect(
        "create_payment", given=ANY, raises=RuntimeError("down")
    ).expect("create_payment", given=ANY, hangs=True)
    for tok, channel in [
        (token(), "card"),
        (token(), "qr"),
        (token(key="k-2", amount=10_000), "card"),
        (token(), "card"),
    ]:
        client.post("/v1/page/payment", json={"token": tok, "channel": channel})
    for body in (b"", b"{}", b'{"token": 1, "channel": "card"}'):
        client.post("/v1/page/payment", content=body)
        client.post("/v1/page/invoice", content=body)


STATUSES = {
    "payments": "SELECT coalesce(json_agg(DISTINCT status ORDER BY status), '[]')"
    " FROM payments",
    "invoices": "SELECT coalesce(json_agg(DISTINCT status ORDER BY status), '[]')"
    " FROM invoices",
}


def statuses(url: str, table: str) -> object:
    return query_scalar(url, STATUSES[table])


def outcome_facts(url: str) -> object:
    return query_scalar(
        url,
        "SELECT count(*) FROM facts WHERE type IN"
        " ('invoice.paid', 'invoice.overpaid', 'invoice.expired')",
    )


def test_no_input_of_the_pages_changes_an_outcome(
    client: TestClient, migrated_db: str
) -> None:
    everything_a_browser_can_send(client)
    assert statuses(migrated_db, "payments") == ["failed", "pending"]
    assert statuses(migrated_db, "invoices") == ["open", "refused"]
    assert outcome_facts(migrated_db) == 0
    assert query_scalar(migrated_db, "SELECT count(*) FROM payments") == 3


def test_the_agent_s_callback_does_what_the_pages_cannot(
    client: TestClient, migrated_db: str
) -> None:
    """Pair: the same app, one callback -- the invoice is paid."""
    everything_a_browser_can_send(client)
    ident = query_scalar(
        migrated_db,
        "SELECT p.id::text FROM payments p JOIN invoices i ON i.id = p.invoice_id"
        " WHERE i.key = 'k-1' AND p.status = 'pending' AND p.channel = 'card'"
        " ORDER BY p.id LIMIT 1",
    )
    payment = uuid.UUID(str(ident))
    verdict = Verified(
        payment_id=payment, result="approved", amount=50_750, currency="EUR"
    )
    script("c1").expect("parse_callback", returns=verdict).expect(
        "callback_reply", given=verdict, returns=RawReply(200, {}, b"accept")
    )
    response = client.post("/v1/callback/c1", content=b"{}")
    assert response.status_code == 200
    assert "paid" in statuses(migrated_db, "invoices")  # type: ignore[operator]
    assert outcome_facts(migrated_db) == 1
