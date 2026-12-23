"""The model of money as the database holds it (DM-256): its columns, the
CHECK and UNIQUE of money, the append-only journal, the money fields that
never change, the journal row of every status, the form of the facts, the
feed's counters, the term of keeping, and the one table of transitions.

Every rule is measured in the schema, on a database at the head; each refusal
is checked by the database's own message, and paired with a row that passes.
"""

import asyncio
import itertools
from datetime import datetime

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from app.database import make_engine
from app.models import (
    FACT_TYPES,
    INVOICE_STATUSES,
    PAYMENT_STATUSES,
    THREE_YEARS_S,
    TRANSITIONS,
    Base,
    allowed,
)
from tests.money import (
    AT,
    IAT,
    PROFILE_DATA,
    fact,
    feed,
    ident,
    invoice,
    log,
    move,
    payment,
    refused,
    run,
    scalar,
)


def _moment(value: object) -> datetime:
    assert isinstance(value, datetime)
    return value


# -- the columns ----------------------------------------------------------------

# Every column of every table, written out: a column added without a line here
# fails -- no field about a person comes in unnoticed (TZ 3.4, 13.11).
COLUMNS = {
    "alembic_version": ["version_num"],
    "facts": ["id", "seq", "kind", "type", "at", "key", "data"],
    "feed": ["id", "last_seq", "issued_up_to", "acked_up_to"],
    "invoices": [
        "id",
        "key",
        "v",
        "amount",
        "currency",
        "lang",
        "iat",
        "exp",
        "status",
        "status_changed_at",
        "created_at",
    ],
    "payments": [
        "id",
        "invoice_id",
        "channel",
        "connection",
        "charge",
        "fee",
        "currency",
        "status",
        "status_changed_at",
        "created_at",
        "agent_order",  # DM-369: the agent's own id of the order, opaque
        "request",  # DM-370: what the agent was asked, to ask it again
    ],
    "payment_actions": [  # DM-281: what the page was told, insert only
        "payment_id",
        "invoice_id",
        "kind",
        "url",
        "params",
        "expires_at",
        "created_at",
    ],
    "payment_asks": [  # DM-319: the asks of a payment at an unpaid end
        "id",
        "payment_id",
        "invoice_id",
        "kind",
        "due_at",
        "created_at",
        "ended_at",
        "ended_by",
    ],
    "published": ["id", "body_hash"],  # DM-259: the hash of the last profile told
    "status_log": [
        "id",
        "invoice_id",
        "payment_id",
        "entity",
        "from_status",
        "to_status",
        "at",
    ],
}

MONEY_TYPES = {
    ("invoices", "amount"): "bigint",
    ("payments", "charge"): "bigint",
    ("payments", "fee"): "bigint",
    ("facts", "seq"): "bigint",
    ("invoices", "iat"): "bigint",
    ("invoices", "exp"): "bigint",
}


def test_every_column_is_listed_and_none_is_about_a_person(migrated_db: str) -> None:
    rows = scalar(
        migrated_db,
        "SELECT json_object_agg(table_name, cols) FROM (SELECT table_name,"
        " json_agg(column_name::text ORDER BY ordinal_position) AS cols FROM"
        " information_schema.columns WHERE table_schema = 'public' GROUP BY"
        " table_name) t",
    )
    assert rows == COLUMNS


def test_amounts_are_whole_numbers_in_the_schema(migrated_db: str) -> None:
    """No float or numeric for money: whole minor units (par0 3)."""
    for (table, column), expected in MONEY_TYPES.items():
        found = scalar(
            migrated_db,
            "SELECT data_type FROM information_schema.columns WHERE table_schema ="
            " 'public' AND table_name = :t AND column_name = :c",
            {"t": table, "c": column},
        )
        assert found == expected, (table, column)


def test_the_models_are_the_schema_of_the_migrations(migrated_db: str) -> None:
    """The tables, columns, types, keys and indexes of app/models.py are those
    the migrations make (CHECK and triggers are measured by the tests here)."""

    async def diff() -> list[object]:
        engine = make_engine(migrated_db)
        try:
            async with engine.connect() as conn:
                return await conn.run_sync(
                    lambda sync: list(
                        compare_metadata(
                            MigrationContext.configure(sync), Base.metadata
                        )
                    )
                )
        finally:
            await engine.dispose()

    assert asyncio.run(diff()) == []


