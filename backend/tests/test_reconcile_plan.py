"""The reconciliation finds its rows by index, not by a pass over the table
(DM-279, migration 0005).

The picture of a year in production: thousands of invoices and payments at
their end, a few still to finish. The base is filled at 0004 by the way the
app writes -- an invoice ``open`` with its journal row, a payment
``created``, then ``pending``, then ``approved`` with the invoice ``paid``,
every step journaled -- then migrated to 0005 and ``VACUUM ANALYZE``d, as
autovacuum keeps a live base. An index present while one transaction fills
the tables would be bloated by the rows that passed through it and the
planner would rightly pass over the table: that would measure the filling,
not the index (the gate of DM-279).

``N`` rows: below about 2000 the planner passes over a table this small (300
-- a pass; 1000 -- a bitmap of the index; 2000 and up -- the index), 5000 is
a margin of two and a half. The plans are of the very query objects of
app/reconcile.py, ``EXPLAIN`` put before their text: the index's name in the
plan, no ``Seq Scan`` of the table.

The rows the queries give do not change: each is compared with the same
query in a transaction that may not use an index (``SET LOCAL``), whose plan
is a pass -- two ways to one answer, measured apart.

Changed by DM-319: the asks of payments at an unpaid end (migration 0006).
The base of a year has an ask ended for each of the ``N`` - 2 ``LIVE``
payments at their end, written as ended (the way a row looks after its
answer), and ``LIVE`` open, of the ``pending`` payments (``c1`` and ``c2``
alike); ``_DUE_ASKS`` walks the open ones by ``ix_payment_asks_due_at``,
``_ASKS_DUE`` counts them by a partial index of the open rows.

Changed by DM-315: the page counts the new orders of a connection in the
last minute (``app.ledger._ORDERS``) by ``ix_payments_connection`` (migration
0007) -- a range of one connection's payments by their moment, never a pass.

Changed by DM-332: the payments nobody can finish (``_STRANDED``) are the
``created`` or ``pending`` ones by ``ix_payments_status_changed_at`` and
those with an ask open by ``ix_payment_asks_payment_id``, each payment once.
"""

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final

import pytest
from alembic import command
from sqlalchemy import TextClause, text

from app.database import make_engine
from app.ledger import _ORDERS
from app.reconcile import (
    _ASKS_DUE,
    _DUE_ASKS,
    _DUE_INVOICES,
    _DUE_PAYMENTS,
    _STRANDED,
    BATCH,
)
from tests.conftest import alembic_config, execute, query_scalar

N: Final = 5000
"""Invoices and payments, each one of the other; the SQL of ``FILL`` writes
the numbers out (5000, ``N`` - ``LIVE`` = 4990, ``N`` - 2 ``LIVE`` = 4980,
``BASE_EXP``), and ``test_the_year_is_as_planned`` measures what it made."""
LIVE: Final = 10
"""The last ``LIVE`` payments stay ``created``, the ``LIVE`` before them
``pending``; their invoices stay ``open``. Payment ``g`` is of ``c1`` when
``g`` is even, of ``c2`` when odd."""

BASE_EXP: Final = 1_765_086_400
"""The ``exp`` of invoice ``g`` is ``BASE_EXP + g``."""

FAR: Final = datetime(2027, 1, 1, tzinfo=UTC)
_SECOND: Final = timedelta(seconds=1)
START: Final = (datetime.min.replace(tzinfo=UTC), uuid.UUID(int=0))

