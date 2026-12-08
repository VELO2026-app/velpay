"""The sum to charge: conversion, the agent's fee, the limits of a channel
(TZ 6.1-6.7, contract 4.7-4.8).

The steps, in their order (TZ 6.1): the invoice's amount -> conversion into
the currency of the profile -> the channel's fee -> the amount charged. Every
amount is a whole number of minor units; no float, anywhere.

* Conversion is a socket: a pair of currencies in, an amount out. In phase 1
  it is the identity -- one currency is itself -- and a pair of two currencies
  is refused: there are no rules of conversion yet (TZ 6.2, 17).
* The fee: ``ceil(amount x percent / 100) + fixed``, ``percent`` the decimal
  string of the profile read as an exact fraction, rounded up to a minor unit
  (TZ 6.5); the person pays it on top (``payer: person``).
* A channel takes an amount when its charge is within the channel's limits
  (TZ 6.6) and fits ``bigint`` -- a charge that cannot be written cannot be
  charged.
* The limits of a channel by the invoice's amount (contract 4.7): the
  charge grows strictly with the amount (one more minor unit of the amount is
  at least one more of the charge), so the least and the largest amount
  whose charge is within the channel's limits are found by bisection; the
  profile's are the least and the largest over its channels.

Which connections are available is a parameter: the enabled ones that are
healthy now (``Connections.available()``, DM-258) -- an unhealthy one's
channels are left out and the limits recomputed without them.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from app.configuration.models import Channel, Fee, Profile
from app.iso4217 import is_money

BIGINT_MAX = 2**63 - 1
"""The largest amount the database holds (``bigint``)."""


class ConversionError(Exception):
    """No rule converts this pair of currencies."""


def convert(amount: int, source: str, target: str) -> int:
    """``amount`` of ``source`` in minor units of ``target``: the identity
    for one money currency; any other pair has no rule yet."""
    if not (is_money(source) and is_money(target)):
        raise ConversionError(f"{source} -> {target}: no money currency")
    if source != target:
        raise ConversionError(f"{source} -> {target}: no rule of conversion")
    return amount


def fee(amount: int, rule: Fee) -> int:
    """The fee on ``amount``: ``ceil(amount x percent / 100) + fixed``."""
    share = Fraction(amount) * Fraction(Decimal(rule.percent)) / 100
    return -(-share.numerator // share.denominator) + rule.fixed


def charge(amount: int, rule: Fee) -> int:
    """The amount charged: the amount and its fee on top (``payer: person``)."""
    return amount + fee(amount, rule)


@dataclass(frozen=True)
class Quote:
    """A channel that takes the amount, with what it charges."""

    channel: Channel
    fee: int
    charge: int


def _within(channel: Channel, charged: int) -> bool:
    limits = channel.limits
    if charged > BIGINT_MAX or charged < limits.min:
        return False
    return limits.max is None or charged <= limits.max


def quotes(
    amount: int, currency: str, profile: Profile, connections: Collection[str]
) -> list[Quote]:
    """The channels of ``profile`` on an available connection that take an
    invoice of ``amount`` in ``currency``, in the profile's order."""
    converted = convert(amount, currency, profile.currency)
    found: list[Quote] = []
    for channel in profile.channels:
        if channel.connection not in connections:
            continue
        charged = charge(converted, channel.fee)
        if _within(channel, charged):
            found.append(Quote(channel, charged - converted, charged))
    return found


def _least(low: int, high: int, ok: Callable[[int], bool]) -> int | None:
    """The least ``a`` in ``[low, high]`` with ``ok(a)``, ``ok`` monotone
    (false, then true); ``None`` if there is none."""
    if low > high or not ok(high):
        return None
    while low < high:
        middle = (low + high) // 2
        if ok(middle):
            high = middle
        else:
            low = middle + 1
    return low


def _largest(low: int, high: int, ok: Callable[[int], bool]) -> int | None:
    """The largest ``a`` in ``[low, high]`` with ``ok(a)``, ``ok`` monotone
    (true, then false); ``None`` if there is none."""
    if low > high or not ok(low):
        return None
    while low < high:
        middle = (low + high + 1) // 2
        if ok(middle):
            low = middle
        else:
            high = middle - 1
    return low


@dataclass(frozen=True)
class Limits:
    """Invoice amounts: the least, and the largest or ``None`` for no
    maximum."""

    min: int
    max: int | None


def channel_limits(channel: Channel) -> Limits | None:
    """The amounts of an invoice the channel takes, by its charge; ``None``
    when it takes none."""
    rule, limits = channel.fee, channel.limits
    ceiling = limits.max if limits.max is not None else BIGINT_MAX
    least = _least(1, BIGINT_MAX, lambda a: charge(a, rule) >= limits.min)
    largest = _largest(1, BIGINT_MAX, lambda a: charge(a, rule) <= ceiling)
    if least is None or largest is None or least > largest:
        return None
    return Limits(least, largest if limits.max is not None else None)


def profile_limits(profile: Profile, connections: Collection[str]) -> Limits | None:
    """The least and the largest invoice with an available channel (contract
    4.7); ``max`` is ``None`` when a channel has no maximum; ``None`` when no
    channel takes any amount."""
    found: Sequence[Limits] = [
        each
        for channel in profile.channels
        if channel.connection in connections
        and (each := channel_limits(channel)) is not None
    ]
    if not found:
        return None
    unlimited = any(each.max is None for each in found)
    caps = [each.max for each in found if each.max is not None]
    largest = None if unlimited else max(caps)
    return Limits(min(each.min for each in found), largest)
