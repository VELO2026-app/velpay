"""The tariffs of the channels: one parameter of the passport, by channel id
(DM-330; TZ 3.6, 6.3, 6.5, 6.6, 10.6, 10.9).

The structure of a channel is the package's; its fee and limits are the
row of ``VELPAY_CHANNEL_TARIFFS`` under its ``id`` -- strings in the major
units of the profile's currency. A channel with no row on an enabled
connection, or with a row of a wrong form, is not offered and said loudly
(a line ``error``, ``details.tariffs``), the others work; a row of a channel
the profile does not have is said and never read; a parameter not readable
offers nothing. A tariff changes by a restart: the product is told
(``profile.changed``), an attempt keeps the amount it was created with.

The expected amounts are written as the consumer gets them: minor units in
the profile, the agent's amount in the callback.
"""

import json
import logging
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents.interface import PageAction
from app.channel_tariffs import priced, read
from app.configuration.loader import ActiveProfile, read_set, resolve
from app.configuration.models import Fee, Limits
from app.main import create_app
from app.models import BIGINT_MAX
from app.profile import body
from tests.conftest import (
    TEST_ENV,
    client_for,
    make_settings,
    package_tariffs,
    query_scalar,
)
from tests.fakes import AGENTS, channel, connection, profile, script, write_set
from tests.test_callback import REPLY, call, verified
from tests.test_callback import attempt as start_attempt
from tests.test_invoice_page import CARD, NOW, token
from tests.test_profile import AUTH, app_on, published

NO_ALARM = {
    "unreadable": False,
    "extra": [],
    "unnamed": 0,
    "missing": [],
    "malformed": [],
}
ROW = {"percent": "1.5", "fixed": "0.00", "min": "1.00", "max": "10000.00"}
"""The row of ``CARD`` (tests.test_invoice_page): 1.5 %, limits 100 and
1 000 000 cents."""
CARD_FEE = Fee(percent="1.5", fixed=0, payer="person")
CARD_LIMITS = Limits(min=100, max=1_000_000)
NOT_A_PERCENT = ["percent: not a percent below 100 of at most 4 decimals"]
NOT_AN_OBJECT = ["(the tariff): not an object of strings"]


def lines(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str, object]]:
    return [
        (r.levelname, getattr(r, "event", ""), getattr(r, "ctx", None))
        for r in caplog.records
        if getattr(r, "event", "").startswith("tariffs.")
    ]


# -- the reading -------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["", "[not, json", "[]", '"a string"', "42", "null", "{"],
    ids=["empty", "not json", "a list", "a string", "a number", "null", "cut"],
)
def test_a_text_not_of_an_object_is_unreadable(text: str) -> None:
    """Empty -- the parameter not given at all (app.config) -- or not JSON
    of an object: no row, ``unreadable``."""
    found = read(text)
    assert found.unreadable is True
    assert dict(found.entries) == {}


def test_an_object_is_read_row_by_row_of_any_form() -> None:
    found = read(json.dumps({"card": ROW, "qr": "x"}))
    assert found.unreadable is False
    assert dict(found.entries) == {"card": ROW, "qr": "x"}


# -- a row -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("row", "currency", "fee", "limits"),
    [
        (ROW, "EUR", CARD_FEE, CARD_LIMITS),
        (
            {"percent": "2.5", "fixed": "5.00", "min": "1", "max": ""},
            "EUR",
            Fee(percent="2.5", fixed=500, payer="person"),
            Limits(min=100, max=None),
        ),
        (
            {"percent": "0", "fixed": "0", "min": "0.01", "max": "0.01"},
            "UAH",
            Fee(percent="0", fixed=0, payer="person"),
            Limits(min=1, max=1),
        ),
        (
            {"percent": "99.9999", "fixed": "5", "min": "1", "max": "100"},
            "JPY",
            Fee(percent="99.9999", fixed=5, payer="person"),
            Limits(min=1, max=100),
        ),
        (
            {"percent": "0.0001", "fixed": "1.234", "min": "0.001", "max": ""},
            "KWD",
            Fee(percent="0.0001", fixed=1234, payer="person"),
            Limits(min=1, max=None),
        ),
    ],
    ids=["the card", "no maximum", "a zero fee", "no decimals", "three decimals"],
)
def test_a_row_of_the_form_is_its_fee_and_limits_in_minor_units(
    row: dict[str, str], currency: str, fee: Fee, limits: Limits
) -> None:
    """Major units by the decimals of the currency (ISO 4217); a zero fee is
    written ``"0"``, no maximum ``""``; the payer is ``person`` (TZ 6.4)."""
    assert priced(row, currency) == (fee, limits)