# -- invoices -------------------------------------------------------------------


def test_an_invoice_with_its_journal_row_is_written(migrated_db: str) -> None:
    """Pair of every refusal of an invoice below."""
    run(migrated_db, *invoice(ident()))
    assert scalar(migrated_db, "SELECT count(*) FROM invoices") == 1


@pytest.mark.parametrize(
    ("field", "value", "constraint"),
    [
        ("amount", 0, "ck_invoices_amount"),
        ("amount", -1, "ck_invoices_amount"),
        ("currency", "xts", "ck_invoices_currency"),
        ("currency", "XT", "ck_invoices_currency"),
        ("currency", "XTSS", "ck_invoices_currency"),
        ("lang", "english-language-tag", "ck_invoices_lang"),
        ("lang", "e", "ck_invoices_lang"),
        ("v", 2, "ck_invoices_v"),
        ("iat", -2, "ck_invoices_iat"),
        ("exp", IAT, "ck_invoices_exp"),
        ("exp", IAT + 94_694_401, "ck_invoices_exp"),
        ("key", "", "ck_invoices_key"),
        ("key", "a" * 65, "ck_invoices_key"),
        ("key", "a b", "ck_invoices_key"),
        ("key", "ключ", "ck_invoices_key"),
    ],
)
def test_an_invoice_out_of_contract_2_2_is_refused(
    migrated_db: str, field: str, value: object, constraint: str
) -> None:
    fields: dict[str, object] = {field: value}
    if field == "iat":  # an exp that is right for this iat: one rule broken
        fields["exp"] = -1
    problem = refused(migrated_db, *invoice(ident(), **fields))  # type: ignore[arg-type]
    assert constraint in problem


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("amount", 1),
        ("amount", 9_223_372_036_854_775_807),
        ("key", "A" * 64),
        ("key", "a-B_9"),
        ("lang", "uk"),
        ("lang", "zh-Hant-TW"),
        ("exp", IAT + 1),
        ("exp", IAT + 94_694_400),
    ],
)
def test_an_invoice_at_the_edge_of_contract_2_2_is_written(
    migrated_db: str, field: str, value: object
) -> None:
    run(migrated_db, *invoice(ident(), **{field: value}))  # type: ignore[arg-type]


def test_three_years_is_the_number_the_schema_bounds_exp_by() -> None:
    """One constant: 1096 days, written out here (par0 9)."""
    assert THREE_YEARS_S == 94_694_400


def test_one_key_is_one_invoice(migrated_db: str) -> None:
    """Contract 2.5: a second invoice of a key is refused by the database;
    the writer's repeat (ON CONFLICT DO NOTHING) leaves one row."""
    run(migrated_db, *invoice(ident(), "k-1"))
    assert "uq_invoices_key" in refused(migrated_db, *invoice(ident(), "k-1"))
    run(
        migrated_db,
        (
            "INSERT INTO invoices (id, key, v, amount, currency, lang, iat, exp,"
            " status, status_changed_at, created_at) VALUES (:id, 'k-1', 1, 50000,"
            " 'EUR', 'en', :iat, :exp, 'open', :at, :at) ON CONFLICT (key) DO NOTHING",
            {"id": ident(), "iat": IAT, "exp": IAT + 86_400, "at": AT},
        ),
    )
    assert scalar(migrated_db, "SELECT count(*) FROM invoices") == 1


# -- payments -------------------------------------------------------------------


def _with_invoice(url: str) -> str:
    invoice_id = ident()
    run(url, *invoice(invoice_id))
    return invoice_id


@pytest.mark.parametrize(
    ("field", "value", "constraint"),
    [
        ("charge", 0, "ck_payments_charge"),
        ("fee", -1, "ck_payments_fee"),
        ("currency", "xts", "ck_payments_currency"),
        ("channel", "Card", "ck_payments_channel"),
        ("connection", "", "ck_payments_connection"),
    ],
)
def test_a_payment_out_of_form_is_refused(
    migrated_db: str, field: str, value: object, constraint: str
) -> None:
    invoice_id = _with_invoice(migrated_db)
    problem = refused(migrated_db, *payment(ident(), invoice_id, **{field: value}))  # type: ignore[arg-type]
    assert constraint in problem


