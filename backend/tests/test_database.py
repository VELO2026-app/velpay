"""The migrations: one head, the cycle up -> down -> up on a clean database
and on one with a row in every table (par0 6.1).

Changed by DM-256: the head is 0002, the model of money; its tables are there
after ``upgrade`` and gone after ``downgrade -1``, back at 0001, which creates
nothing (DM-254).

Changed by DM-259: the head is 0003, the row ``published``; ``downgrade -1``
goes back to 0002 and drops only it -- the rows of money stay -- and
``upgrade`` makes it anew, nothing published.

Changed by DM-281: the head is 0004, the table ``payment_actions``;
``downgrade -1`` goes back to 0003 and drops only it -- the rows of money and
``published`` stay -- and ``upgrade`` makes it anew, empty.

Changed by DM-279: the head is 0005, the reconciliation's two partial
indexes; ``downgrade -1`` goes back to 0004 and drops only them -- every
table and every row stays -- and ``upgrade`` makes them anew.

Changed by DM-319: the head is 0006, the table ``payment_asks`` with its
indexes and its function; ``downgrade -1`` goes back to 0005 and drops only
them -- every other table and row stays -- and ``upgrade`` makes them anew,
empty.

Changed by DM-315: the head is 0007, the index of a connection's new orders;
``downgrade -1`` goes back to 0006 and drops only it -- every table, every
other index and every row stays, the asks' too -- and ``upgrade`` makes it
anew over the rows.

Changed by DM-369: the head is 0008, ``payments.agent_order`` with its unique
index and the wall of ``payments``; ``downgrade -1`` goes back to 0007 and
drops only them -- every row stays, the wall of 0002 is back -- and
``upgrade`` makes them anew, the column empty.

Changed by DM-370: the head is 0009, the column ``payments.request``;
``downgrade -1`` goes back to 0008 and drops it alone -- every row, the
agent's id of an order and both walls stay -- and ``upgrade`` makes it anew,
empty."""

import subprocess
import sys

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.database import ALEMBIC_INI, script_head
from tests.conftest import BACKEND, alembic_config, execute, query_scalar

# The head as the machine and /health see it, written out (par0 9: a literal,
# not the function the code uses).
HEAD = "0009"
BASE = "0008"

TABLES = (
    "SELECT string_agg(tablename, ',' ORDER BY tablename) FROM pg_tables"
    " WHERE schemaname = 'public'"
)
AT_HEAD = (
    "alembic_version,facts,feed,invoices,payment_actions,payment_asks,payments,"
    "published,status_log"
)
AT_BASE = AT_HEAD
INDEXES = (
    "SELECT coalesce(string_agg(indexname, ',' ORDER BY indexname), '')"
    " FROM pg_indexes WHERE schemaname = 'public'"
    " AND indexname IN ('ix_invoices_exp', 'ix_payments_status_changed_at',"
    " 'ix_payment_asks_payment_id', 'ix_payment_asks_due_at',"
    " 'ix_payment_asks_invoice_id', 'ix_payments_connection',"
    " 'uq_payments_agent_order')"
)
INDEXES_AT_HEAD = (
    "ix_invoices_exp,ix_payment_asks_due_at,ix_payment_asks_invoice_id,"
    "ix_payment_asks_payment_id,ix_payments_connection,ix_payments_status_changed_at,"
    "uq_payments_agent_order"
)
INDEXES_AT_BASE = INDEXES_AT_HEAD
COLUMN = (
    "SELECT count(*) FROM information_schema.columns"
    " WHERE table_name = 'payments' AND column_name = 'request'"
)
WALL = (
    "SELECT string_agg(c.relname || ':' || p.proname, ',' ORDER BY c.relname)"
    " FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid"
    " JOIN pg_class c ON c.oid = t.tgrelid WHERE t.tgname LIKE '%_money_unchanged'"
)
WALL_AT_HEAD = "invoices:velpay_money_unchanged,payments:velpay_payment_unchanged"
WALL_AT_BASE = WALL_AT_HEAD
WALL_FUNCTION = (
    "SELECT count(*) FROM pg_proc WHERE proname = 'velpay_payment_unchanged'"
)
ORDER = "SELECT coalesce(max(agent_order), 'none') FROM payments"
REQUEST = "SELECT coalesce(max(request::text), 'none') FROM payments"
FUNCTION = "SELECT count(*) FROM pg_proc WHERE proname = 'velpay_ask_ends'"

