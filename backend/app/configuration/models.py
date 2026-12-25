"""The models of the configuration package: connections and profiles.

Three layers (TZ 10.2), each a file of the package ``velpay-config`` (contract
for products 1.3). The type of an agent -- ``agents/<type>.yaml`` and the
bodies that show its table of money and its refusals of an order,
``agents/<type>.samples.yaml`` (DM-371, DM-392, TZ 10.1) -- has the
form of the bricks (``app.agents.registry.AGENT_FILE``, ``SAMPLES_FILE``). A
connection and a profile are checked here:

* ``connections.yaml`` -- ``connections: {<id>: {type, enabled, params,
  health, attempt, reconcile}}``: a merchant account of an agent; ``params`` is checked
  by the schema of the agent's type, never here; ``health`` -- when it is
  unhealthy and tried again; ``attempt`` -- how long an attempt to pay lives
  at the agent and how many new ones it takes a minute; ``reconcile`` -- how
  often the agent is asked of its payments; no secret is in it
  (TZ 3.7);
* ``profiles/<label>.yaml`` -- one jurisdiction: its ``currency`` and its
  ``channels`` (``PackageProfile``). A channel is a method of payment, not an
  agent (contract 4.7): an opaque ``id``, a ``kind`` of a closed list, its
  ``direction``, the ``connection`` and the agent's ``method`` it goes
  through (``PackageChannel``). Its numbers -- the fee and the limits -- are
  not the package's: they are the instance's passport's, the parameter
  ``VELPAY_CHANNEL_TARIFFS`` by channel ``id`` (the owner, 2026-12-20;
  DM-330, ``app.channel_tariffs``). A package that still carries ``limits``
  or ``fee`` is of a wrong form: one source of a tariff, never two (TZ 3.6).

The models of the start (``Channel``, ``Profile``) are a channel of the
package with its tariff, built by ``app.configuration.loader.resolve`` for
each channel whose tariff is of the form: what the price, the page and
``GET /v1/profile`` read. No money rule has a default (par0 3, TZ 6.3,
6.6): a zero fee is ``percent "0"``, ``fixed 0``; no maximum is ``max
None``. ``limits`` bound the amount charged -- the invoice's amount with its
fee, what the agent sees (TZ 6.6); the limits of the contract's ``GET
/v1/profile``, by the invoice's amount, are computed from them. ``payer`` is
``person`` -- a rule of the code, the owner's decision (TZ 6.4), not data
of an instance. The models are strict: ``1.5`` is not the string ``"1.5"``
and ``true`` is not ``1``. An unknown field is refused.
"""

from typing import Annotated, Final, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.iso4217 import is_money

IDENT_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,62}$"
Ident = Annotated[str, StringConstraints(pattern=IDENT_PATTERN)]
"""An identifier of a connection, a channel or a method: opaque and plain."""

Kind = Literal["card", "apple_pay", "google_pay", "qr"]
"""The closed list of a channel's kind (contract 4.7); it grows within /v1."""

PERCENT_PATTERN = r"^(0|[1-9][0-9]?)(\.[0-9]{1,4})?$"
"""A percent as a decimal string: 0 <= percent < 100, at most 4 decimals."""

CURRENCY_PATTERN = r"^[A-Z]{3}$"
"""An ISO 4217 code in letters; it must be a money currency of the table of
``app.iso4217`` too (DM-257)."""

PACKAGE_CONTRACT_PATTERN = r"^1\.[0-9]+$"
"""The versions of the package contract this velpay reads: 1.x (contract for
products 1.3; the product's range is >=1.0,<2)."""


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Health(_Closed):
    """When a connection is unhealthy and when it is tried again (TZ 10.8,
    DM-258): after ``failures`` errors in a row of its calls its channels are
    hidden; every ``retry_s`` seconds after that one call of service tries it
    again. A property of the merchant account, given for each connection --
    no default."""

    failures: int = Field(ge=1, description="errors in a row that make it unhealthy")
    retry_s: int = Field(ge=1, description="seconds between tries of an unhealthy one")


MIN_LIFETIME_S: Final = 20
"""The least ``attempt.lifetime_s`` (DM-331): twice the core's timeout of
``create_payment`` (``app.agents.boundary.TIMEOUTS``, 10 s; an agent's type
may only lower it) -- the call and a choice made again. Shorter, the action
of an attempt whose call took its whole timeout would end before it was
written (``ck_payment_actions_expires_at``): an error of the page and an
order at the agent nobody pays. A number, not the import of the timeout:
``boundary`` reads these models; a test binds the two."""