def test_payments_of_one_invoice_and_their_reference(migrated_db: str) -> None:
    """Many attempts per invoice, two of them approved (the race of two tabs:
    invoice.overpaid); the payment's id -- the order's reference at the agent
    -- is never written twice."""
    invoice_id = _with_invoice(migrated_db)
    first, second = ident(), ident()
    run(migrated_db, *payment(first, invoice_id, fee=0))
    run(migrated_db, *payment(second, invoice_id, fee=250, charge=50_250))
    for each in (first, second):
        run(migrated_db, *move("payments", each, invoice_id, "created", "pending", AT))
        run(
            migrated_db,
            *move(
                "payments",
                each,
                invoice_id,
                "pending",
                "approved",
                "2026-12-08T10:05:00Z",
            ),
        )
    assert (
        scalar(migrated_db, "SELECT count(*) FROM payments WHERE status = 'approved'")
        == 2
    )
    assert "pk_payments" in refused(migrated_db, *payment(first, invoice_id))


def test_a_payment_names_an_invoice_that_is(migrated_db: str) -> None:
    assert "fk_payments_invoice_id" in refused(migrated_db, *payment(ident(), ident()))


# -- the money fields never change ------------------------------------------------


@pytest.mark.parametrize(
    "assignment",
    [
        "amount = 1",
        "key = 'k-2'",
        "currency = 'XXX'",
        "exp = exp - 1",
        "lang = 'uk'",
        "created_at = now()",
    ],
)
def test_an_invoice_s_money_fields_never_change(
    migrated_db: str, assignment: str
) -> None:
    invoice_id = _with_invoice(migrated_db)
    problem = refused(
        migrated_db,
        (f"UPDATE invoices SET {assignment} WHERE id = :id", {"id": invoice_id}),  # noqa: S608
    )
    assert "UPDATE of invoices may change its status only" in problem


@pytest.mark.parametrize(
    "assignment",
    [
        "charge = 1",
        "fee = 1",
        "channel = 'qr'",
        "connection = 'c2'",
        "invoice_id = invoice_id",
    ],
)
def test_a_payment_s_money_fields_never_change(
    migrated_db: str, assignment: str
) -> None:
    """Even an assignment to the same value is let through only for status;
    ``invoice_id = invoice_id`` changes nothing and passes -- the pair."""
    invoice_id = _with_invoice(migrated_db)
    payment_id = ident()
    run(migrated_db, *payment(payment_id, invoice_id))
    statement = (f"UPDATE payments SET {assignment} WHERE id = :id", {"id": payment_id})  # noqa: S608
    if assignment == "invoice_id = invoice_id":
        run(migrated_db, statement)
    else:
        assert "UPDATE of payments may change its status only" in refused(
            migrated_db, statement
        )


# -- every status has its journal row ------------------------------------------------


def test_an_invoice_without_its_journal_row_is_refused_at_commit(
    migrated_db: str,
) -> None:
    problem = refused(migrated_db, *invoice(ident(), journal=False))
    assert "no journal row for invoice (new) -> open" in problem
    assert scalar(migrated_db, "SELECT count(*) FROM invoices") == 0


def test_a_payment_without_its_journal_row_is_refused_at_commit(
    migrated_db: str,
) -> None:
    invoice_id = _with_invoice(migrated_db)
    problem = refused(migrated_db, *payment(ident(), invoice_id, journal=False))
    assert "no journal row for payment (new) -> created" in problem


def test_a_transition_without_its_journal_row_is_refused(migrated_db: str) -> None:
    """The mandatory mutation of par0 9 -- a transition with its journal row
    left out -- is refused by the database, whatever path writes it."""
    invoice_id = _with_invoice(migrated_db)
    problem = refused(
        migrated_db,
        (
            "UPDATE invoices SET status = 'paid', status_changed_at = :at"
            " WHERE id = :id",
            {"at": "2026-12-08T11:00:00Z", "id": invoice_id},
        ),
    )
    assert "no journal row for invoice open -> paid" in problem
    run(
        migrated_db,
        *move(
            "invoices", invoice_id, invoice_id, "open", "paid", "2026-12-08T11:00:00Z"
        ),
    )
    assert scalar(migrated_db, "SELECT count(*) FROM status_log") == 2