# A row in every table, each by the rules of the schema: the invoice and the
# payment with their journal rows, a fact numbered by the feed.
ROWS = (
    "INSERT INTO invoices VALUES ('00000000-0000-4000-8000-000000000001',"
    " 'k-1', 1, 50000, 'EUR', 'en', 1765000000, 1765086400, 'open',"
    " '2026-12-08T10:00:00Z', '2026-12-08T10:00:00Z')",
    "INSERT INTO status_log (invoice_id, entity, from_status, to_status, at)"
    " VALUES ('00000000-0000-4000-8000-000000000001', 'invoice', NULL, 'open',"
    " '2026-12-08T10:00:00Z')",
    "INSERT INTO payments VALUES ('00000000-0000-4000-8000-000000000002',"
    " '00000000-0000-4000-8000-000000000001', 'card', 'c1', 50000, 0, 'EUR',"
    " 'created', '2026-12-08T10:01:00Z', '2026-12-08T10:01:00Z')",
    "INSERT INTO status_log (invoice_id, payment_id, entity, from_status,"
    " to_status, at) VALUES ('00000000-0000-4000-8000-000000000001',"
    " '00000000-0000-4000-8000-000000000002', 'payment', NULL, 'created',"
    " '2026-12-08T10:01:00Z')",
    "UPDATE feed SET last_seq = last_seq + 1",
    "INSERT INTO facts VALUES ('00000000-0000-4000-8000-000000000003', 1,"
    " 'invoice', 'invoice.expired', '2026-12-08T10:02:00Z', 'k-1', '{}')",
    "UPDATE published SET body_hash = 'sha256:' || repeat('a', 64)",
    "INSERT INTO payment_actions VALUES ('00000000-0000-4000-8000-000000000002',"
    " '00000000-0000-4000-8000-000000000001', 'external',"
    " 'https://pay.agent.example/1', '{}', '2026-12-08T10:16:00Z',"
    " '2026-12-08T10:01:01Z')",
)
ASK = (
    "INSERT INTO payment_asks (payment_id, invoice_id, kind, due_at, created_at)"
    " VALUES ('00000000-0000-4000-8000-000000000002',"
    " '00000000-0000-4000-8000-000000000001', 'control', '2026-12-08T10:31:00Z',"
    " '2026-12-08T10:01:00Z')"
)
ASKS = "SELECT count(*) FROM payment_asks"
ACTIONS = "SELECT count(*) FROM payment_actions"
COUNTS = (
    "SELECT (SELECT count(*) FROM invoices) || ',' || (SELECT count(*) FROM payments)"
    " || ',' || (SELECT count(*) FROM status_log) || ',' || (SELECT count(*) FROM"
    " facts) || ',' || (SELECT last_seq FROM feed)"
)
PUBLISHED = "SELECT count(*) || ',' || count(body_hash) FROM published"


ROWS_AT_HEAD = tuple(
    each.replace(
        "'2026-12-08T10:01:00Z', '2026-12-08T10:01:00Z')",
        "'2026-12-08T10:01:00Z', '2026-12-08T10:01:00Z', NULL, '{\"method\": \"m\"}')",
    )
    if each.startswith("INSERT INTO payments ")
    else each
    for each in ROWS
)
"""``ROWS``, the payment with its ``request`` (0009)."""


def test_migrations_have_one_head() -> None:
    heads = ScriptDirectory.from_config(Config(str(ALEMBIC_INI))).get_heads()
    assert heads == [HEAD]
    assert script_head() == HEAD


def test_alembic_heads_prints_exactly_one_head() -> None:
    """par0 6.1: ``alembic heads`` prints one head -- the command the machine
    and a person run, not only the library."""
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "heads"],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [HEAD, "(head)"]


def test_the_cycle_up_down_up_on_a_clean_database(clean_db: str) -> None:
    """par0 6.1: upgrade head -> downgrade -1 -> upgrade head, each step
    measured in the database."""
    assert query_scalar(clean_db, TABLES) is None

    command.upgrade(alembic_config(), "head")
    assert query_scalar(clean_db, "SELECT version_num FROM alembic_version") == HEAD
    assert query_scalar(clean_db, TABLES) == AT_HEAD
    assert query_scalar(clean_db, INDEXES) == INDEXES_AT_HEAD
    assert query_scalar(clean_db, COLUMN) == 1
    assert query_scalar(clean_db, WALL) == WALL_AT_HEAD

    command.downgrade(alembic_config(), "-1")
    assert query_scalar(clean_db, "SELECT version_num FROM alembic_version") == BASE
    assert query_scalar(clean_db, TABLES) == AT_BASE
    assert query_scalar(clean_db, INDEXES) == INDEXES_AT_BASE
    assert query_scalar(clean_db, COLUMN) == 0
    assert query_scalar(clean_db, WALL) == WALL_AT_BASE
    assert query_scalar(clean_db, WALL_FUNCTION) == 1
    assert query_scalar(clean_db, FUNCTION) == 1

    command.upgrade(alembic_config(), "head")
    assert query_scalar(clean_db, "SELECT version_num FROM alembic_version") == HEAD
    assert query_scalar(clean_db, TABLES) == AT_HEAD
    assert query_scalar(clean_db, INDEXES) == INDEXES_AT_HEAD
    assert query_scalar(clean_db, COLUMN) == 1
    assert query_scalar(clean_db, WALL) == WALL_AT_HEAD
    assert query_scalar(clean_db, COUNTS) == "0,0,0,0,0"
    assert query_scalar(clean_db, PUBLISHED) == "1,0"
    assert query_scalar(clean_db, ACTIONS) == 0
    assert query_scalar(clean_db, ASKS) == 0
    assert query_scalar(clean_db, FUNCTION) == 1


