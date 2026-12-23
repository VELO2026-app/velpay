"""Each connection is asked by its own clock (DM-371): ``reconcile`` of the
package -- ``first_s`` before the first question of a payment, ``every_s``
between the steps of the connection, its asks too -- with cursors of its own;
velpay's own work goes every 30 seconds and calls no agent.

The agents are the strict fakes ``c1`` and ``c2``: a question not planned is a
failure, a planned one not asked is one too."""

import asyncio
import logging
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.boundary import Connections
from app.configuration.loader import read_set, resolve
from app.database import make_engine
from app.reconcile import BATCH, Reconciler
from tests.conftest import MARKER, query_scalar
from tests.fakes import (
    AGENTS,
    channel,
    connection,
    profile,
    script,
    tariffs_of,
    write_set,
)
from tests.test_reconcile_fair import AT, payments, status_of, verdict


class World:
    """``c1`` and ``c2``, both offered, each with the ``reconcile`` a test
    gives; one reconciler, its clock ``at``."""

    def __init__(
        self, root: Path, url: str, c1: tuple[int, int], c2: tuple[int, int]
    ) -> None:
        ways = {
            ident: connection(first_s=first_s, every_s=every_s)
            for ident, (first_s, every_s) in (("c1", c1), ("c2", c2))
        }
        write_set(
            root,
            dict(ways),
            {"p1": profile(channel(), channel(id="qr", kind="qr", connection="c2"))},
        )
        secrets = {ident: {"key": f"{MARKER}-{ident}"} for ident in ("c1", "c2")}
        active = resolve(
            read_set(root, AGENTS), "p1", secrets, AGENTS, tariffs=tariffs_of(root)
        )
        self.at: datetime = AT
        self.client = httpx.AsyncClient()
        self.engine: AsyncEngine = make_engine(url)
        self.connections = Connections(
            active.connections, active.adapters, AGENTS, self.client
        )
        self.reconciler = Reconciler(
            self.engine, self.connections, active, lambda: self.at
        )

    def step(self, after_s: float, own: bool = True) -> None:
        self.at = AT + timedelta(seconds=after_s)
        asyncio.run(self.reconciler.step(own))

    def close(self) -> None:
        asyncio.run(self.client.aclose())
        asyncio.run(self.engine.dispose())