@pytest.mark.parametrize(
    ("before", "after", "at"),
    [
        ("expired", "paid", "2026-12-08T11:00:00Z"),  # another from
        ("open", "expired", "2026-12-08T11:00:00Z"),  # another to
        ("open", "paid", "2026-12-08T11:00:01Z"),  # another moment
    ],
)
def test_the_journal_row_must_be_this_transition(
    migrated_db: str, before: str, after: str, at: str
) -> None:
    invoice_id = _with_invoice(migrated_db)
    problem = refused(
        migrated_db,
        (
            "UPDATE invoices SET status = 'paid', status_changed_at = :at"
            " WHERE id = :id",
            {"at": "2026-12-08T11:00:00Z", "id": invoice_id},
        ),
        log(invoice_id, None, "invoice", before, after, at),
    )
    assert "no journal row for invoice open -> paid" in problem


def test_the_moment_of_a_status_does_not_move_without_a_journal_row(
    migrated_db: str,
) -> None:
    """The term of keeping runs from ``status_changed_at``: it is not moved
    alone."""
    invoice_id = _with_invoice(migrated_db)
    problem = refused(
        migrated_db,
        (
            "UPDATE invoices SET status_changed_at = :at WHERE id = :id",
            {"at": "2026-12-09T10:00:00Z", "id": invoice_id},
        ),
    )
    assert "no journal row for invoice open -> open" in problem


# -- the journal is append-only --------------------------------------------------------


def test_the_journal_takes_no_update_and_no_truncate(migrated_db: str) -> None:
    _with_invoice(migrated_db)
    assert "UPDATE of status_log is refused" in refused(
        migrated_db, ("UPDATE status_log SET to_status = 'paid'", {})
    )
    assert "TRUNCATE of status_log is refused" in refused(
        migrated_db, ("TRUNCATE status_log", {})
    )
    assert scalar(migrated_db, "SELECT to_status FROM status_log") == "open"


def _kept(url: str, days_ago: int) -> str:
    """An invoice with a payment, both last changed ``days_ago`` days ago, a
    fact of it acknowledged; its id."""
    at = scalar(url, "SELECT now() - make_interval(days => :d)", {"d": days_ago})
    invoice_id, payment_id = ident(), ident()
    run(
        url,
        *invoice(invoice_id, f"k-{days_ago}", at=_moment(at), status="expired"),
        *payment(payment_id, invoice_id, at=_moment(at), status="failed"),
        *fact("invoice.expired", f"k-{days_ago}", {}, at=_moment(at)),
        (
            "UPDATE feed SET issued_up_to = last_seq, acked_up_to = last_seq",
            {},
        ),
    )
    return invoice_id


DELETE_ALL = (
    (
        "DELETE FROM facts WHERE key = (SELECT key FROM invoices WHERE id = :id)",
        "facts",
    ),
    ("DELETE FROM status_log WHERE invoice_id = :id", "status_log"),
    ("DELETE FROM payments WHERE invoice_id = :id", "payments"),
    ("DELETE FROM invoices WHERE id = :id", "invoices"),
)


@pytest.mark.parametrize(("statement", "table"), DELETE_ALL)
def test_nothing_of_an_invoice_is_deleted_before_the_term(
    migrated_db: str, statement: str, table: str
) -> None:
    """1095 days after the last change: still kept (TZ 15.2)."""
    invoice_id = _kept(migrated_db, 1095)
    problem = refused(migrated_db, (statement, {"id": invoice_id}))
    assert f"DELETE of {table} before the term of keeping" in problem


def test_an_invoice_and_all_its_rows_go_after_the_term(migrated_db: str) -> None:
    """1097 days after the last change: the deletion, in the order of the
    foreign keys, passes. The deletion itself is a card of its own."""
    invoice_id = _kept(migrated_db, 1097)
    run(migrated_db, *((statement, {"id": invoice_id}) for statement, _ in DELETE_ALL))
    for table in ("facts", "status_log", "payments", "invoices"):
        assert scalar(migrated_db, f"SELECT count(*) FROM {table}") == 0  # noqa: S608