def _with(**changed: object) -> dict[str, object]:
    found: dict[str, object] = {**ROW, **changed}
    return {key: value for key, value in found.items() if value is not None}


@pytest.mark.parametrize(
    ("row", "problems"),
    [
        (_with(percent="100"), NOT_A_PERCENT),
        (_with(percent="-1"), NOT_A_PERCENT),
        (_with(percent="01"), NOT_A_PERCENT),
        (_with(percent="1.23456"), NOT_A_PERCENT),
        (_with(percent="1,5"), NOT_A_PERCENT),
        (_with(percent=""), NOT_A_PERCENT),
        (_with(fixed="-1"), ["fixed: not an amount"]),
        (_with(fixed="1e2"), ["fixed: not an amount"]),
        (_with(fixed="+1"), ["fixed: not an amount"]),
        (_with(fixed=" 1"), ["fixed: not an amount"]),
        (_with(fixed=""), ["fixed: not an amount"]),
        (_with(fixed="01"), ["fixed: not an amount"]),
        (_with(fixed="0.555"), ["fixed: more decimals than the currency has"]),
        (_with(min="0"), ["min: not above zero"]),
        (_with(min="0.00"), ["min: not above zero"]),
        (_with(min="2.00", max="1.00"), ["max: less than min"]),
        (_with(max="1.001"), ["max: more decimals than the currency has"]),
        (_with(max=str(BIGINT_MAX)), ["max: over the largest amount"]),
        (_with(max=None), ["max: missing"]),
        (_with(percent=None, fixed=None), ["percent: missing", "fixed: missing"]),
        (_with(payer="person"), ["payer: extra_forbidden"]),
        (_with(fixed=5), NOT_AN_OBJECT),
        ({**ROW, "min": None}, NOT_AN_OBJECT),
        ("1.5", NOT_AN_OBJECT),
        ([ROW], NOT_AN_OBJECT),
        ({**ROW, "fixed": {"x": "1"}}, NOT_AN_OBJECT),
    ],
)
def test_a_row_of_another_form_says_why_without_a_number(
    row: object, problems: list[str]
) -> None:
    """Each problem is the field and the kind; no number of the row in it --
    the rule's own numbers (100, 4) aside."""
    found = priced(row, "EUR")
    assert found == problems
    assert isinstance(found, list)
    for problem in found:
        said = problem.split(":", 1)[1].replace("100", "").replace(" 4 ", " ")
        assert not any(char.isdigit() for char in said), problem


def test_more_decimals_than_the_currency_counts_what_is_written() -> None:
    """``"5.0"`` is one decimal more than the yen has, whatever its value."""
    assert priced(_with(fixed="5.0", min="1", max="100"), "JPY") == [
        "fixed: more decimals than the currency has"
    ]


# -- the profile of the start ------------------------------------------------------


def active(
    tmp_path: Path, rows: dict[str, object], unreadable: bool = False
) -> ActiveProfile:
    """``card`` on the enabled ``c1``, ``qr`` on the switched-off ``c2``;
    the rows given as the parameter would give them."""
    write_set(
        tmp_path,
        {"c1": connection(), "c2": connection(enabled=False)},
        {
            "p1": profile(
                channel(fee=None, limits=None),
                channel(
                    id="qr",
                    kind="qr",
                    method="m-qr",
                    connection="c2",
                    fee=None,
                    limits=None,
                ),
            )
        },
    )
    return resolve(
        read_set(tmp_path, AGENTS),
        "p1",
        {},
        AGENTS,
        tariffs=rows,
        tariffs_unreadable=unreadable,
    )


@pytest.mark.parametrize(
    ("rows", "priced_ids", "state"),
    [
        ({"card": ROW, "qr": ROW}, ["card", "qr"], NO_ALARM),
        ({"qr": ROW}, ["qr"], {**NO_ALARM, "missing": ["card"]}),
        ({"card": ROW}, ["card"], NO_ALARM),
        ({}, [], {**NO_ALARM, "missing": ["card"]}),
        ({"card": ROW, "zz": ROW}, ["card"], {**NO_ALARM, "extra": ["zz"]}),
        (
            {"card": _with(min="0"), "qr": ROW},
            ["qr"],
            {**NO_ALARM, "malformed": ["card"]},
        ),
        (
            {"card": ROW, "qr": _with(max=None)},
            ["card"],
            {**NO_ALARM, "malformed": ["qr"]},
        ),
    ],
    ids=[
        "every channel",
        "the card without a row",
        "the switched-off one without a row",
        "no row",
        "a row of no channel",
        "the card of another form",
        "the switched-off one of another form",
    ],
)
def test_each_channel_is_priced_by_its_row_alone(
    tmp_path: Path,
    rows: dict[str, object],
    priced_ids: list[str],
    state: dict[str, object],
) -> None:
    """A channel without a row on an enabled connection is ``missing``, one
    on a switched-off connection is not (it is offered to nobody, TZ
    10.10); a row of another form is ``malformed``; a row of no channel is
    ``extra`` -- and every other channel is priced as its row says."""
    found = active(tmp_path, rows)
    assert [each.id for each in found.profile.channels] == priced_ids
    assert found.tariffs.details() == state
    for each in found.profile.channels:
        assert each.limits == CARD_LIMITS
        assert each.fee == CARD_FEE


