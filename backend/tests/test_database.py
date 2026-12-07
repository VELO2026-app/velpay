"""The migrations: one head, the cycle up -> down -> up, nothing but alembic's
own table (DM-254: the base revision creates nothing)."""

import subprocess
import sys

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.database import ALEMBIC_INI, script_head
from tests.conftest import BACKEND, alembic_config, query_scalar

# The head as the machine and /health see it, written out (par0 9: a literal,
# not the function the code uses).
HEAD = "0001"

TABLES = (
    "SELECT string_agg(tablename, ',' ORDER BY tablename) FROM pg_tables"
    " WHERE schemaname = 'public'"
)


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
    assert query_scalar(clean_db, TABLES) == "alembic_version"

    command.downgrade(alembic_config(), "-1")
    assert query_scalar(clean_db, "SELECT count(*) FROM alembic_version") == 0
    assert query_scalar(clean_db, TABLES) == "alembic_version"

    command.upgrade(alembic_config(), "head")
    assert query_scalar(clean_db, "SELECT version_num FROM alembic_version") == HEAD
    assert query_scalar(clean_db, TABLES) == "alembic_version"


def test_upgrade_head_twice_changes_nothing(clean_db: str) -> None:
    """Twin REPEAT: the machine runs ``migrate`` on every deploy."""
    command.upgrade(alembic_config(), "head")
    command.upgrade(alembic_config(), "head")
    assert query_scalar(clean_db, "SELECT count(*) FROM alembic_version") == 1
    assert query_scalar(clean_db, "SELECT version_num FROM alembic_version") == HEAD
    assert query_scalar(clean_db, TABLES) == "alembic_version"
