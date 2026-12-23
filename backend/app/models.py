"""The model of money: invoices, payments, the journal of statuses, the facts
and the feed's cursor (DM-256).

The rules of money live in the database (migration 0002), not only here:
CHECK on every amount, currency, key and status; UNIQUE on the invoice's key;
triggers that keep the journal append-only, the money fields of a written row
unchanged, every status change journaled and the feed's counters monotonic.
This module declares the tables as the migration makes them (the target of
``alembic`` and of the test that compares the two), the statuses, the one
table of allowed transitions and the order of locks.

ORDER OF LOCKS -- one for every path that writes money (par0 8); a writer
takes, in its own transaction, only what it needs, and always in this order:

    1. the invoice   -- SELECT ... FOR UPDATE (from a payment: through its
                        invoice_id, before the payment itself);
    2. the orders    -- ``pg_advisory_xact_lock`` of a connection's new
                        orders (DM-315): only the first transaction of an
                        attempt, the invoice held, right before the payment
                        is written; held to its end;
    3. the payment   -- SELECT ... FOR UPDATE; the agent's id of its order
                        (``agent_order``, DM-369) is written once under it,
                        by the second transaction of an attempt, or by the
                        reconciliation after a creation repeated (DM-370);
    4. the action    -- INSERT only (``payment_actions``, DM-281): the
                        second transaction of an attempt, the payment held;
    5. the asks      -- INSERT and the one UPDATE that ends a row
                        (``payment_asks``, DM-319): only under the lock of
                        their payment;
    6. the journal   -- INSERT only; its foreign keys take KEY SHARE on the
                        rows already held;
    7. the feed      -- UPDATE feed ... RETURNING (a fact's number), last.

Reading and acknowledging the feed take the feed alone. Publishing the
profile (DM-259) takes the row ``published`` and then the feed:

    published -> feed

-- no path holds an invoice and ``published``, so the two orders never meet.
A path that takes the feed and then an invoice can deadlock with one that
follows the order (tests/test_money_races.py builds it); so can a
publication that takes the feed before ``published``
(tests/test_profile_races.py).

The writers of each table and the card that writes them: the acceptance of
an invoice from the page (DM-257), the payment at the agent (DM-257/258), the
agent's callback and the reconciliation (DM-260), the action of an attempt
(DM-281: the payment at the agent, insert only), the asks of a payment at
an unpaid end (DM-319: the agent's callback opens one, the function of every
outcome -- callback, reconciliation, the page's own failure -- opens the
control one and ends them), the feed's reading and
acknowledgement and the facts of the profile (DM-259; ``published`` is the
publisher's alone), the deletion by the term of keeping (its own card), the
migrations.

Facts are numbered by the one row of ``feed``: a writer runs
``UPDATE feed SET last_seq = last_seq + 1 RETURNING last_seq`` and inserts its
fact with that number in the same transaction (a trigger refuses any other
number). The row stays locked until the writer commits or rolls back, so the
numbers go without a gap and commit in their order: a reader never sees a
fact while a smaller number is still to come (contract 4.3-4.5).
"""

import uuid
from datetime import datetime
from typing import Final, Literal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

THREE_YEARS_S: Final = 94_694_400
"""Three years in seconds: 1096 days, the longest three calendar years. The
bound of an invoice's ``exp`` after its ``iat`` (contract 2.2) and the term of
keeping (TZ 15.2); the migration writes the same number in its CHECK and its
triggers."""

BIGINT_MAX: Final = 2**63 - 1
"""The largest number a ``bigint`` column holds: the bound of an amount
(``app.pricing``, ``app.invoices``) and of a number of the feed (``app.feed``)."""

INVOICE_STATUSES: Final = ("open", "paid", "expired", "refused")
PAYMENT_STATUSES: Final = (
    "created",
    "pending",
    "approved",
    "declined",
    "cancelled",
    "expired",
    "failed",
)
FACT_TYPES: Final = (
    "invoice.paid",
    "invoice.overpaid",
    "invoice.attempt_failed",
    "invoice.expired",
    "invoice.refused",
    "profile.changed",
)
"""The types of contract 5.2; the kind is the part before the dot."""

Entity = Literal["invoice", "payment"]

UNPAID: Final = ("declined", "cancelled", "expired", "failed")
"""The unpaid ends of a payment: none is final -- each may still become
``approved`` (below), but only as ``app.settle`` allows: by the agent's
answer asked after the end was written (DM-288)."""

TRANSITIONS: Final[dict[Entity, frozenset[tuple[str | None, str]]]] = {
    "invoice": frozenset(
        {
            (None, "open"),
            (None, "refused"),  # registered with a refusal (bad_currency, no_method)
            ("open", "paid"),
            ("open", "expired"),
            ("expired", "paid"),  # a late payment is paid, always (TZ 9.6)
            ("refused", "open"),  # no_method again: the channels came back (DM-257)
        }
    ),
    "payment": frozenset(
        {
            (None, "created"),
            ("created", "pending"),
            ("created", "failed"),
            *(("pending", status) for status in ("approved", *UNPAID)),
            # Money the agent took is never lost: approved after any unpaid
            # end -- taken only from the agent's status asked after that end
            # was written, never from an older message (DM-288, app.settle).
            *((status, "approved") for status in UNPAID),
        }
    ),
}
"""The one table of the allowed transitions; ``None`` -- the row's creation.
A second success of an invoice changes no status: it is the fact
``invoice.overpaid``. Nothing leaves ``approved``: a refund is a socket."""


def allowed(entity: Entity, before: str | None, after: str) -> bool:
    """Whether ``before -> after`` is a transition of ``entity``."""
    return (before, after) in TRANSITIONS[entity]


