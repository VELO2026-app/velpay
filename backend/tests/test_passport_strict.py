"""The two parameters of the passport and the files of the package are read
strictly, and what they hold by mistake is never shown (DM-409).

A key twice: the standard reading takes the last and says nothing, so the
money or the key of one of the two goes by a value nobody chose. An entry of
no connection: its name may be a secret pasted in the wrong place -- it is
counted. A name of any length or with a line end is no line of the Panel: one
such line used to drop all of them. A few lines of YAML with an alias inside
itself, or with aliases of aliases, are a problem of the file, not a crash.
"""

import json
import logging
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import channel_tariffs, connection_secrets
from app.admin_warnings import (
    KEYS_UNNAMED,
    KEYS_UNREADABLE,
    TARIFF_EXTRA,
    TARIFFS_UNNAMED,
    TARIFFS_UNREADABLE,
)
from app.configuration.loader import ALIASED_MOST, ConfigError, read_set
from app.main import create_app
from tests.conftest import MARKER, TEST_ENV, client_for, make_settings
from tests.fakes import AGENTS, channel, connection, profile, write_set
from tests.test_channel_tariffs import ROW
from tests.test_connection_secrets import everything_written, key
from tests.test_feed import AUTH
from tests.test_invoice_page import NOW, token
from tests.test_payment_page import pay

LOOKS_SECRET = "zq_live_51InventedNotAKey0000000000"  # noqa: S105 -- invented
HEX = "5e1f0a9b7c3d2468ace013579bdf5e1f0a9b7c3d"
"""A secret whose form is that of an identifier of a connection."""
STRANGE = [LOOKS_SECRET, HEX, "zz", "k" * 400, "two\nlines", ""]


@pytest.fixture(autouse=True)
def release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRIMER_RELEASE", TEST_ENV["PRIMER_RELEASE"])


def app_of(
    root: Path, url: str, secrets: str | None = None, tariffs: str | None = None
) -> Iterator[TestClient]:
    """``card`` on ``c1``; the two parameters as the passport writes them,
    right where not given."""
    write_set(
        root,
        {"c1": connection()},
        {"p1": profile(channel(fee=None, limits=None))},
    )
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps({"c1": key("c1")})
            if secrets is None
            else secrets,
            "VELPAY_CHANNEL_TARIFFS": json.dumps({"card": ROW})
            if tariffs is None
            else tariffs,
        }
    )
    yield from client_for(create_app(settings, url, AGENTS, clock=lambda: NOW))


def lines(caplog: pytest.LogCaptureFixture, start: str) -> list[tuple[str, object]]:
    return [
        (getattr(r, "event", ""), getattr(r, "ctx", None))
        for r in caplog.records
        if getattr(r, "event", "").startswith(start)
    ]


# -- a key twice -------------------------------------------------------------------

TWICE = [
    '{"c1": {"key": "a"}, "c1": {"key": "b"}}',
    '{"c1": {"key": "a", "key": "b"}}',
    '{"c1": {"key": {"in": 1, "in": 2}}}',
    '{"c1": [{"in": 1, "in": 1}]}',
]


@pytest.mark.parametrize("text", TWICE, ids=["root", "entry", "deeper", "in a list"])
def test_a_key_twice_at_any_depth_is_unreadable(text: str) -> None:
    for read in (connection_secrets.read, channel_tariffs.read):
        found = read(text)
        assert (found.unreadable, dict(found.entries)) == (True, {})


@pytest.mark.parametrize("text", ['{"c1": NaN}', "{" * 5000, '{"c1": ' + "[" * 100_000])
def test_what_is_no_json_is_unreadable(text: str) -> None:
    for read in (connection_secrets.read, channel_tariffs.read):
        assert read(text).unreadable


def test_the_same_key_in_two_objects_is_read() -> None:
    """The pair: each object its own keys."""
    text = '{"c1": {"key": "a"}, "c2": {"key": "a"}}'
    for read in (connection_secrets.read, channel_tariffs.read):
        found = read(text)
        assert not found.unreadable
        assert list(found.entries) == ["c1", "c2"]