@pytest.fixture
def slow(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    """``c1`` 60 and 30, as velpay always looked; ``c2`` 120 and 300."""
    made = World(tmp_path / "set", migrated_db, (60, 30), (120, 300))
    yield made
    made.close()


@pytest.fixture
def same(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    made = World(tmp_path / "set", migrated_db, (60, 30), (60, 30))
    yield made
    made.close()


def pending(ident: uuid.UUID, times: int = 1) -> None:
    for _ in range(times):
        script("c1").expect("status", given=ident, returns=verdict(ident, "pending"))


def asked(connection_id: str) -> list[object]:
    return [given for _, given in script(connection_id).taken]


def test_at_60_and_30_the_questions_are_at_the_moments_they_were(
    same: World, migrated_db: str
) -> None:
    """Before DM-371: a step every 30 s, a payment 60 s unchanged asked in
    each. The same steps, the same questions: at 60, 90 and 120 s."""
    [ident] = payments(migrated_db, ("c1", 0))
    pending(ident, 3)
    seen = []
    for after_s in (0, 30, 60, 90, 120):
        same.step(after_s)
        seen.append(len(asked("c1")))
    assert seen == [0, 0, 1, 2, 3]


def test_a_payment_is_asked_after_its_connection_s_first_s(
    slow: World, migrated_db: str
) -> None:
    """One moment, two connections: ``c1`` asks at 60 s, ``c2`` at 120 s."""
    first, second = payments(migrated_db, ("c1", 0), ("c2", 0))
    script("c1").expect("status", given=first, returns=verdict(first, "approved"))
    slow.step(60)
    assert (asked("c1"), asked("c2")) == ([first], [])
    script("c2").expect("status", given=second, returns=verdict(second, "approved"))
    slow.step(360)
    assert asked("c2") == [second]


def test_a_connection_is_asked_no_sooner_than_its_every_s(
    slow: World, migrated_db: str
) -> None:
    """``c2`` asked at 120 s, then not before 420 s; ``c1`` beside it goes on
    every 30 s, each by its own clock."""
    first, second = payments(migrated_db, ("c1", 0), ("c2", 0))
    pending(first, 5)
    for _ in range(2):
        script("c2").expect("status", given=second, returns=verdict(second, "pending"))
    counts = []
    for after_s in (120, 150, 180, 419, 420):
        slow.step(after_s)
        counts.append((len(asked("c1")), len(asked("c2"))))
    # c1 at 419 and not at 420: 30 s have not passed
    assert counts == [(1, 1), (2, 1), (3, 1), (4, 1), (4, 2)]
    slow.step(449)
    assert len(asked("c1")) == 5


def test_two_steps_at_one_moment_ask_once(same: World, migrated_db: str) -> None:
    """Twin REPEAT."""
    [ident] = payments(migrated_db, ("c1", 0))
    pending(ident)
    same.step(60)
    same.step(60)
    same.step(89.999)
    assert asked("c1") == [ident]


def test_a_clock_gone_back_does_not_silence_a_connection(
    same: World, migrated_db: str
) -> None:
    """The server's clock set back an hour: the agent is asked at once, not
    an hour later -- a question more, never a payment waiting."""
    [ident] = payments(migrated_db, ("c1", 0))
    pending(ident, 2)
    same.step(3600)
    same.step(60)
    assert len(asked("c1")) == 2


def test_the_asks_keep_to_every_s_too(slow: World, migrated_db: str) -> None:
    """A payment at an unpaid end with its control ask due: ``c2`` is asked
    of it every 300 s, no sooner."""
    [ident] = payments(migrated_db, ("c2", 0))
    script("c2").expect("status", given=ident, returns=verdict(ident, "declined"))
    slow.step(120)
    assert status_of(migrated_db, ident) == "declined"
    due = query_scalar(
        migrated_db,
        "SELECT extract(epoch FROM due_at - created_at)::int FROM payment_asks",
    )
    assert isinstance(due, int)
    late = 120 + due
    for _ in range(2):
        script("c2").expect("status", given=ident, returns=verdict(ident, "pending"))
    counts = []
    for after_s in (late, late + 30, late + 299, late + 300):
        slow.step(after_s)
        counts.append(len(asked("c2")) - 1)
    assert counts == [1, 1, 1, 2]


def test_the_walk_of_one_connection_leaves_none_of_another_out(
    slow: World, migrated_db: str
) -> None:
    """``BATCH`` + 5 payments on each, those of ``c2`` the oldest. ``c1``
    walks round by round while ``c2`` waits its 300 s: the next step of
    ``c2`` goes on from its own place -- its last 5."""
    ways = [("c2", n) for n in range(BATCH + 5)]
    ways += [("c1", 100 + n) for n in range(BATCH + 5)]
    made = payments(migrated_db, *ways)
    on_c2, on_c1 = made[: BATCH + 5], made[BATCH + 5 :]
    for ident in [*on_c1, *on_c1]:
        pending(ident)
    for ident in on_c2:
        script("c2").expect("status", given=ident, returns=verdict(ident, "pending"))
    slow.step(1000)
    assert asked("c1") == on_c1[:BATCH]  # BATCH of each, not of both
    assert asked("c2") == on_c2[:BATCH]
    slow.step(1030)
    assert asked("c1") == on_c1
    slow.step(1060)
    assert asked("c1") == [*on_c1, *on_c1[:BATCH]]
    assert asked("c2") == on_c2[:BATCH]
    slow.step(1300)  # c1 in the middle of its walk, further on than all of c2
    assert asked("c1") == [*on_c1, *on_c1]
    assert asked("c2") == on_c2


def test_the_asks_of_a_connection_are_walked_to_the_last(
    same: World, migrated_db: str
) -> None:
    """``BATCH`` + 5 payments at an unpaid end, each with its ask due, the
    agent saying ``pending`` of all: the second step asks the last 5."""
    made = payments(migrated_db, *(("c1", n) for n in range(BATCH + 5)))
    for ident in made:
        script("c1").expect("status", given=ident, returns=verdict(ident, "declined"))
    same.step(1000)
    same.step(1030)
    asks = "SELECT count(*) FROM payment_asks WHERE ended_at IS NULL"
    assert query_scalar(migrated_db, asks) == BATCH + 5
    for ident in made:
        pending(ident)
    script("c1").taken.clear()
    same.step(86_400)
    assert asked("c1") == made[:BATCH]
    same.step(86_430)
    assert asked("c1") == made


def test_velpay_s_own_work_asks_no_agent_and_the_agents_wait_for_none_of_it(
    same: World, migrated_db: str
) -> None:
    """A step of the connections alone asks and expires no invoice; velpay's
    own work before their moment expires it and asks nobody."""
    [ident] = payments(migrated_db, ("c1", 0))
    expired = "SELECT count(*) FROM invoices WHERE status = 'expired'"
    late = 4 * 365 * 86_400  # past the invoice's term
    pending(ident)
    same.step(late, own=False)
    assert asked("c1") == [ident]
    assert query_scalar(migrated_db, expired) == 0
    same.step(late + 1)
    assert asked("c1") == [ident]
    assert query_scalar(migrated_db, expired) == 1


def test_a_step_that_failed_waits_for_its_moment(
    same: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The database down: one line, then nothing until ``every_s`` has
    passed -- not a try and a line each second."""

    async def failing(*_: object) -> int:
        raise OSError("the database went away")

    monkeypatch.setattr(same.reconciler, "_step_of", failing)
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        same.step(60, own=False)
        assert same.reconciler._wait_s(30.0) == 30.0
        same.step(61, own=False)
        same.step(90, own=False)
    failed = [r for r in caplog.records if getattr(r, "event", "") != ""]
    assert len(failed) == 2


def test_a_database_failing_between_two_connections_moves_no_cursor(
    same: World, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``BATCH`` + 5 payments of ``c1``: its rows are read, the query of
    ``c2`` fails -- the next step asks the first ``BATCH``, none is left
    out."""
    made = payments(migrated_db, *(("c1", n) for n in range(BATCH + 5)))
    settings = same.reconciler._active.connections
    broken = settings["c2"].model_copy(update={"reconcile": None})
    monkeypatch.setitem(settings, "c2", broken)
    same.step(1000)
    assert asked("c1") == []
    monkeypatch.setitem(settings, "c2", settings["c1"])
    for ident in made[:BATCH]:
        pending(ident)
    same.step(1030)
    assert asked("c1") == made[:BATCH]


# -- the task ------------------------------------------------------------------------


def run_for(world: World, seconds: float) -> list[tuple[float, bool]]:
    """The task run on a clock of its own: ``asyncio.sleep`` moves it, nothing
    waits; the steps it made -- the second and whether velpay's own work was
    in it."""
    steps: list[tuple[float, bool]] = []
    clock = 0.0

    class Done(Exception):  # noqa: N818 -- the end of the test's time
        pass

    async def sleep(wait: float) -> None:
        nonlocal clock
        clock += wait
        world.at = AT + timedelta(seconds=clock)
        if clock > seconds:
            raise Done

    whole = world.reconciler.step

    async def step(own: bool = True) -> None:
        steps.append((clock, own))
        await whole(own)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(world.reconciler, "step", step)
        patch.setattr("app.reconcile.asyncio.sleep", sleep)
        patch.setattr("app.reconcile.time.monotonic", lambda: clock)
        with pytest.raises(Done):
            asyncio.run(world.reconciler.run())
    return steps


def test_the_task_at_60_and_30_steps_every_30_seconds(same: World) -> None:
    assert run_for(same, 100) == [(0.0, True), (30.0, True), (60.0, True), (90.0, True)]


def test_the_task_wakes_for_a_connection_between_its_own_steps(
    tmp_path: Path, migrated_db: str
) -> None:
    """``c1`` every 45 s: the task wakes for it at 45 s and velpay's own work
    stays at every 30 s."""
    world = World(tmp_path / "set", migrated_db, (60, 45), (60, 600))
    try:
        assert run_for(world, 100) == [
            (0.0, True),
            (30.0, True),
            (45.0, False),
            (60.0, True),
            (90.0, True),
        ]
    finally:
        world.close()