def test_tariffs_not_readable_price_nothing(tmp_path: Path) -> None:
    found = active(tmp_path, {}, unreadable=True)
    assert found.profile.channels == []
    assert found.tariffs.details() == {
        **NO_ALARM,
        "unreadable": True,
        "missing": ["card"],
    }


def test_the_product_sees_the_tariff_of_the_passport(tmp_path: Path) -> None:
    """``GET /v1/profile``: the fee and the limits of the row, in minor
    units, the payer ``person`` (contract 4.7, 4.8). The least invoice
    charged at least 500: 365 + ceil(9.125) + 125 = 500."""
    rows: dict[str, object] = {
        "card": {"percent": "2.5", "fixed": "1.25", "min": "5.00", "max": ""}
    }
    told = body(active(tmp_path, rows), {"c1"}, AGENTS)
    assert told["channels"] == [
        {
            "id": "card",
            "kind": "card",
            "direction": "topup",
            "min": 365,
            "max": None,
            "fee": {"percent": "2.5", "fixed": 125, "payer": "person"},
        }
    ]


# -- the start of the app ----------------------------------------------------------


def app_of(root: Path, url: str, rows: str) -> Iterator[TestClient]:
    write_set(
        root,
        {"c1": connection()},
        {"p1": profile(channel(fee=None, limits=None))},
    )
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps({"c1": {"key": "k"}}),
            "VELPAY_CHANNEL_TARIFFS": rows,
        }
    )
    yield from client_for(create_app(settings, url, AGENTS, clock=lambda: NOW))


MALFORMED_LINE = (
    "ERROR",
    "tariffs.malformed",
    {"channel": "card", "problems": ["max: more decimals than the currency has"]},
)


@pytest.mark.parametrize(
    ("rows", "state", "said", "offered"),
    [
        (json.dumps({"card": ROW}), NO_ALARM, [], ["card"]),
        (
            json.dumps({}),
            {**NO_ALARM, "missing": ["card"]},
            [("ERROR", "tariffs.missing", {"channel": "card"})],
            [],
        ),
        (
            json.dumps({"card": ROW, "zz": {"percent": "7777.77"}}),
            {**NO_ALARM, "extra": ["zz"]},
            [("ERROR", "tariffs.extra", {"channel": "zz"})],
            ["card"],
        ),
        (
            json.dumps({"card": _with(max="7777.777")}),
            {**NO_ALARM, "malformed": ["card"]},
            [MALFORMED_LINE],
            [],
        ),
        (
            "[7777.77]",
            {**NO_ALARM, "unreadable": True, "missing": ["card"]},
            [
                ("ERROR", "tariffs.unreadable", {}),
                ("ERROR", "tariffs.missing", {"channel": "card"}),
            ],
            [],
        ),
    ],
    ids=["the card", "no row", "a row of no channel", "of another form", "unreadable"],
)
def test_the_start_says_what_it_found_and_goes_on(
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    rows: str,
    state: dict[str, object],
    said: list[tuple[str, str, object]],
    offered: list[str],
) -> None:
    """``details.tariffs`` -- identifiers alone, never a number -- and a line
    ``error`` of each; ``/ready`` stays green: a channel without its tariff
    is not a fault of the instance. The channel is offered by its row
    alone."""
    with caplog.at_level(logging.INFO):
        for client in app_of(tmp_path, migrated_db, rows):
            health = client.get("/health").json()
            ready = client.get("/ready").status_code
            told = client.get("/v1/profile", headers=AUTH).json()
    assert health["details"]["tariffs"] == state
    assert ready == 200
    assert lines(caplog) == said
    assert "7777" not in json.dumps(health)
    assert [each["id"] for each in told["channels"]] == offered