def test_secrets_with_a_key_twice_give_no_key_and_say_so(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """No connection has its key, so nothing is offered; the line and the
    Panel say the parameter, neither the name nor the value of the key."""
    text = f'{{"{HEX}": {{"key": "{MARKER}-1"}}, "{HEX}": {{"key": "{MARKER}-2"}}}}'
    caplog.set_level(logging.INFO)
    for client in app_of(tmp_path, migrated_db, secrets=text):
        health = client.get("/health").json()
        assert client.get("/ready").status_code == 200
        assert pay(client, token())[1] == {"code": "no_method"}
        shown = json.dumps(health)
    assert health["details"]["connections"] == {
        "c1": {"state": "no_secret", "failures": 0}
    }
    assert health["warnings"] == [KEYS_UNREADABLE]
    assert ("secrets.unreadable", {}) in lines(caplog, "secrets.")
    for text in (shown, everything_written(caplog)):
        assert HEX not in text
        assert MARKER not in text


def test_tariffs_with_a_key_twice_price_nothing_and_say_so(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """No channel: ``no_method``, and the product is told of an empty list."""
    row = json.dumps(ROW)
    text = f'{{"card": {row}, "card": {row}}}'
    caplog.set_level(logging.INFO)
    for client in app_of(tmp_path, migrated_db, tariffs=text):
        health = client.get("/health").json()
        assert client.get("/ready").status_code == 200
        assert pay(client, token())[1] == {"code": "no_method"}
        told, _ = client.get("/v1/facts?limit=10&wait=0", headers=AUTH).json()["facts"]
        assert client.get("/v1/profile", headers=AUTH).json()["channels"] == []
    assert told["type"] == "profile.changed"
    assert told["data"]["channels"] == []
    assert health["warnings"] == [TARIFFS_UNREADABLE]
    assert ("tariffs.unreadable", {}) in lines(caplog, "tariffs.")


# -- an entry of nothing -----------------------------------------------------------


def test_entries_of_no_connection_are_counted_and_never_named(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A key pasted for a name -- of a connection's form or not, long, with a
    line end: the number alone, everywhere; ``c1`` works."""
    given = {"c1": key("c1"), **{name: key("x") for name in STRANGE}}
    caplog.set_level(logging.INFO)
    for client in app_of(tmp_path, migrated_db, secrets=json.dumps(given)):
        health = client.get("/health").json()
    assert health["details"]["secrets"] == {
        "unreadable": False,
        "extra": [],
        "unnamed": 6,
        "missing": [],
        "malformed": [],
    }
    assert health["warnings"] == [KEYS_UNNAMED.format(6)]
    assert health["warnings"] == [
        "Entries of no connection in the connection secrets: 6. They are ignored."
        " Remove them from VELPAY_CONNECTION_SECRETS in the passport."
    ]
    assert health["details"]["connections"]["c1"]["state"] == "healthy"
    assert lines(caplog, "secrets.") == [("secrets.extra_unnamed", {"count": 6})]
    for shown in (json.dumps(health), everything_written(caplog)):
        for name in (LOOKS_SECRET, HEX, "kkkk", "two", MARKER):
            assert name not in shown


def test_a_field_more_of_an_entry_is_not_named(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Two more, one problem: the kind alone, in the log as in ``/health``."""
    given = {"c1": {**key("c1"), LOOKS_SECRET: "x", HEX: "y"}}
    caplog.set_level(logging.INFO)
    for client in app_of(tmp_path, migrated_db, secrets=json.dumps(given)):
        health = client.get("/health").json()
    assert health["details"]["secrets"]["malformed"] == ["c1"]
    assert len(health["warnings"]) == 1
    assert lines(caplog, "secrets.") == [
        (
            "secrets.malformed",
            {
                "connection": "c1",
                "problems": ["(a field not of the form): extra_forbidden"],
            },
        )
    ]
    for shown in (json.dumps(health), everything_written(caplog)):
        assert LOOKS_SECRET not in shown
        assert HEX not in shown


def test_tariffs_of_no_channel_are_named_only_by_a_channel_s_name(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """``qr`` and the longest name are said; one longer, one with a line end,
    one in capitals -- the number; every line of the Panel is there."""
    longest = "k" * 63
    names = ["qr", longest, "k" * 64, "two\nlines", "Card"]
    given = {"card": ROW, **dict.fromkeys(names, ROW)}
    caplog.set_level(logging.INFO)
    for client in app_of(tmp_path, migrated_db, tariffs=json.dumps(given)):
        health = client.get("/health").json()
    assert health["details"]["tariffs"] == {
        "unreadable": False,
        "extra": [longest, "qr"],
        "unnamed": 3,
        "missing": [],
        "malformed": [],
    }
    assert health["warnings"] == [
        TARIFF_EXTRA.format(longest),
        TARIFF_EXTRA.format("qr"),
        TARIFFS_UNNAMED.format(3),
    ]
    assert health["warnings"][2] == (
        "Entries not named as a channel in the channel tariffs: 3. They are ignored."
        " Remove them from VELPAY_CHANNEL_TARIFFS in the passport."
    )
    assert lines(caplog, "tariffs.") == [
        ("tariffs.extra", {"channel": longest}),
        ("tariffs.extra", {"channel": "qr"}),
        ("tariffs.extra_unnamed", {"count": 3}),
    ]


# -- a YAML file of the package ----------------------------------------------------


def of_connections(root: Path, text: str) -> list[str]:
    """The problems of a package whose ``connections.yaml`` is ``text``."""
    write_set(root)
    (root / "connections.yaml").write_text(text)
    try:
        read_set(root, AGENTS)
    except ConfigError as refused:
        return refused.problems
    return []


@pytest.mark.parametrize(
    "text",
    [
        "connections: &a [*a]\n",
        "connections: &a {c1: *a}\n",
        "connections: &a\n  c1: {params: {deep: [1, *a]}}\n",
    ],
    ids=["a list", "a mapping", "deeper"],
)
def test_an_alias_inside_itself_is_a_problem_of_the_file(
    tmp_path: Path, text: str
) -> None:
    assert of_connections(tmp_path, text) == [
        "connections.yaml: an alias inside itself"
    ]


@pytest.mark.parametrize(
    "text", ["connections: " + "[" * 3000 + "]" * 3000, "- " * 3000 + "x"]
)
def test_a_file_nested_too_deep_is_a_problem_of_the_file(
    tmp_path: Path, text: str
) -> None:
    assert of_connections(tmp_path, text + "\n") == [
        "connections.yaml: nested too deep"
    ]


def test_aliases_of_aliases_are_a_problem_at_once(tmp_path: Path) -> None:
    """Forty lines that would be 2 ** 40 nodes: refused before anyone walks
    them."""
    levels = [f"a{n}: &a{n} [*a{n - 1}, *a{n - 1}]" for n in range(1, 40)]
    text = "\n".join(["a0: &a0 [x, x]", *levels]) + "\n"
    started = time.monotonic()
    assert of_connections(tmp_path, text) == [
        "connections.yaml: its aliases repeat more than 10000 nodes"
    ]
    assert time.monotonic() - started < 1


@pytest.mark.parametrize(("times", "taken"), [(100, True), (101, False)])
def test_the_bound_of_the_aliases(tmp_path: Path, times: int, taken: bool) -> None:
    """A list of 99 is 100 nodes: a hundred aliases of it repeat exactly the
    bound, one more is over."""
    assert ALIASED_MOST == 10_000
    items = ", ".join(["x"] * 99)
    more = "".join("- *a\n" for _ in range(times))
    found = of_connections(tmp_path, f"connections:\n- &a [{items}]\n{more}")
    over = "connections.yaml: its aliases repeat more than 10000 nodes"
    assert (over in found) is not taken


def test_an_ordinary_alias_is_read(tmp_path: Path) -> None:
    """The pair: a value written once and used twice, a key twice in none."""
    write_set(tmp_path)
    (tmp_path / "connections.yaml").write_text(
        "connections:\n"
        "  c1: &one\n"
        "    type: fakeagent\n"
        "    enabled: true\n"
        "    params: {account: acc-1}\n"
        "    health: &h {failures: 3, retry_s: 60}\n"
        "    attempt: {lifetime_s: 900, per_minute: 60}\n"
        "    reconcile: {first_s: 60, every_s: 30}\n"
        "  c2: *one\n"
        "  c3: {<<: *one, enabled: false}\n"
    )
    assert sorted(read_set(tmp_path, AGENTS).connections) == ["c1", "c2", "c3"]


def test_a_key_twice_behind_an_alias_is_still_found(tmp_path: Path) -> None:
    text = "connections:\n  c1: &a {x: 1, x: 2}\n  c2: *a\n"
    assert of_connections(tmp_path, text) == [
        "connections.yaml: a key twice in one mapping: ['x']"
    ]