def test_the_cycle_up_down_up_on_a_database_with_data(clean_db: str) -> None:
    """par0 6.1: the same cycle with a row in every table. There is no live
    payment yet (TZ 15.1). Changed by DM-279: ``downgrade -1`` drops the two
    indexes of 0005 alone -- every row stays, ``payment_actions``' too;
    ``upgrade`` makes them anew over the rows. Changed by DM-319: it drops the
    table of asks of 0006 alone, with its row -- every other row stays --
    and ``upgrade`` makes it anew, empty, over the rows of money. Changed by
    DM-315: it drops the index of 0007 alone -- every row stays, the ask's
    too; ``upgrade`` makes it anew over the rows. Changed by DM-369: it drops
    the column of 0008 alone -- the payment stays without the agent's id --
    and ``upgrade`` over a payment made before it leaves the column empty."""
    command.upgrade(alembic_config(), "head")
    execute(clean_db, *ROWS_AT_HEAD, ASK, "UPDATE payments SET agent_order = 'o-1'")
    assert query_scalar(clean_db, REQUEST) == '{"method": "m"}'
    assert query_scalar(clean_db, ORDER) == "o-1"
    assert query_scalar(clean_db, COUNTS) == "1,1,2,1,1"
    assert query_scalar(clean_db, PUBLISHED) == "1,1"
    assert query_scalar(clean_db, ACTIONS) == 1
    assert query_scalar(clean_db, ASKS) == 1

    command.downgrade(alembic_config(), "-1")
    assert query_scalar(clean_db, "SELECT version_num FROM alembic_version") == BASE
    assert query_scalar(clean_db, TABLES) == AT_BASE
    assert query_scalar(clean_db, INDEXES) == INDEXES_AT_BASE
    assert query_scalar(clean_db, COLUMN) == 0
    assert query_scalar(clean_db, WALL) == WALL_AT_BASE
    assert query_scalar(clean_db, WALL_FUNCTION) == 1
    assert query_scalar(clean_db, FUNCTION) == 1
    assert query_scalar(clean_db, COUNTS) == "1,1,2,1,1"
    assert query_scalar(clean_db, PUBLISHED) == "1,1"
    assert query_scalar(clean_db, ACTIONS) == 1
    assert query_scalar(clean_db, ASKS) == 1

    command.upgrade(alembic_config(), "head")
    assert query_scalar(clean_db, "SELECT version_num FROM alembic_version") == HEAD
    assert query_scalar(clean_db, TABLES) == AT_HEAD
    assert query_scalar(clean_db, INDEXES) == INDEXES_AT_HEAD
    assert query_scalar(clean_db, COLUMN) == 1
    assert query_scalar(clean_db, WALL) == WALL_AT_HEAD
    assert query_scalar(clean_db, COUNTS) == "1,1,2,1,1"
    assert query_scalar(clean_db, PUBLISHED) == "1,1"
    assert query_scalar(clean_db, ACTIONS) == 1
    assert query_scalar(clean_db, ASKS) == 1
    assert query_scalar(clean_db, ORDER) == "o-1"
    assert query_scalar(clean_db, REQUEST) == "none"


def test_upgrade_head_twice_changes_nothing(clean_db: str) -> None:
    """Twin REPEAT: the machine runs ``migrate`` on every deploy -- the feed's
    row is not seeded twice."""
    command.upgrade(alembic_config(), "head")
    command.upgrade(alembic_config(), "head")
    assert query_scalar(clean_db, "SELECT count(*) FROM alembic_version") == 1
    assert query_scalar(clean_db, "SELECT version_num FROM alembic_version") == HEAD
    assert query_scalar(clean_db, TABLES) == AT_HEAD
    assert query_scalar(clean_db, "SELECT count(*) FROM feed") == 1
    assert query_scalar(clean_db, PUBLISHED) == "1,0"