@pytest.mark.parametrize(
    ("given", "state", "offered"),
    [
        ("{}", {**NO_ALARM, "missing": ["card"]}, []),
        (None, NO_ALARM, ["card"]),
    ],
    ids=["{} given", "the package's rows asked for"],
)
def test_an_empty_parameter_is_empty_beside_a_package_with_rows(
    tmp_path: Path,
    migrated_db: str,
    given: str | None,
    state: dict[str, object],
    offered: list[str],
) -> None:
    """Twin EMPTY through the app, with a package of ``write_set`` whose
    ``card`` has its row written: ``{}`` given is ``{}`` -- the card is
    ``missing``, not offered; the pair: the rows asked for by
    ``package_tariffs`` -- the card offered. ``make_settings`` puts nothing
    in place of what a test gives."""
    root = tmp_path / "set"
    write_set(root, {"c1": connection()}, {"p1": profile(CARD)})
    assert json.loads(package_tariffs(root)) == {"card": ROW}
    rows = package_tariffs(root) if given is None else given
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps({"c1": {"key": "k"}}),
            "VELPAY_CHANNEL_TARIFFS": rows,
        }
    )
    assert settings.channel_tariffs == rows
    for client in client_for(
        create_app(settings, migrated_db, AGENTS, clock=lambda: NOW)
    ):
        health = client.get("/health").json()
        told = client.get("/v1/profile", headers=AUTH).json()
    assert health["details"]["tariffs"] == state
    assert [each["id"] for each in told["channels"]] == offered


# -- a change of a tariff ----------------------------------------------------------


def _card(fixed: int) -> dict[str, object]:
    return {**CARD, "fee": {"percent": "1.5", "fixed": fixed, "payer": "person"}}


def test_a_tariff_changed_tells_the_product(migrated_db: str, tmp_path: Path) -> None:
    """A restart with another tariff publishes ``profile.changed`` with the
    new fee; a restart with the same one publishes nothing (TZ 10.6)."""
    for fixed in (0, 0, 100):
        with app_on(
            migrated_db, tmp_path / "set", [_card(fixed)], {"c1": connection()}
        ):
            pass
    facts = published(migrated_db)
    assert len(facts) == 2
    first, second = facts
    assert isinstance(first, dict)
    assert isinstance(second, dict)
    assert [c["fee"]["fixed"] for c in first["channels"]] == [0]
    assert [c["fee"]["fixed"] for c in second["channels"]] == [100]


@pytest.fixture
def started(migrated_db: str, tmp_path: Path) -> uuid.UUID:
    """An attempt started on ``card`` at 1.5 %: 50 000 cents, 750 of fee,
    50 750 charged."""
    with app_on(
        migrated_db, tmp_path / "set", [_card(0)], {"c1": connection()}
    ) as client:
        return start_attempt(client)


def test_an_attempt_keeps_its_amount_through_a_new_tariff(
    migrated_db: str,
    tmp_path: Path,
    started: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The tariff changes by a restart (fixed 0 -> 1.00); the agent's callback
    of the attempt started before, for its 50 750, is applied -- never a
    mismatch: the attempt keeps what went to the agent (TZ 10.9)."""
    assert query_scalar(migrated_db, "SELECT charge FROM payments") == 50_750
    verdict = verified(started, amount=50_750)
    with app_on(
        migrated_db, tmp_path / "set", [_card(100)], {"c1": connection()}
    ) as client:
        script("c1").expect("parse_callback", returns=verdict).expect(
            "callback_reply", returns=REPLY
        )
        status, _ = call(client)
    assert status == 200
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "approved"
    events = [getattr(r, "event", "") for r in caplog.records]
    assert "callback.mismatch" not in events


ATTEMPTS = (
    "SELECT json_agg(json_build_array(id::text, charge, fee, status)"
    " ORDER BY charge) FROM payments"
)


def test_a_live_attempt_of_the_old_tariff_is_not_taken_again(
    migrated_db: str, tmp_path: Path, started: uuid.UUID
) -> None:
    """The pair: the same invoice and channel after the restart -- the live
    attempt was charged 50 750, the new tariff charges 50 850. Told by the
    database, not by the calls of the agent: two attempts -- the old one
    untouched (its charge, its fee, its status), a new one for the new
    amount; an old one taken again would leave one row, of 50 750."""
    before = query_scalar(migrated_db, ATTEMPTS)
    assert before == [[str(started), 50_750, 750, "pending"]]
    with app_on(
        migrated_db, tmp_path / "set", [_card(100)], {"c1": connection()}
    ) as client:
        script("c1").expect(
            "create_payment",
            returns=PageAction(kind="external", url="https://pay.fake-agent.example/n"),
        )
        response = client.post(
            "/v1/page/payment", json={"token": token(), "channel": "card"}
        )
    after = query_scalar(migrated_db, ATTEMPTS)
    assert isinstance(after, list)
    assert len(after) == 2, after
    assert after[0] == [str(started), 50_750, 750, "pending"]
    assert after[1][1:] == [50_850, 850, "pending"]
    assert response.json()["payment"] == after[1][0]