FILL: Final = (
    "INSERT INTO invoices SELECT"
    " ('00000000-0000-4000-8000-' || lpad(to_hex(g), 12, '0'))::uuid,"
    " 'k-' || g, 1, 50000, 'EUR', 'en', 1765000000, 1765086400 + g, 'open',"
    " timestamptz '2026-12-01' + g * interval '1 second',"
    " timestamptz '2026-12-01' + g * interval '1 second'"
    " FROM generate_series(1, 5000) g",
    "INSERT INTO status_log (invoice_id, entity, from_status, to_status, at)"
    " SELECT id, 'invoice', NULL, 'open', status_changed_at FROM invoices",
    "INSERT INTO payments SELECT"
    " ('00000000-0000-4000-9000-' || lpad(to_hex(g), 12, '0'))::uuid,"
    " ('00000000-0000-4000-8000-' || lpad(to_hex(g), 12, '0'))::uuid,"
    " 'card', CASE WHEN g % 2 = 0 THEN 'c1' ELSE 'c2' END, 50000, 0, 'EUR',"
    " 'created', timestamptz '2026-12-01' + g * interval '1 second',"
    " timestamptz '2026-12-01' + g * interval '1 second'"
    " FROM generate_series(1, 5000) g",
    "INSERT INTO status_log (invoice_id, payment_id, entity, from_status,"
    " to_status, at) SELECT invoice_id, id, 'payment', NULL, 'created',"
    " status_changed_at FROM payments",
    "UPDATE payments SET status = 'pending',"
    " status_changed_at = status_changed_at + interval '1 millisecond'"
    " WHERE created_at <= timestamptz '2026-12-01' + 4990 * interval '1 second'",
    "INSERT INTO status_log (invoice_id, payment_id, entity, from_status,"
    " to_status, at) SELECT invoice_id, id, 'payment', 'created', 'pending',"
    " status_changed_at FROM payments WHERE status = 'pending'",
    "UPDATE payments SET status = 'approved',"
    " status_changed_at = status_changed_at + interval '1 millisecond'"
    " WHERE status = 'pending' AND created_at <= timestamptz '2026-12-01'"
    " + 4980 * interval '1 second'",
    "INSERT INTO status_log (invoice_id, payment_id, entity, from_status,"
    " to_status, at) SELECT invoice_id, id, 'payment', 'pending', 'approved',"
    " status_changed_at FROM payments WHERE status = 'approved'",
    "UPDATE invoices i SET status = 'paid', status_changed_at = p.status_changed_at"
    " FROM payments p WHERE p.invoice_id = i.id AND p.status = 'approved'",
    "INSERT INTO status_log (invoice_id, entity, from_status, to_status, at)"
    " SELECT id, 'invoice', 'open', 'paid', status_changed_at FROM invoices"
    " WHERE status = 'paid'",
)

ASKS: Final = (
    "INSERT INTO payment_asks (payment_id, invoice_id, kind, due_at, created_at,"
    " ended_at, ended_by) SELECT id, invoice_id, 'control', status_changed_at,"
    " status_changed_at, status_changed_at, 'approved' FROM payments"
    " WHERE status = 'approved'",
    "INSERT INTO payment_asks (payment_id, invoice_id, kind, due_at, created_at)"
    " SELECT id, invoice_id, 'control', status_changed_at, status_changed_at"
    " FROM payments WHERE status = 'pending'",
)
"""After the head (0006): the asks of the year, ended and open."""

PAYMENTS_INDEX: Final = "ix_payments_status_changed_at"
ASKS_INDEX: Final = "ix_payment_asks_due_at"
INVOICES_INDEX: Final = "ix_invoices_exp"


async def _vacuum(url: str) -> None:
    engine = make_engine(url)
    try:
        async with engine.connect() as conn:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.execute(text("VACUUM ANALYZE payments"))
            await conn.execute(text("VACUUM ANALYZE invoices"))
            await conn.execute(text("VACUUM ANALYZE payment_asks"))
    finally:
        await engine.dispose()


@pytest.fixture(scope="module")
def year(test_url: str) -> str:
    """The base of a year: filled at 0004, migrated to the head, vacuumed."""
    execute(test_url, "DROP SCHEMA public CASCADE", "CREATE SCHEMA public")
    command.upgrade(alembic_config(), "0004")
    execute(test_url, *FILL)
    command.upgrade(alembic_config(), "head")
    execute(test_url, *ASKS)
    asyncio.run(_vacuum(test_url))
    return test_url


def test_the_year_is_as_planned(year: str) -> None:
    """The picture the plans stand on, measured: ``N`` - 2 ``LIVE`` at their
    end, ``LIVE`` ``pending``, ``LIVE`` ``created``; their invoices open."""
    assert (
        query_scalar(
            year,
            "SELECT string_agg(status || ':' || n, ',' ORDER BY status) FROM"
            " (SELECT status, count(*) AS n FROM payments GROUP BY status) s",
        )
        == "approved:4980,created:10,pending:10"
    )
    assert (
        query_scalar(
            year,
            "SELECT string_agg(status || ':' || n, ',' ORDER BY status) FROM"
            " (SELECT status, count(*) AS n FROM invoices GROUP BY status) s",
        )
        == "open:20,paid:4980"
    )


