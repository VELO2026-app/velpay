"""The sum to charge (DM-257): the socket of conversion, the fee rounded up,
the limits of a channel by the amount charged and by the invoice's amount.

Every expected number is written out as a literal, worked by hand, not by
the functions under test (par0 9).
"""

import pytest

from app.configuration.models import Channel, Fee, Limits, Profile
from app.models import BIGINT_MAX
from app.pricing import (
    ConversionError,
    channel_limits,
    charge,
    convert,
    fee,
    profile_limits,
    quotes,
)
from app.pricing import Limits as InvoiceLimits


def _fee(percent: str, fixed: int = 0) -> Fee:
    return Fee(percent=percent, fixed=fixed, payer="person")


def _channel(
    ident: str,
    percent: str = "0",
    fixed: int = 0,
    low: int = 1,
    high: int | None = None,
    connection: str = "c1",
) -> Channel:
    return Channel(
        id=ident,
        kind="card",
        direction="topup",
        connection=connection,
        method="m-card",
        limits=Limits(min=low, max=high),
        fee=_fee(percent, fixed),
    )


def _profile(*channels: Channel) -> Profile:
    return Profile(currency="EUR", channels=list(channels))


# -- the fee ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "percent", "fixed", "expected"),
    [
        (333, "1.5", 0, 5),  # 4.995 -> 5: up, never to the nearest
        (10_000, "1.5", 0, 150),  # exact: nothing to round
        (10_001, "1.5", 0, 151),  # 150.015 -> 151
        (1, "0.0001", 0, 1),  # the least share is a whole minor unit
        (100, "0", 0, 0),  # a zero fee, written out
        (100, "0", 250, 250),
        (333, "1.5", 250, 255),
        (10**15, "99.9999", 0, 999_999_000_000_000),
    ],
)
def test_the_fee_is_rounded_up_to_a_minor_unit(
    amount: int, percent: str, fixed: int, expected: int
) -> None:
    assert fee(amount, _fee(percent, fixed)) == expected
    assert charge(amount, _fee(percent, fixed)) == amount + expected


# -- conversion ----------------------------------------------------------------------


def test_conversion_is_the_identity_for_one_currency() -> None:
    assert convert(50_000, "EUR", "EUR") == 50_000
    assert convert(7, "JPY", "JPY") == 7


@pytest.mark.parametrize(
    ("source", "target"), [("EUR", "USD"), ("XTS", "XTS"), ("EUR", "ABC")]
)
def test_any_other_pair_has_no_rule(source: str, target: str) -> None:
    """Phase 1: no rules of conversion (TZ 6.2); a code that is no money
    converts to nothing."""
    with pytest.raises(ConversionError):
        convert(100, source, target)


# -- the channels that take an amount -------------------------------------------


def test_the_channels_that_take_an_amount_with_their_charge() -> None:
    """50 000: the card 1.5% charges 50 750 (fee 750); the second, +250 from
    50 000 on, charges 50 250; the third ends at 40 000."""
    profile = _profile(
        _channel("card", "1.5", 0, 100, 1_000_000),
        _channel("qr", "0", 250, 50_000, None),
        _channel("small", "0", 0, 1, 40_000),
    )
    found = quotes(50_000, "EUR", profile, {"c1"})
    assert [(q.channel.id, q.fee, q.charge) for q in found] == [
        ("card", 750, 50_750),
        ("qr", 250, 50_250),
    ]


@pytest.mark.parametrize(
    ("amount", "taken"),
    [
        (97, False),  # 97 + 2 = 99 < 100
        (98, True),  # 98 + 2 = 100: the minimum itself
        (985_221, True),  # 985 221 + 14 779 = 1 000 000: the maximum itself
        (985_222, False),  # 1 000 001
    ],
)
def test_a_channel_s_limits_bound_the_amount_charged(amount: int, taken: bool) -> None:
    """TZ 6.6: the limits compare with the charge, not with the invoice."""
    profile = _profile(_channel("card", "1.5", 0, 100, 1_000_000))
    assert bool(quotes(amount, "EUR", profile, {"c1"})) is taken


def test_no_maximum_takes_any_amount_that_can_be_charged() -> None:
    profile = _profile(_channel("qr", "0", 250, 50_000, None))
    assert quotes(BIGINT_MAX - 250, "EUR", profile, {"c1"})[0].charge == BIGINT_MAX
    assert quotes(BIGINT_MAX - 249, "EUR", profile, {"c1"}) == []  # past bigint


def test_a_channel_on_a_connection_not_available_takes_nothing() -> None:
    """The available connections are a parameter (the health of DM-258)."""
    profile = _profile(_channel("card"), _channel("other", connection="c2"))
    assert [q.channel.id for q in quotes(500, "EUR", profile, {"c2"})] == ["other"]
    assert quotes(500, "EUR", profile, set()) == []


def test_another_currency_takes_no_channel() -> None:
    with pytest.raises(ConversionError):
        quotes(500, "USD", _profile(_channel("card")), {"c1"})


# -- the limits by the invoice's amount ---------------------------------------------


def test_a_channel_s_limits_by_the_invoice_s_amount() -> None:
    """Card 1.5%, 100 .. 1 000 000 charged: invoices 98 .. 985 221 (see the
    neighbours in test_a_channel_s_limits_bound_the_amount_charged)."""
    found = channel_limits(_channel("card", "1.5", 0, 100, 1_000_000))
    assert found == InvoiceLimits(98, 985_221)


def test_the_step_of_rounding() -> None:
    """At 50% the charges are 2, 3, 5, 6, 8: a minimum of 4 is never charged
    exactly -- the least invoice is 3 (charge 5); a maximum of 7 -- the
    largest is 4 (charge 6)."""
    assert channel_limits(_channel("x", "50", 0, 4, 7)) == InvoiceLimits(3, 4)


def test_no_maximum_is_none() -> None:
    assert channel_limits(_channel("qr", "0", 250, 50_000)) == InvoiceLimits(
        49_750, None
    )


def test_a_channel_that_takes_no_amount() -> None:
    """A fixed fee above the maximum: nothing can be charged within it."""
    assert channel_limits(_channel("x", "0", 500, 1, 400)) is None


def test_the_profile_s_limits() -> None:
    """The least of the minimums and the largest of the maximums; a channel
    with no maximum makes it ``None``; no available channel -- ``None``."""
    card = _channel("card", "1.5", 0, 100, 1_000_000)
    small = _channel("small", "0", 0, 10, 40_000)
    qr = _channel("qr", "0", 250, 50_000)
    assert profile_limits(_profile(card, small), {"c1"}) == InvoiceLimits(10, 985_221)
    assert profile_limits(_profile(card, qr), {"c1"}) == InvoiceLimits(98, None)
    assert profile_limits(_profile(card), set()) is None
    assert profile_limits(_profile(), {"c1"}) is None
