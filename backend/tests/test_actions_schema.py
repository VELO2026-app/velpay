"""The table of actions in the schema (DM-281, migration 0004): its rules
live in the database, measured here -- not in the code that writes it.

Insert only: an UPDATE and a TRUNCATE are refused; a DELETE only after the
term of keeping of the invoice, as the payment's own rows. CHECK: the kind
is one of three, an address with ``frame`` and ``external`` and none with
``embedded``, an address of https, ``params`` an object, a term after the
moment written. One row per payment, of a payment that is.
"""

from datetime import datetime, timedelta

import pytest

from tests.money import AT, Step, ident, invoice, payment, refused, run, scalar


def action(
    payment_id: str,
    invoice_id: str,
    *,
    kind: object = "external",
    url: object = "https://pay.agent.example/1",
    params: object = "{}",
    expires_at: datetime | str | None = None,
    at: datetime | str = AT,
) -> Step:
    moment = datetime.fromisoformat(at) if isinstance(at, str) else at
    if isinstance(expires_at, str):
        expires_at = datetime.fromisoformat(expires_at)
    return (
        "INSERT INTO payment_actions (payment_id, invoice_id, kind, url, params,"
        " expires_at, created_at) VALUES (:p, :i, :kind, :url, CAST(:params AS jsonb),"
        " :expires_at, :at)",
        {
            "p": payment_id,
            "i": invoice_id,
            "kind": kind,
            "url": url,
            "params": params,
            "expires_at": expires_at or moment + timedelta(seconds=900),
            "at": moment,
        },
    )


def written(url: str, at: datetime | str = AT, key: str = "k-1") -> tuple[str, str]:
    """An invoice with a payment ``pending``; their ids."""
    invoice_id, payment_id = ident(), ident()
    run(
        url,
        *invoice(invoice_id, key, at=at),
        *payment(payment_id, invoice_id, at=at),
    )
    return invoice_id, payment_id


def test_an_action_of_each_kind_is_written(migrated_db: str) -> None:
    invoice_id, payment_id = written(migrated_db)
    run(migrated_db, action(payment_id, invoice_id))
    _, embedded = written(migrated_db, key="k-2")
    second = scalar(
        migrated_db,
        "SELECT invoice_id::text FROM payments WHERE id = :p",
        {"p": embedded},
    )
    run(
        migrated_db,
        action(
            embedded, str(second), kind="embedded", url=None, params='{"widget": "w"}'
        ),
    )
    assert scalar(migrated_db, "SELECT count(*) FROM payment_actions") == 2


@pytest.mark.parametrize(
    ("changed", "rule"),
    [
        ({"kind": "popup"}, "ck_payment_actions_kind"),
        ({"kind": "frame", "url": None}, "ck_payment_actions_url"),
        ({"kind": "embedded"}, "ck_payment_actions_url"),
        ({"url": "http://pay.agent.example/1"}, "ck_payment_actions_url"),
        ({"params": "[]"}, "ck_payment_actions_params"),
        ({"expires_at": AT}, "ck_payment_actions_expires_at"),
    ],
)
def test_an_action_out_of_form_is_refused(
    migrated_db: str, changed: dict[str, object], rule: str
) -> None:
    invoice_id, payment_id = written(migrated_db)
    problem = refused(migrated_db, action(payment_id, invoice_id, **changed))  # type: ignore[arg-type]
    assert rule in problem


def test_one_action_to_a_payment_that_is(migrated_db: str) -> None:
    invoice_id, payment_id = written(migrated_db)
    run(migrated_db, action(payment_id, invoice_id))
    assert "pk_payment_actions" in refused(
        migrated_db, action(payment_id, invoice_id, url="https://pay.agent.example/2")
    )
    assert "fk_payment_actions_payment_id" in refused(
        migrated_db, action(ident(), invoice_id)
    )


def test_an_action_never_changes(migrated_db: str) -> None:
    invoice_id, payment_id = written(migrated_db)
    run(migrated_db, action(payment_id, invoice_id))
    for statement in (
        "UPDATE payment_actions SET url = 'https://pay.agent.example/2'",
        "UPDATE payment_actions SET expires_at = expires_at + interval '1 hour'",
        "TRUNCATE payment_actions",
    ):
        problem = refused(migrated_db, (statement, {}))
        assert "of payment_actions is refused" in problem
    assert scalar(migrated_db, "SELECT url FROM payment_actions") == (
        "https://pay.agent.example/1"
    )


def test_an_action_is_kept_for_the_term(migrated_db: str) -> None:
    """1095 days after the last change: still kept; 1097: it goes, with the
    payment's own rows."""
    for days, key in ((1095, "k-kept"), (1097, "k-gone")):
        at = scalar(
            migrated_db, "SELECT now() - make_interval(days => :d)", {"d": days}
        )
        assert isinstance(at, datetime)
        invoice_id, payment_id = written(migrated_db, at=at, key=key)
        run(migrated_db, action(payment_id, invoice_id, at=at))
        delete = (
            "DELETE FROM payment_actions WHERE payment_id = :p",
            {"p": payment_id},
        )
        if days == 1095:
            assert "DELETE of payment_actions before the term of keeping" in refused(
                migrated_db, delete
            )
        else:
            run(migrated_db, delete)
    assert scalar(migrated_db, "SELECT count(*) FROM payment_actions") == 1