def test_the_term_runs_from_the_latest_change_of_the_invoice_or_its_payments(
    migrated_db: str,
) -> None:
    """An old invoice with a payment changed yesterday is kept."""
    invoice_id = _kept(migrated_db, 1097)
    payment_id = scalar(
        migrated_db,
        "SELECT id::text FROM payments WHERE invoice_id = :id",
        {"id": invoice_id},
    )
    yesterday = scalar(migrated_db, "SELECT now() - interval '1 day'")
    run(
        migrated_db,
        *move(
            "payments",
            str(payment_id),
            invoice_id,
            "failed",
            "approved",
            _moment(yesterday),
        ),
    )
    problem = refused(
        migrated_db, ("DELETE FROM invoices WHERE id = :id", {"id": invoice_id})
    )
    assert "DELETE of invoices before the term of keeping" in problem


# -- facts --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("type_", "data"),
    [
        ("invoice.paid", {"amount": 50000, "currency": "EUR"}),
        ("invoice.overpaid", {"amount": 50000, "currency": "EUR", "payment": "p-1"}),
        ("invoice.attempt_failed", {"code": "declined"}),
        ("invoice.expired", {}),
        ("invoice.refused", {"code": "no_method"}),
    ],
)
def test_each_type_of_an_invoice_s_fact_is_written(
    migrated_db: str, type_: str, data: dict[str, object]
) -> None:
    _with_invoice(migrated_db)
    run(migrated_db, *fact(type_, "k-1", data))
    assert scalar(migrated_db, "SELECT type FROM facts") == type_


def test_the_fact_of_the_profile_is_written_without_a_key(migrated_db: str) -> None:
    run(migrated_db, *fact("profile.changed", None, PROFILE_DATA))
    assert scalar(migrated_db, "SELECT seq FROM facts") == 1


def test_the_types_of_the_schema_are_those_of_the_model() -> None:
    assert FACT_TYPES == (
        "invoice.paid",
        "invoice.overpaid",
        "invoice.attempt_failed",
        "invoice.expired",
        "invoice.refused",
        "profile.changed",
    )


@pytest.mark.parametrize(
    ("type_", "data"),
    [
        ("invoice.paid", {"amount": 50000}),
        ("invoice.paid", {"amount": 50000, "currency": "EUR", "email": "a@b.c"}),
        ("invoice.paid", {"amount": 50000, "currency": "EUR", "fee": 250}),
        ("invoice.paid", {"amount": "50000", "currency": "EUR"}),
        ("invoice.paid", {"amount": 0, "currency": "EUR"}),
        ("invoice.paid", {"amount": 500.5, "currency": "EUR"}),
        ("invoice.paid", {"amount": 50000, "currency": "xts"}),
        ("invoice.overpaid", {"amount": 50000, "currency": "EUR"}),
        ("invoice.attempt_failed", {}),
        ("invoice.attempt_failed", {"code": "declined", "phone": "+1"}),
        ("invoice.refused", {"code": 1}),
        ("invoice.expired", {"code": "x"}),
        ("invoice.paid", []),
    ],
)
def test_a_fact_s_data_holds_exactly_the_keys_of_its_type(
    migrated_db: str, type_: str, data: object
) -> None:
    """Contract 5.1, 5.4: the keys a type must have, and nothing else -- no
    fee, no field of a person."""
    _with_invoice(migrated_db)
    assert "ck_facts_data" in refused(migrated_db, *fact(type_, "k-1", data))


def test_the_profile_s_fact_holds_its_keys_only(migrated_db: str) -> None:
    assert "ck_facts_data" in refused(
        migrated_db, *fact("profile.changed", None, {**PROFILE_DATA, "email": "x"})
    )


@pytest.mark.parametrize(
    ("type_", "key", "kind", "constraint"),
    [
        ("invoice.expired", None, None, "ck_facts_key"),
        ("profile.changed", "k-1", None, "ck_facts_key"),
        ("profile.changed", "k-1", "invoice", "ck_facts_type"),
        ("invoice.unknown", "k-1", None, "ck_facts_"),
        ("invoice.expired", "k-9", None, "fk_facts_key"),
    ],
)
def test_a_fact_s_kind_type_and_key_agree(
    migrated_db: str, type_: str, key: str | None, kind: str | None, constraint: str
) -> None:
    _with_invoice(migrated_db)
    data: object = PROFILE_DATA if type_ == "profile.changed" else {}
    problem = refused(migrated_db, *fact(type_, key, data, kind=kind))
    assert constraint in problem
    if type_ == "invoice.unknown":  # no data form and no type: either refuses
        assert "ck_facts_data" in problem or "ck_facts_type" in problem