def test_the_indexes_of_the_reconciliation_are_in_the_schema(year: str) -> None:
    """Their form as the database holds it -- the condition too, which the
    comparison of the models with the schema does not read."""
    found = query_scalar(
        year,
        "SELECT string_agg(indexdef, ' | ' ORDER BY indexname) FROM pg_indexes"
        " WHERE indexname IN ('ix_invoices_exp', 'ix_payments_status_changed_at')",
    )
    assert found == (
        "CREATE INDEX ix_invoices_exp ON public.invoices USING btree (exp)"
        " WHERE (status = 'open'::text)"
        " | CREATE INDEX ix_payments_status_changed_at ON public.payments"
        " USING btree (status_changed_at, id)"
        " WHERE (status = ANY (ARRAY['created'::text, 'pending'::text]))"
    )


def test_the_indexes_of_the_asks_are_in_the_schema(year: str) -> None:
    """DM-319: both partial, of the open asks; one of them unique."""
    found = query_scalar(
        year,
        "SELECT string_agg(indexdef, ' | ' ORDER BY indexname) FROM pg_indexes"
        " WHERE indexname IN ('ix_payment_asks_due_at', 'ix_payment_asks_payment_id')",
    )
    assert found == (
        "CREATE INDEX ix_payment_asks_due_at ON public.payment_asks"
        " USING btree (due_at, id) WHERE (ended_at IS NULL)"
        " | CREATE UNIQUE INDEX ix_payment_asks_payment_id ON public.payment_asks"
        " USING btree (payment_id, kind) WHERE (ended_at IS NULL)"
    )


# -- the plans and the rows ---------------------------------------------------------

DUE_INVOICES: Final = {"now": BASE_EXP + N - 2 * LIVE + LIVE, "n": BATCH}
"""Due: the open invoices ``N`` - 19 .. ``N`` - 10 (exp at or before now)."""


def _due(
    available: Sequence[str], after: tuple[datetime, uuid.UUID] = START
) -> dict[str, object]:
    return {
        "before": FAR,
        "available": list(available),
        "after_at": after[0],
        "after_id": after[1],
        "n": BATCH,
    }


async def _run(
    url: str, query: TextClause, params: Mapping[str, object], indexes: bool
) -> tuple[list[str], list[tuple[object, ...]]]:
    """The plan and the rows of ``query`` in one transaction; with
    ``indexes`` false, a transaction that may use no index."""
    engine = make_engine(url)
    try:
        async with engine.begin() as conn:
            if not indexes:
                for setting in ("indexscan", "bitmapscan", "indexonlyscan"):
                    await conn.execute(text(f"SET LOCAL enable_{setting} = off"))
            plan = await conn.execute(text("EXPLAIN " + query.text), dict(params))
            rows = await conn.execute(query, dict(params))
            return [str(line) for (line,) in plan], [tuple(row) for row in rows]
    finally:
        await engine.dispose()


def plan_and_rows(
    url: str, query: TextClause, params: Mapping[str, object], indexes: bool = True
) -> tuple[str, list[tuple[object, ...]]]:
    plan, rows = asyncio.run(_run(url, query, params, indexes))
    return "\n".join(plan), rows


def _cursor(url: str) -> tuple[datetime, uuid.UUID]:
    """The 10th payment of the walk: the cursor in the middle."""
    _, rows = plan_and_rows(url, _DUE_PAYMENTS, _due(["c1", "c2"]))
    at, ident = rows[9][2], rows[9][0]
    assert isinstance(at, datetime) and isinstance(ident, uuid.UUID)
    return at, ident


def test_due_invoices_use_their_index(year: str) -> None:
    plan, rows = plan_and_rows(year, _DUE_INVOICES, DUE_INVOICES)
    assert INVOICES_INDEX in plan, plan
    assert "Seq Scan" not in plan, plan
    assert len(rows) == LIVE


@pytest.mark.parametrize(
    ("available", "cursor", "count"),
    [(["c1", "c2"], False, 20), (["c1"], False, 10), (["c1", "c2"], True, 10)],
)
def test_due_payments_use_their_index(
    year: str, available: list[str], cursor: bool, count: int
) -> None:
    after = _cursor(year) if cursor else START
    plan, rows = plan_and_rows(year, _DUE_PAYMENTS, _due(available, after))
    assert PAYMENTS_INDEX in plan, plan
    assert "Seq Scan" not in plan, plan
    assert "Sort" not in plan, plan  # the index's order is the walk's
    assert len(rows) == count


def _asks(
    available: Sequence[str], after: tuple[datetime, int] = (START[0], 0)
) -> dict[str, object]:
    return {
        "now": FAR,
        "available": list(available),
        "after_at": after[0],
        "after_id": after[1],
        "n": BATCH,
    }


