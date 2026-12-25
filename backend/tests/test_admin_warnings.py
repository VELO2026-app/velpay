"""The warnings of ``/health`` (DM-339; protocol 1.19, DM-338).

The problems of the secrets of the connections (DM-327) and of the tariffs
of the channels (DM-330) are lines for the server's administrator, in the
Panel: what is wrong and what to do, the connection or the channel named,
never a value of a secret nor a number of a tariff. They change neither
``status``, ``checks`` nor ``/ready``: velpay serves, the deploy goes on.
Each test names its marks (``MARKER`` in a key, odd numbers in a tariff)
and looks for them in the whole answer.
"""

import asyncio
import json
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from app.admin_warnings import (
    ANCESTORS_MALFORMED,
    CREATION_FORM,
    KEY_EXTRA,
    KEY_MALFORMED,
    KEY_MISSING,
    KEY_REFUSED,
    KEYS_UNNAMED,
    KEYS_UNREADABLE,
    MORE,
    OUTCOME_FORM,
    READERS_OVER,
    TARIFF_EXTRA,
    TARIFF_MALFORMED,
    TARIFF_MISSING,
    TARIFFS_UNNAMED,
    TARIFFS_UNREADABLE,
    THROTTLED,
    secrets_warnings,
    tariffs_warnings,
    warnings_of,
)
from app.channel_tariffs import TariffsState
from app.connection_secrets import SecretsState
from app.main import create_app
from primer_report import WARNING_LONGEST, WARNINGS_MOST
from primer_report.health import WarningLine
from tests.conftest import MARKER, TEST_ENV, client_for, make_settings
from tests.fakes import AGENTS, channel, connection, profile, write_set

LONGEST = "a" * 63
"""The longest identifier of a connection or a channel (``Ident``)."""
LINES = TypeAdapter(list[WarningLine])


@pytest.fixture(autouse=True)
def no_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reconciliation is not under test: it would let keys go."""

    async def idle(self: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("app.reconcile.Reconciler.run", idle)


def secrets(**found: object) -> SecretsState:
    return SecretsState(**found)  # type: ignore[arg-type]


def tariffs(**found: object) -> TariffsState:
    return TariffsState(**found)  # type: ignore[arg-type]


# -- the lines, each source --------------------------------------------------------


def test_nothing_wrong_is_no_line() -> None:
    assert warnings_of(SecretsState(), TariffsState()) == []


def test_each_problem_of_the_secrets_is_its_line() -> None:
    state = secrets(
        missing={"c2"}, malformed={"c3": ["key: missing"]}, extra={"zz", "yy"}
    )
    assert secrets_warnings(state) == [
        'Connection "c2" is enabled in this instance\'s profile but has no key in'
        " the secrets, so it takes no payments. Add its key to the secrets.",
        'The key of connection "c3" in the secrets is not of its agent\'s form, so'
        " the connection takes no payments. Fix the key in the secrets.",
        'Connection key "yy" is not in this instance\'s profile and is ignored.'
        " Remove it from the secrets.",
        'Connection key "zz" is not in this instance\'s profile and is ignored.'
        " Remove it from the secrets.",
    ]


def test_each_problem_of_the_tariffs_is_its_line() -> None:
    state = tariffs(missing={"qr"}, malformed={"card": ["percent: form"]}, extra={"zz"})
    assert tariffs_warnings(state) == [
        'Channel "qr" of this instance\'s profile has no tariff, so it is not'
        " offered to payers. Add its tariff to the channel tariffs.",
        'The tariff of channel "card" is not of its form, so the channel is not'
        " offered to payers. Fix its tariff in the channel tariffs.",
        'Channel tariff "zz" is not of a channel in this instance\'s profile and is'
        " ignored. Remove it from the channel tariffs.",
    ]


def test_a_source_not_readable_is_one_line_without_its_missing() -> None:
    """Not readable: no entry came, every one is missing -- its consequence,
    not a line each; the other source keeps its own."""
    assert secrets_warnings(secrets(unreadable=True, missing={"c1", "c2"})) == [
        KEYS_UNREADABLE
    ]
    assert tariffs_warnings(tariffs(unreadable=True, missing={"card"})) == [
        TARIFFS_UNREADABLE
    ]
    found = warnings_of(
        secrets(unreadable=True, missing={"c1"}), tariffs(missing={"card"})
    )
    assert found == [KEYS_UNREADABLE, TARIFF_MISSING.format("card")]


def test_the_path_of_a_wrong_form_stays_in_the_log() -> None:
    """The kind of the problem is the log's: no field, no code in a line."""
    state = secrets(malformed={"c1": ["key: missing", "nokey: extra_forbidden"]})
    [line] = secrets_warnings(state)
    assert "nokey" not in line and "extra_forbidden" not in line
    assert line == KEY_MALFORMED.format("c1")