class Base(DeclarativeBase):
    """Base of every ORM model; its metadata is the target of migrations."""

    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
        }
    )


class Invoice(Base):
    """A registered invoice: the fields of contract 2.2, its status."""

    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("key"),
        # The reconciliation's open invoices by exp (migration 0005, DM-279).
        Index(None, "exp", postgresql_where=text("status = 'open'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True)
    key: Mapped[str] = mapped_column(Text)
    v: Mapped[int] = mapped_column(SmallInteger)
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(Text)
    lang: Mapped[str] = mapped_column(Text)
    iat: Mapped[int] = mapped_column(BigInteger)
    exp: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text)
    status_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Payment(Base):
    """An attempt to pay an invoice through a channel. Its ``id`` is the
    order's reference at the agent (TZ 5.6). The channel and the connection
    are identifiers of the configuration, which is not in the database; the
    amount charged, the fee and the currency are those of the attempt.
    ``agent_order`` -- the agent's own id of the order, if it has one: opaque,
    written once with its answer to the creation (DM-369), or by the
    reconciliation when that answer was lost (DM-370). ``request`` -- the
    fields of the request to the agent that come from the configuration and
    the Brand (``app.ledger.Asked``), as they were at the attempt: a creation
    repeated is the same request (DM-370); nothing of a person, no secret."""

    __tablename__ = "payments"
    __table_args__ = (
        Index(None, "invoice_id"),
        # The reconciliation's unfinished payments in the order of its walk
        # (migration 0005, DM-279).
        Index(
            None,
            "status_changed_at",
            "id",
            postgresql_where=text("status IN ('created', 'pending')"),
        ),
        # The new orders of a connection in the last minute (migration 0007,
        # DM-315).
        Index(None, "connection", "created_at"),
        # One order of an agent is one payment (migration 0008, DM-369).
        Index(
            "uq_payments_agent_order",
            "connection",
            "agent_order",
            unique=True,
            postgresql_where=text("agent_order IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True)
    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID, ForeignKey("invoices.id"))
    channel: Mapped[str] = mapped_column(Text)
    connection: Mapped[str] = mapped_column(Text)
    charge: Mapped[int] = mapped_column(BigInteger)
    fee: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    status_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    agent_order: Mapped[str | None] = mapped_column(Text)
    request: Mapped[dict[str, object] | None] = mapped_column(JSONB)


class StatusLog(Base):
    """The journal of statuses: one row per change of an invoice's or a
    payment's status, written in the same transaction; append-only."""

    __tablename__ = "status_log"
    __table_args__ = (Index(None, "invoice_id"), Index(None, "payment_id"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID, ForeignKey("invoices.id"))
    payment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID, ForeignKey("payments.id")
    )
    entity: Mapped[str] = mapped_column(Text)
    from_status: Mapped[str | None] = mapped_column(Text)
    to_status: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PaymentAction(Base):
    """What the page was told to do for an attempt the agent took, and until
    when the order lives at the agent (DM-281, migration 0004): insert only;
    a choice of the same channel while it lives answers with it."""

    __tablename__ = "payment_actions"
    __table_args__ = (Index(None, "invoice_id"),)

    payment_id: Mapped[uuid.UUID] = mapped_column(
        UUID, ForeignKey("payments.id"), primary_key=True
    )
    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID, ForeignKey("invoices.id"))
    kind: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    params: Mapped[dict[str, object]] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


ASK_KINDS: Final = ("callback", "control")
"""``callback`` -- a signed success over an unpaid end not confirmed at once;
``control`` -- one more question after every unpaid end (DM-319)."""
ASK_ENDS: Final = ("approved", "unpaid", "unknown")
"""How an ask ended: by the agent's status asked after it was opened."""


class PaymentAsk(Base):
    """A payment at an unpaid end that velpay must still ask the agent of,
    and from when (DM-319, migration 0006): ends once, by an answer the
    agent gave after it was opened; never deleted before the term."""

    __tablename__ = "payment_asks"
    __table_args__ = (
        Index(
            None,
            "payment_id",
            "kind",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
        # The reconciliation's open asks in the order of its walk.
        Index(None, "due_at", "id", postgresql_where=text("ended_at IS NULL")),
        Index(None, "invoice_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    payment_id: Mapped[uuid.UUID] = mapped_column(UUID, ForeignKey("payments.id"))
    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID, ForeignKey("invoices.id"))
    kind: Mapped[str] = mapped_column(Text)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_by: Mapped[str | None] = mapped_column(Text)


class Fact(Base):
    """A fact for the instance (contract 5): kept until acknowledged and
    then until the term of keeping."""

    __tablename__ = "facts"
    __table_args__ = (UniqueConstraint("seq"), Index(None, "key"))

    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(Text)
    type: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    key: Mapped[str | None] = mapped_column(Text, ForeignKey("invoices.key"))
    data: Mapped[dict[str, object]] = mapped_column(JSONB)


class Feed(Base):
    """The feed's one row: the last number given, the last number issued to
    the instance and the last it acknowledged (contract 4.3-4.4)."""

    __tablename__ = "feed"

    id: Mapped[bool] = mapped_column(Boolean, primary_key=True)
    last_seq: Mapped[int] = mapped_column(BigInteger)
    issued_up_to: Mapped[int] = mapped_column(BigInteger)
    acked_up_to: Mapped[int] = mapped_column(BigInteger)


class Published(Base):
    """The one row of what the instance was last told of its profile: the
    sha256 of the body of the last ``profile.changed``, ``None`` before the
    first (migration 0003, DM-259)."""

    __tablename__ = "published"

    id: Mapped[bool] = mapped_column(Boolean, primary_key=True)
    body_hash: Mapped[str | None] = mapped_column(Text)
