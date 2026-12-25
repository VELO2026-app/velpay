"""The tariffs of the channels, read once at the start (DM-330; TZ 6.3, 6.6).

The structure -- agents, connections, the channels of a profile -- is the
package ``velpay-config``'s; the numbers of each channel are the instance's
passport's: one parameter, ``VELPAY_CHANNEL_TARIFFS``, a JSON object, a key
per channel ``id`` of the profile, its value an object of strings (the
owner, 2026-12-20; the form of the line DM, 2026-12-20):

* ``percent`` -- the percent of the fee, a decimal: ``0 <= p < 100``, at most
  four decimals (``"2.5"``);
* ``fixed`` -- the fixed part of the fee, ``min`` -- the least amount
  charged, ``max`` -- the largest, or ``""``: no maximum. Each a decimal in
  the major units of the profile's currency (``"5.00"``), turned into its
  minor units by the decimals of the currency (ISO 4217): more decimals
  written than the currency has is not of the form, and so is a negative,
  ``min`` of zero, ``min`` above ``max``, an amount over what the database
  holds, a field more or a field less.

A channel whose tariff is of the form is priced (``Channel`` of
``app.configuration.models``); every other is not offered, and said
explicitly and loudly -- a line ``error`` at every start and
``details.tariffs`` of ``/health``, names alone, never a number (the numbers
are not secret: the product reads them in ``GET /v1/profile``): ``missing``
-- a channel on an enabled connection with no tariff, no default (TZ 3.6);
``malformed`` -- a tariff not of the form; ``extra`` -- a tariff of a
channel the profile does not have, never read: named if its name has the form
of a channel's, else counted (``unnamed``, DM-409: a name of any length or
with a line end would drop every line of ``warnings``); ``unreadable`` -- the
parameter is not JSON of an object, or holds a key twice at any depth
(``app.strict_json``, DM-409: money that can be read two ways is not read),
and no channel is priced (``no_method``, TZ 5.5). A fault of one channel
never takes the instance down, nor the whole parameter (TZ 10.12); never a
check of ``/health`` either: ``/ready`` stays green. A channel on a
switched-off connection with no tariff is not ``missing``: it is offered to
nobody anyway (TZ 10.10).

A tariff changes by a restart of velpay (the machine's "Apply on the
server"): an attempt keeps the amount charged and the fee it was created
with, and the callback and the reconciliation are compared with the
attempt's, never with a price of now (``app.settle``, TZ 10.9).
"""

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final

from pydantic import JsonValue

from app import strict_json
from app.configuration.models import IDENT_PATTERN, PERCENT_PATTERN, Fee, Limits
from app.iso4217 import minor_units
from app.models import BIGINT_MAX

logger = logging.getLogger(__name__)

FIELDS: Final = ("percent", "fixed", "min", "max")
"""The fields of a tariff, each required."""

AMOUNT: Final = re.compile(r"(0|[1-9][0-9]*)(\.([0-9]+))?")
"""An amount in major units, written plainly: no sign, no exponent."""

PERCENT: Final = re.compile(PERCENT_PATTERN)
CHANNEL: Final = re.compile(IDENT_PATTERN)


@dataclass(frozen=True)
class Read:
    """The parameter as read: the tariffs by channel, or ``unreadable``."""

    entries: Mapping[str, object]
    unreadable: bool


def read(text: str) -> Read:
    """The tariffs of ``text``; none and ``unreadable`` for a text that is
    not JSON of an object -- empty (no parameter at all, ``app.config``), a
    list, a string, a key twice, not JSON. A tariff of any form is kept for
    ``priced``."""
    try:
        found = strict_json.loads(text)
    except ValueError:  # not JSON, a key twice, nested too deep
        return Read(entries={}, unreadable=True)
    if not isinstance(found, dict):
        return Read(entries={}, unreadable=True)
    return Read(entries=found, unreadable=False)


def _amount(name: str, text: str, digits: int) -> int | str:
    """``text`` in minor units, or the problem of ``name``."""
    match = AMOUNT.fullmatch(text)
    if match is None:
        return f"{name}: not an amount"
    if len(match.group(3) or "") > digits:
        return f"{name}: more decimals than the currency has"
    value = int(Decimal(text).scaleb(digits))
    if value > BIGINT_MAX:
        return f"{name}: over the largest amount"
    return value