# -- the order and the bound ---------------------------------------------------------


def test_the_order_is_by_kind_then_the_secrets_then_the_tariffs() -> None:
    found = warnings_of(
        secrets(missing={"c2"}, malformed={"c3": ["x"]}, extra={"zz"}),
        tariffs(unreadable=True, malformed={"card": ["x"]}, extra={"yy"}),
    )
    assert found == [
        TARIFFS_UNREADABLE,
        KEY_MISSING.format("c2"),
        KEY_MALFORMED.format("c3"),
        TARIFF_MALFORMED.format("card"),
        KEY_EXTRA.format("zz"),
        TARIFF_EXTRA.format("yy"),
    ]


@pytest.mark.parametrize(("extra", "more"), [(10, None), (11, 2), (12, 3)])
def test_over_ten_lines_the_tenth_counts_the_rest(extra: int, more: int | None) -> None:
    """Ten -- all of them; over ten -- nine and the count of the rest: a list
    over ``WARNINGS_MOST`` would be left out of ``/health`` whole."""
    names = {f"k{n:02d}" for n in range(extra)}
    found = list(warnings_of(secrets(extra=names), TariffsState()))
    assert len(found) == WARNINGS_MOST == 10
    expected = [KEY_EXTRA.format(name) for name in sorted(names)]
    if more is None:
        assert found == expected
    else:
        assert found == [*expected[:9], MORE.format(more)]
        assert found[-1] == f"And {more} more problems. See the service log."


def test_both_sources_over_ten_share_the_bound() -> None:
    found = list(
        warnings_of(
            secrets(missing={f"c{n}" for n in range(6)}),
            tariffs(missing={f"ch{n}" for n in range(6)}),
        )
    )
    assert found[:6] == [KEY_MISSING.format(f"c{n}") for n in range(6)]
    assert found[6:9] == [TARIFF_MISSING.format(f"ch{n}") for n in range(3)]
    assert found[9] == MORE.format(3)


def test_an_agent_s_form_is_after_the_unreadable_and_before_the_rest() -> None:
    """DM-384: somebody's money waits already -- before a key missing.

    Changed by DM-399: a text for each window, the keys refused between them
    -- what holds money before what opens no payment. Changed by DM-404: the
    extra origins of the page, not taken as a whole, after the unreadable;
    one creation less, for the bound of ten."""
    found = warnings_of(
        secrets(unreadable=True, malformed={"c3": ["x"]}),
        tariffs(unreadable=True, missing={"qr"}, extra={"yy"}),
        outcomes=["c1", "c2"],
        keys=["c1", "c4"],
        creations=["c1"],
        ancestors_malformed=True,
    )
    assert found == [
        KEYS_UNREADABLE,
        TARIFFS_UNREADABLE,
        "The extra origins the payment page may be framed in are not of their"
        " form, so the page opens in the product's own frame alone. Fix the value"
        " of VELPAY_FRAME_ANCESTORS in the passport.",
        'The agent of connection "c1" answers about payments in a form velpay does'
        " not know, so payments on it may wait without a result. Report it to the"
        " velpay team.",
        OUTCOME_FORM.format("c2"),
        'The agent refuses the key of connection "c1", so payments on it may not'
        " open or may wait without a result. Check this key and its rights at the"
        " agent.",
        KEY_REFUSED.format("c4"),
        'The agent of connection "c1" answers new payments in a form velpay does'
        " not know, so payments on it may not open. Report it to the velpay team.",
        KEY_MALFORMED.format("c3"),
        TARIFF_EXTRA.format("yy"),
    ]