@pytest.mark.parametrize("seq", [0, 2, 1_000])
def test_a_fact_is_numbered_by_the_feed_only(migrated_db: str, seq: int) -> None:
    """The number is the feed's ``last_seq`` of the same transaction: 1 here."""
    problem = refused(
        migrated_db, *fact("profile.changed", None, PROFILE_DATA, seq=seq)
    )
    assert "a fact is numbered by UPDATE feed" in problem or "ck_facts_seq" in problem
    run(migrated_db, *fact("profile.changed", None, PROFILE_DATA, seq=1))


def test_a_fact_never_changes(migrated_db: str) -> None:
    run(migrated_db, *fact("profile.changed", None, PROFILE_DATA))
    assert "UPDATE of facts is refused" in refused(
        migrated_db, ("UPDATE facts SET at = now()", {})
    )
    assert "TRUNCATE of facts is refused" in refused(
        migrated_db, ("TRUNCATE facts", {})
    )


def test_an_unacknowledged_fact_is_never_deleted(migrated_db: str) -> None:
    """Contract 9.2 -- even long after the term."""
    old = scalar(migrated_db, "SELECT now() - interval '1200 days'")
    run(migrated_db, *fact("profile.changed", None, PROFILE_DATA, at=_moment(old)))
    run(migrated_db, ("UPDATE feed SET issued_up_to = 1", {}))
    assert "DELETE of an unacknowledged fact" in refused(
        migrated_db, ("DELETE FROM facts", {})
    )
    run(migrated_db, ("UPDATE feed SET acked_up_to = 1", {}))
    run(migrated_db, ("DELETE FROM facts", {}))
    assert scalar(migrated_db, "SELECT count(*) FROM facts") == 0


def test_an_acknowledged_fact_of_the_profile_is_kept_for_the_term(
    migrated_db: str,
) -> None:
    near = scalar(migrated_db, "SELECT now() - interval '1095 days'")
    run(migrated_db, *fact("profile.changed", None, PROFILE_DATA, at=_moment(near)))
    run(migrated_db, ("UPDATE feed SET issued_up_to = 1, acked_up_to = 1", {}))
    assert "DELETE of facts before the term of keeping" in refused(
        migrated_db, ("DELETE FROM facts", {})
    )


# -- the feed -----------------------------------------------------------------------


def test_the_feed_starts_at_zero(migrated_db: str) -> None:
    assert feed(migrated_db) == (0, 0, 0)


@pytest.mark.parametrize(
    "assignment",
    [
        "acked_up_to = 1",  # acknowledged beyond what was issued
        "issued_up_to = 1",  # issued beyond what was written
        "acked_up_to = -1",
    ],
)
def test_the_feed_never_acknowledges_what_was_not_issued(
    migrated_db: str, assignment: str
) -> None:
    """Contract 4.3: a number not issued yet is refused -- by the schema."""
    problem = refused(migrated_db, (f"UPDATE feed SET {assignment}", {}))  # noqa: S608
    assert "ck_feed_order" in problem or "only grow" in problem


def test_a_number_written_but_not_issued_is_not_acknowledged(migrated_db: str) -> None:
    """Two facts written, one issued: acknowledging the second -- written,
    never read by the instance -- is refused (contract 4.3); up to the one
    issued passes."""
    for _ in range(2):
        run(migrated_db, *fact("profile.changed", None, PROFILE_DATA))
    run(migrated_db, ("UPDATE feed SET issued_up_to = 1", {}))
    assert "ck_feed_order" in refused(
        migrated_db, ("UPDATE feed SET acked_up_to = 2", {})
    )
    run(migrated_db, ("UPDATE feed SET acked_up_to = 1", {}))
    assert feed(migrated_db) == (2, 1, 1)