def priced(entry: object, currency: str) -> tuple[Fee, Limits] | list[str]:
    """The fee and the limits of a tariff in the minor units of
    ``currency``, or its problems: the field and the kind, never a value."""
    if not isinstance(entry, dict) or not all(
        isinstance(value, str) for value in entry.values()
    ):
        return ["(the tariff): not an object of strings"]
    problems = [f"{name}: missing" for name in FIELDS if name not in entry]
    problems += [f"{name}: extra_forbidden" for name in entry if name not in FIELDS]
    if problems:
        return problems
    digits = minor_units(currency)
    if digits is None:  # the profile's currency is checked by the package
        return [f"(the tariff): {currency} is no money currency"]
    if PERCENT.fullmatch(entry["percent"]) is None:
        problems.append("percent: not a percent below 100 of at most 4 decimals")
    fixed = _amount("fixed", entry["fixed"], digits)
    least = _amount("min", entry["min"], digits)
    most = None if entry["max"] == "" else _amount("max", entry["max"], digits)
    problems += [found for found in (fixed, least, most) if isinstance(found, str)]
    if least == 0:
        problems.append("min: not above zero")
    if isinstance(least, int) and isinstance(most, int) and most < least:
        problems.append("max: less than min")
    if (
        problems
        or isinstance(fixed, str)
        or isinstance(least, str)
        or isinstance(most, str)
    ):
        return problems
    return (
        Fee(percent=entry["percent"], fixed=fixed, payer="person"),
        Limits(min=least, max=most),
    )


@dataclass
class TariffsState:
    """What was found in the tariffs of the channels, for ``/health`` and the
    log: ``unreadable`` -- the parameter is not JSON of an object; ``extra``
    -- tariffs of channels the profile does not have, by name; ``unnamed`` --
    how many more have no name of a channel's form; ``missing`` -- channels
    on enabled connections with no tariff; ``malformed`` -- channels whose
    tariff is not of the form, each with its problems (the field and the
    kind, never a value)."""

    unreadable: bool = False
    extra: set[str] = field(default_factory=set)
    unnamed: int = 0
    missing: set[str] = field(default_factory=set)
    malformed: dict[str, list[str]] = field(default_factory=dict)

    def surplus(self, name: str) -> None:
        """A tariff of a channel the profile does not have."""
        if CHANNEL.fullmatch(name) is None:
            self.unnamed += 1
        else:
            self.extra.add(name)

    def details(self) -> dict[str, JsonValue]:
        """``details.tariffs`` of ``/health``: identifiers alone."""
        return {
            "unreadable": self.unreadable,
            "extra": [*sorted(self.extra)],
            "unnamed": self.unnamed,
            "missing": [*sorted(self.missing)],
            "malformed": [*sorted(self.malformed)],
        }

    def log(self) -> None:
        """The lines of the start, each an ``error``: one for a parameter not
        readable, one per channel extra, missing or of a wrong form, one for
        all the tariffs whose name is no channel's."""
        if self.unreadable:
            logger.error(
                "the tariffs of the channels are not readable",
                extra={"event": "tariffs.unreadable", "ctx": {}},
            )
        for ident in sorted(self.extra):
            logger.error(
                "%s: a tariff of a channel the profile does not have",
                ident,
                extra={"event": "tariffs.extra", "ctx": {"channel": ident}},
            )
        if self.unnamed:
            logger.error(
                "%d tariffs are not named as a channel",
                self.unnamed,
                extra={
                    "event": "tariffs.extra_unnamed",
                    "ctx": {"count": self.unnamed},
                },
            )
        for ident in sorted(self.missing):
            logger.error(
                "%s: no tariff for a channel of the profile",
                ident,
                extra={"event": "tariffs.missing", "ctx": {"channel": ident}},
            )
        for ident, problems in sorted(self.malformed.items()):
            logger.error(
                "%s: the tariff is not of the form",
                ident,
                extra={
                    "event": "tariffs.malformed",
                    "ctx": {"channel": ident, "problems": [*problems]},
                },
            )