def test_the_readers_of_the_feed_are_right_before_the_extra() -> None:
    """DM-415: after all that holds a payment, before what holds nothing."""
    line = (
        "More than 8 readers wait for the payment facts at the same time, so they"
        " push each other out and keep the database busy. Let the product read the"
        " feed from one place."
    )
    found = warnings_of(
        secrets(malformed={"c3": ["x"]}, extra={"zz"}, unnamed=2),
        tariffs(malformed={"qr": ["x"]}, extra={"yy"}),
        outcomes=["c1"],
        readers_over=True,
    )
    assert found == [
        OUTCOME_FORM.format("c1"),
        KEY_MALFORMED.format("c3"),
        TARIFF_MALFORMED.format("qr"),
        line,
        KEY_EXTRA.format("zz"),
        KEYS_UNNAMED.format(2),
        TARIFF_EXTRA.format("yy"),
    ]
    alone = warnings_of(SecretsState(), TariffsState(), readers_over=True)
    assert alone == [line]
    assert warnings_of(SecretsState(), TariffsState(), readers_over=False) == []


def test_the_requests_refused_are_right_before_the_readers() -> None:
    """DM-419: who cannot open the page before who loads the database."""
    line = (
        "velpay refused more than 100 requests to the payment page within a"
        " minute: one address or one payment sends too many. If people say that"
        " the page does not open, report it to the velpay team."
    )
    found = warnings_of(
        secrets(malformed={"c3": ["x"]}, extra={"zz"}),
        tariffs(extra={"yy"}),
        outcomes=["c1"],
        readers_over=True,
        throttled=True,
    )
    assert found == [
        OUTCOME_FORM.format("c1"),
        KEY_MALFORMED.format("c3"),
        line,
        READERS_OVER,
        KEY_EXTRA.format("zz"),
        TARIFF_EXTRA.format("yy"),
    ]
    assert warnings_of(SecretsState(), TariffsState(), throttled=True) == [line]
    assert warnings_of(SecretsState(), TariffsState(), throttled=False) == []


def test_the_agents_share_the_bound_of_ten() -> None:
    """Changed by DM-399: the three kinds of an agent's line share it."""
    names = {f"k{n}" for n in range(9)}
    found = warnings_of(secrets(extra=names), TariffsState(), ["c1"], ["c2"], ["c3"])
    assert len(found) == 10
    assert found[:3] == [
        OUTCOME_FORM.format("c1"),
        KEY_REFUSED.format("c2"),
        CREATION_FORM.format("c3"),
    ]
    assert found[9] == MORE.format(3)


def test_every_line_fits_with_the_longest_name() -> None:
    """Each kind of each source with a name of 63: within ``WARNING_LONGEST``
    and of the blank's form of a line -- no cutting anywhere. Changed by
    DM-399: three lines of an agent for one. Changed by DM-409: the count of
    the entries with no name to say, two lines more. Changed by DM-415: the
    readers of the feed. Changed by DM-419: the requests refused."""
    found = [
        *secrets_warnings(
            secrets(missing={LONGEST}, malformed={LONGEST: ["x"]}, extra={LONGEST})
        ),
        *tariffs_warnings(
            tariffs(missing={LONGEST}, malformed={LONGEST: ["x"]}, extra={LONGEST})
        ),
        KEYS_UNREADABLE,
        TARIFFS_UNREADABLE,
        KEYS_UNNAMED.format(9999),
        TARIFFS_UNNAMED.format(9999),
        ANCESTORS_MALFORMED,
        OUTCOME_FORM.format(LONGEST),
        KEY_REFUSED.format(LONGEST),
        CREATION_FORM.format(LONGEST),
        READERS_OVER,
        THROTTLED,
        MORE.format(9999),
    ]
    assert len(found) == 17
    assert len(ANCESTORS_MALFORMED) == 183
    assert len(KEY_REFUSED.format(LONGEST)) == 211
    assert max(len(line) for line in found) <= WARNING_LONGEST == 300
    assert max(len(line) for line in found) == 219
    assert LINES.validate_python(found, strict=True) == found


