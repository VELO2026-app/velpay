"""The races of an outcome (DM-260, par0 8): the main race of the line -- the
agent's callback and the reconciliation of one payment -- and the order of
locks of ``settle`` (the invoice, then the payment).

Each race holds a transaction open in the test and runs ``settle`` -- the
code under test -- against it.
"""

import asyncio
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.agents.interface import Verified
from app.database import make_engine
from app.ledger import append_fact, transition
from app.settle import settle
from tests.test_settle import LATER, LIFETIME_S, make, state


def approved(ident: uuid.UUID) -> Verified:
    return Verified(payment_id=ident, result="approved", amount=50_750, currency="EUR")


def test_the_callback_and_the_reconciliation_of_one_payment_are_one_transition(
    migrated_db: str,
) -> None:
    """Both wait on the invoice; the first applies, the second finds the
    outcome there: one transition, one fact."""
    ident = make(migrated_db)

    async def go() -> list[str]:
        engine = make_engine(migrated_db)
        hold = await engine.connect()
        a, b = await engine.connect(), await engine.connect()
        try:
            await hold.execute(text("SELECT 1 FROM invoices FOR UPDATE"))

            async def one(conn: AsyncConnection) -> str:
                found = await settle(
                    conn, ident, approved(ident), "c1", LIFETIME_S, LATER
                )
                await conn.commit()
                return found

            tasks = [asyncio.create_task(one(a)), asyncio.create_task(one(b))]
            await asyncio.sleep(0.5)
            assert not any(task.done() for task in tasks)
            await hold.commit()
            return list(await asyncio.gather(*tasks))
        finally:
            for conn in (hold, a, b):
                await conn.close()
            await engine.dispose()

    assert sorted(asyncio.run(go())) == ["applied", "kept"]
    found = state(migrated_db)
    assert found["journal"] == ["payment:pending>approved", "invoice:open>paid"]
    assert [f[0] for f in found["facts"]] == ["invoice.paid"]  # type: ignore[attr-defined]


def test_a_writer_in_the_order_of_locks_and_settle_do_not_deadlock(
    migrated_db: str,
) -> None:
    """B holds the invoice and then takes the payment -- the order of
    app/models.py; ``settle`` waits on the invoice. A ``settle`` that took the
    payment first would hold what B needs while waiting for what B holds."""
    ident = make(migrated_db)

    async def go() -> str:
        engine = make_engine(migrated_db)
        b = await engine.connect()
        a = await engine.connect()
        try:
            await b.execute(text("SET lock_timeout = '10s'"))
            await b.execute(text("SELECT 1 FROM invoices FOR UPDATE"))
            task = asyncio.create_task(
                settle(a, ident, approved(ident), "c1", LIFETIME_S, LATER)
            )
            await asyncio.sleep(0.5)
            assert not task.done()
            await b.execute(
                text("SELECT 1 FROM payments WHERE id = :id FOR UPDATE"), {"id": ident}
            )
            await b.commit()
            found = await task
            await a.commit()
            return found
        finally:
            await a.close()
            await b.close()
            await engine.dispose()

    assert asyncio.run(go()) == "applied"


def test_the_term_of_the_invoice_then_the_payment_is_a_late_payment(
    migrated_db: str,
) -> None:
    """The invoice expires first (its own transaction, the invoice held);
    the approval then finds it expired: ``expired -> paid``, ``invoice.paid``."""
    ident = make(migrated_db)

    async def go() -> None:
        engine = make_engine(migrated_db)
        try:
            async with engine.begin() as conn:
                invoice_id, key = (
                    await conn.execute(text("SELECT id, key FROM invoices FOR UPDATE"))
                ).one()
                await transition(
                    conn, "invoice", invoice_id, invoice_id, "open", "expired", LATER
                )
                await append_fact(conn, "invoice.expired", key, {}, LATER)
            async with engine.begin() as conn:
                assert (
                    await settle(conn, ident, approved(ident), "c1", LIFETIME_S, LATER)
                    == "applied"
                )
        finally:
            await engine.dispose()

    asyncio.run(go())
    found = state(migrated_db)
    assert found["invoice"] == "paid"
    assert [f[0] for f in found["facts"]] == ["invoice.expired", "invoice.paid"]  # type: ignore[attr-defined]