def test_the_feed_s_counters_only_grow_and_a_repeat_changes_nothing(
    migrated_db: str,
) -> None:
    for _ in range(3):
        run(migrated_db, *fact("profile.changed", None, PROFILE_DATA))
    run(migrated_db, ("UPDATE feed SET issued_up_to = 3, acked_up_to = 2", {}))
    run(migrated_db, ("UPDATE feed SET acked_up_to = 2", {}))  # the repeat
    assert feed(migrated_db) == (3, 3, 2)
    for assignment in ("acked_up_to = 1", "issued_up_to = 2", "last_seq = 2"):
        problem = refused(migrated_db, (f"UPDATE feed SET {assignment}", {}))  # noqa: S608
        assert "the counters of feed only grow" in problem
    assert feed(migrated_db) == (3, 3, 2)


def test_the_feed_is_one_row(migrated_db: str) -> None:
    assert "pk_feed" in refused(
        migrated_db,
        ("INSERT INTO feed VALUES (true, 0, 0, 0)", {}),
    )
    assert "ck_feed_id" in refused(
        migrated_db,
        ("INSERT INTO feed VALUES (false, 0, 0, 0)", {}),
    )
    assert "DELETE of feed is refused" in refused(migrated_db, ("DELETE FROM feed", {}))
    assert "TRUNCATE of feed is refused" in refused(migrated_db, ("TRUNCATE feed", {}))


# -- statuses and transitions ---------------------------------------------------------

INVOICE_TRANSITIONS = {
    (None, "open"),
    (None, "refused"),
    ("open", "paid"),
    ("open", "expired"),
    ("expired", "paid"),
    ("refused", "open"),
}
PAYMENT_TRANSITIONS = {
    (None, "created"),
    ("created", "pending"),
    ("created", "failed"),
    ("pending", "approved"),
    ("pending", "declined"),
    ("pending", "cancelled"),
    ("pending", "expired"),
    ("pending", "failed"),
    ("declined", "approved"),
    ("cancelled", "approved"),
    ("expired", "approved"),
    ("failed", "approved"),
}


def _pairs(statuses: tuple[str, ...]) -> list[tuple[str | None, str]]:
    return list(itertools.product([None, *statuses], statuses))


@pytest.mark.parametrize(("before", "after"), _pairs(INVOICE_STATUSES))
def test_each_transition_of_an_invoice(before: str | None, after: str) -> None:
    """Every pair of statuses, written out: allowed exactly when listed. A
    late payment is paid (expired -> paid); no_method again opens a refused
    invoice (refused -> open, DM-257 says when); paid is final."""
    assert allowed("invoice", before, after) == ((before, after) in INVOICE_TRANSITIONS)


@pytest.mark.parametrize(("before", "after"), _pairs(PAYMENT_STATUSES))
def test_each_transition_of_a_payment(before: str | None, after: str) -> None:
    """Approved only grows out of an unpaid end, never into anything."""
    assert allowed("payment", before, after) == ((before, after) in PAYMENT_TRANSITIONS)


def test_the_tables_of_transitions_are_the_lists_here() -> None:
    assert TRANSITIONS["invoice"] == INVOICE_TRANSITIONS
    assert TRANSITIONS["payment"] == PAYMENT_TRANSITIONS


@pytest.mark.parametrize("status", INVOICE_STATUSES)
def test_each_status_of_an_invoice_is_one_the_schema_takes(
    migrated_db: str, status: str
) -> None:
    run(migrated_db, *invoice(ident(), f"k-{status}", status=status))


@pytest.mark.parametrize("status", PAYMENT_STATUSES)
def test_each_status_of_a_payment_is_one_the_schema_takes(
    migrated_db: str, status: str
) -> None:
    invoice_id = _with_invoice(migrated_db)
    run(migrated_db, *payment(ident(), invoice_id, status=status))


def test_a_status_off_the_lists_is_refused(migrated_db: str) -> None:
    assert "ck_invoices_status" in refused(
        migrated_db, *invoice(ident(), status="done")
    )
    invoice_id = _with_invoice(migrated_db)
    assert "ck_payments_status" in refused(
        migrated_db, *payment(ident(), invoice_id, status="paid")
    )
    assert "ck_status_log_entity" in refused(
        migrated_db, log(invoice_id, None, "invoice", "open", "approved", AT)
    )