class Attempt(_Closed):
    """How long an attempt to pay lives at the agent (TZ 13.13, DM-260): the
    adapter gives the agent this number with the payment, and the core
    expires a pending attempt the agent does not know after it. How many new
    attempts -- orders at the agent -- the connection takes in any 60
    seconds (DM-315): over it the page is refused before the agent is
    called. Properties of the merchant account -- no default (TZ 3.6). The
    lifetime is at least 20 seconds: twice the core's timeout of a call of
    the agent (DM-331)."""

    lifetime_s: int = Field(
        ge=MIN_LIFETIME_S,
        description="seconds an attempt lives at the agent, at least twice the"
        " core's timeout of a call of the agent",
    )
    per_minute: int = Field(
        ge=1, description="new orders at the agent in any 60 seconds, at most"
    )


class Reconcile(_Closed):
    """How often the agent is asked of the payments started on the connection
    (DM-371): a payment whose status has not changed for ``first_s`` is asked,
    then once every ``every_s`` until its end; the asks of a payment at an
    unpaid end keep to ``every_s`` too. A property of the merchant account --
    what its agent lets it ask -- with no default. ``every_s`` is at least 30:
    no faster than velpay ever looked; ``first_s`` at least 20: past the
    longest creation, twice its timeout."""

    first_s: int = Field(ge=20, description="seconds before the first question")
    every_s: int = Field(ge=30, description="seconds between questions")


class Connection(_Closed):
    """A merchant account of an agent. Its identifier is its key in
    ``connections``."""

    type: Ident = Field(description="the type of the agent: a file agents/<type>.yaml")
    enabled: bool = Field(
        description="false switches the connection off (TZ 10.10): its channels"
        " are not offered to new payments; its secrets are still needed while"
        " payments started on it are not finished"
    )
    params: dict[str, JsonValue] = Field(
        description="checked by the schema the agent's type declares"
    )
    health: Health
    attempt: Attempt
    reconcile: Reconcile


class Connections(_Closed):
    """``connections.yaml``."""

    connections: dict[Ident, Connection]


class Limits(_Closed):
    """The amounts charged a channel takes, in minor units of the profile's
    currency (TZ 6.6): of the start, from the channel's tariff."""

    min: int = Field(ge=1)
    max: int | None = Field(ge=1, description="null: no maximum")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.max is not None and self.max < self.min:
            raise ValueError("max is less than min")
        return self


class Fee(_Closed):
    """The fee of a channel (contract 4.8): amount x percent / 100 + fixed,
    rounded up to a minor unit; of the start, from the channel's tariff."""

    percent: Annotated[str, StringConstraints(pattern=PERCENT_PATTERN)]
    fixed: int = Field(ge=0, description="minor units of the profile's currency")
    payer: Literal["person"]


class PackageChannel(_Closed):
    """A method of payment of a profile of the package (contract 4.7): its
    structure; its numbers are the passport's (DM-330)."""

    id: Ident = Field(description="opaque and stable; no word of an agent")
    kind: Kind
    direction: Literal["topup"]
    connection: Ident = Field(description="a key of connections")
    method: Ident = Field(description="a method the connection's agent declares")


class Channel(PackageChannel):
    """A channel of the start: the package's with its tariff (DM-330)."""

    limits: Limits
    fee: Fee


def _money(currency: str) -> str:
    if not is_money(currency):
        raise ValueError(f"{currency} is no money currency of ISO 4217")
    return currency


def _unique[T: PackageChannel](channels: list[T]) -> list[T]:
    ids = [channel.id for channel in channels]
    twice = sorted({i for i in ids if ids.count(i) > 1})
    if twice:
        raise ValueError(f"a channel id twice: {twice}")
    return channels


class PackageProfile(_Closed):
    """``profiles/<label>.yaml``: the label is the file's name."""

    currency: Annotated[str, StringConstraints(pattern=CURRENCY_PATTERN)]
    channels: list[PackageChannel]

    _money = field_validator("currency")(staticmethod(_money))
    _unique = field_validator("channels")(staticmethod(_unique))


class Profile(_Closed):
    """The profile of the start: the channels whose tariff is of the form,
    in the package's order (DM-330)."""

    currency: Annotated[str, StringConstraints(pattern=CURRENCY_PATTERN)]
    channels: list[Channel]

    _money = field_validator("currency")(staticmethod(_money))
    _unique = field_validator("channels")(staticmethod(_unique))


class PackageManifest(_Closed):
    """``primer-package.yaml`` of the package, read by velpay too: the machine
    checks it against the product's range, velpay against what it reads."""

    schema_: Literal[1] = Field(alias="schema")
    contract: Annotated[str, StringConstraints(pattern=PACKAGE_CONTRACT_PATTERN)]