def _ask_cursor(url: str) -> tuple[datetime, int]:
    """The 5th ask of the walk: the cursor in the middle."""
    _, rows = plan_and_rows(url, _DUE_ASKS, _asks(["c1", "c2"]))
    at, ident = rows[4][2], rows[4][3]
    assert isinstance(at, datetime) and isinstance(ident, int)
    return at, ident


def test_the_asks_of_the_year_are_as_planned(year: str) -> None:
    assert (
        query_scalar(
            year,
            "SELECT count(*) || ',' || count(ended_at) FROM payment_asks",
        )
        == "4990,4980"
    )


@pytest.mark.parametrize(
    ("available", "cursor", "count"),
    [(["c1", "c2"], False, 10), (["c1"], False, 5), (["c1", "c2"], True, 5)],
)
def test_due_asks_use_their_index(
    year: str, available: list[str], cursor: bool, count: int
) -> None:
    after = _ask_cursor(year) if cursor else (START[0], 0)
    plan, rows = plan_and_rows(year, _DUE_ASKS, _asks(available, after))
    assert ASKS_INDEX in plan, plan
    assert "Seq Scan on payment_asks" not in plan, plan
    assert len(rows) == count


def test_the_asks_due_use_their_index(year: str) -> None:
    """A count, not a walk: either partial index of the open asks will do
    (the planner takes the smaller); never a pass over the table."""
    plan, rows = plan_and_rows(year, _ASKS_DUE, {"now": FAR})
    assert ASKS_INDEX in plan or "ix_payment_asks_payment_id" in plan, plan
    assert "Seq Scan on payment_asks" not in plan, plan
    assert rows == [("c1", 5), ("c2", 5)]


ORDERS: Final = {
    "connection": "c1",
    "since": datetime(2026, 12, 1, tzinfo=UTC) + (N - 60) * _SECOND,
}
"""The orders of ``c1`` in the minute before the last payment: payments
``N`` - 59 .. ``N``, the even ones -- 30."""


def test_the_orders_of_a_connection_use_their_index(year: str) -> None:
    plan, rows = plan_and_rows(year, _ORDERS, ORDERS)
    assert "ix_payments_connection" in plan, plan
    assert "Seq Scan" not in plan, plan
    assert rows == [(30,)]


def test_stranded_uses_the_index(year: str) -> None:
    """Changed by DM-332: a payment with an ask open is started too -- the
    open asks by their partial index of the open rows, each payment once
    (the ``pending`` ones of ``c2`` have an ask open: still 10), and the
    ``created_at`` of the oldest: payment 4981."""
    plan, rows = plan_and_rows(year, _STRANDED, {"adapters": ["c1"]})
    assert PAYMENTS_INDEX in plan, plan
    assert "ix_payment_asks_payment_id" in plan, plan
    assert "Seq Scan" not in plan, plan
    assert rows == [("c2", 10, datetime(2026, 12, 1, tzinfo=UTC) + 4981 * _SECOND)]


@pytest.mark.parametrize(
    "case",
    [
        "invoices",
        "payments-both",
        "payments-c1",
        "payments-cursor",
        "stranded",
        "asks-both",
        "asks-c1",
        "asks-cursor",
        "asks-due",
        "orders",
    ],
)
def test_the_indexes_change_no_row_of_the_reconciliation(year: str, case: str) -> None:
    """Each query by its index and by a pass over the table: the same rows,
    in the same order, and not none."""
    cases: dict[str, tuple[TextClause, Mapping[str, object]]] = {
        "invoices": (_DUE_INVOICES, DUE_INVOICES),
        "payments-both": (_DUE_PAYMENTS, _due(["c1", "c2"])),
        "payments-c1": (_DUE_PAYMENTS, _due(["c1"])),
        "payments-cursor": (_DUE_PAYMENTS, _due(["c1", "c2"], _cursor(year))),
        "stranded": (_STRANDED, {"adapters": ["c1"]}),
        "asks-both": (_DUE_ASKS, _asks(["c1", "c2"])),
        "asks-c1": (_DUE_ASKS, _asks(["c1"])),
        "asks-cursor": (_DUE_ASKS, _asks(["c1", "c2"], _ask_cursor(year))),
        "asks-due": (_ASKS_DUE, {"now": FAR}),
        "orders": (_ORDERS, ORDERS),
    }
    query, params = cases[case]
    indexed_plan, indexed = plan_and_rows(year, query, params)
    passed_plan, passed = plan_and_rows(year, query, params, indexes=False)
    assert "Index" in indexed_plan, indexed_plan
    assert "Seq Scan" in passed_plan, passed_plan
    assert indexed
    assert indexed == passed