# -- in the app ----------------------------------------------------------------------

CARD = channel(
    fee={"percent": "3.1415", "fixed": 777, "payer": "person"},
    limits={"min": 123, "max": 98_765},
)
"""A channel priced with numbers no other field of ``/health`` holds."""
QR = channel(id="qr", kind="qr", fee=None, limits=None)
"""A channel the package names with no tariff of its own."""
ODD = ("3.1415", "7.77", "1.23", "987.65", "4.4444", "8.88", "2.22", "666.66")
"""The numbers of the tariffs below, as the passport writes them."""
ROW = {"percent": "3.1415", "fixed": "7.77", "min": "1.23", "max": "987.65"}
STRAY = {"percent": "4.4444", "fixed": "8.88", "min": "2.22", "max": "666.66"}


def key(ident: str) -> dict[str, str]:
    return {"key": f"{MARKER}-{ident}"}


def app_of(
    root: Path, url: str, given: Mapping[str, object], rows: Mapping[str, object]
) -> Iterator[TestClient]:
    """The app over ``c1`` and its channels ``card`` and ``qr``; the keys
    ``given`` and the tariffs ``rows`` as the passport gives them."""
    write_set(root, {"c1": connection()}, {"p1": profile(CARD, QR)})
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps(given),
            "VELPAY_CHANNEL_TARIFFS": json.dumps(rows),
        }
    )
    yield from client_for(create_app(settings, url, AGENTS))


def answer(
    root: Path, url: str, given: Mapping[str, object], rows: Mapping[str, object]
) -> tuple[dict[str, object], int]:
    for client in app_of(root, url, given, rows):
        body = client.get("/health").json()
        ready = client.get("/ready").status_code
    return body, ready


def test_an_extra_key_is_a_warning_until_it_is_taken_away(
    tmp_path: Path, migrated_db: str
) -> None:
    """The dispatcher's test: a key too many -- its line, ``status`` ok,
    ``/ready`` 200; the passport put right and velpay started again -- no
    ``warnings`` at all. The key's value nowhere. Changed by DM-409: a key of
    no connection of the package is counted, not named."""
    rows = {"card": ROW, "qr": ROW}
    body, ready = answer(
        tmp_path / "one", migrated_db, {"c1": key("c1"), "zz": key("zz")}, rows
    )
    assert MARKER not in json.dumps(body)
    assert body["warnings"] == [KEYS_UNNAMED.format(1)]
    assert (body["status"], ready) == ("ok", 200)
    body, ready = answer(tmp_path / "two", migrated_db, {"c1": key("c1")}, rows)
    assert "warnings" not in body
    assert (body["status"], ready) == ("ok", 200)


def test_a_channel_with_no_tariff_is_a_warning_until_it_has_one(
    tmp_path: Path, migrated_db: str
) -> None:
    """The same for the tariffs: ``qr`` with no row, and a row of a channel
    the profile has not -- each its line, no number of a tariff anywhere in
    the answer; both put right -- no ``warnings``."""
    given = {"c1": key("c1")}
    body, ready = answer(
        tmp_path / "one", migrated_db, given, {"card": ROW, "zz": STRAY}
    )
    text = json.dumps(body)
    assert [number for number in ODD if number in text] == []
    assert body["warnings"] == [TARIFF_MISSING.format("qr"), TARIFF_EXTRA.format("zz")]
    assert (body["status"], ready) == ("ok", 200)
    body, ready = answer(tmp_path / "two", migrated_db, given, {"card": ROW, "qr": ROW})
    assert "warnings" not in body
    assert ready == 200


def test_a_connection_with_no_key_is_a_warning_and_ready(
    tmp_path: Path, migrated_db: str
) -> None:
    """No key for ``c1``: it takes no payment, one line says why; ``/ready``
    stays green (DM-327)."""
    for client in app_of(tmp_path, migrated_db, {}, {"card": ROW, "qr": ROW}):
        found = client.get("/health").json()
        assert found["warnings"] == [KEY_MISSING.format("c1")]
        assert client.get("/ready").status_code == 200
