"""The models of the configuration package: connections and profiles.

Three layers (TZ 10.2): the type of an agent is code (``app.agents.interface``);
a connection and a profile are data, the files of the package ``velpay-config``
(contract for products 1.3), checked here:

* ``connections.yaml`` -- ``connections: {<id>: {type, enabled, params,
  health, attempt}}``: a merchant account of an agent; ``params`` is checked
  by the schema of the agent's type, never here; ``health`` -- when it is
  unhealthy and tried again; ``attempt`` -- how long an attempt to pay lives
  at the agent and how many new ones it takes a minute; no secret is in it
  (TZ 3.7);
* ``profiles/<label>.yaml`` -- the money rules of one jurisdiction: its
  ``currency`` and its ``channels``. A channel is a method of payment, not an
  agent (contract 4.7): an opaque ``id``, a ``kind`` of a closed list, its
  ``direction``, the ``connection`` and the agent's ``method`` it goes
  through, its ``limits`` and its ``fee`` (contract 4.8).

Every field is required and no money rule has a default (par0 3, TZ 6.3,
6.6): a zero fee is written ``percent: "0"``, ``fixed: 0``; no maximum is
written ``max: null``. ``limits`` bound the amount charged -- the invoice's
amount with its fee, what the agent sees (TZ 6.6); the limits of the
contract's ``GET /v1/profile``, by the invoice's amount, are computed from
them. The models are strict: ``1.5`` is not the string ``"1.5"`` and ``true``
is not ``1``. An unknown field is refused.
"""

from typing import Annotated, Literal, Self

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


class Attempt(_Closed):
    """How long an attempt to pay lives at the agent (TZ 13.13, DM-260): the
    adapter gives the agent this number with the payment, and the core
    expires a pending attempt the agent does not know after it. How many new
    attempts -- orders at the agent -- the connection takes in any 60
    seconds (DM-315): over it the page is refused before the agent is
    called. Properties of the merchant account -- no default (TZ 3.6)."""

    lifetime_s: int = Field(ge=1, description="seconds an attempt lives at the agent")
    per_minute: int = Field(
        ge=1, description="new orders at the agent in any 60 seconds, at most"
    )


class Connection(_Closed):
    """A merchant account of an agent. Its identifier is its key in
    ``connections``."""

    type: Ident = Field(description="the type of the agent: an adapter's name")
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


class Connections(_Closed):
    """``connections.yaml``."""

    connections: dict[Ident, Connection]


class Limits(_Closed):
    """The amounts charged a channel takes, in minor units of the profile's
    currency (TZ 6.6)."""

    min: int = Field(ge=1)
    max: int | None = Field(ge=1, description="null: no maximum")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.max is not None and self.max < self.min:
            raise ValueError("max is less than min")
        return self


class Fee(_Closed):
    """The fee of a channel (contract 4.8): amount x percent / 100 + fixed,
    rounded up to a minor unit."""

    percent: Annotated[str, StringConstraints(pattern=PERCENT_PATTERN)]
    fixed: int = Field(ge=0, description="minor units of the profile's currency")
    payer: Literal["person"]


class Channel(_Closed):
    """A method of payment of a profile (contract 4.7)."""

    id: Ident = Field(description="opaque and stable; no word of an agent")
    kind: Kind
    direction: Literal["topup"]
    connection: Ident = Field(description="a key of connections")
    method: Ident = Field(description="a method the connection's agent declares")
    limits: Limits
    fee: Fee


class Profile(_Closed):
    """``profiles/<label>.yaml``: the label is the file's name."""

    currency: Annotated[str, StringConstraints(pattern=CURRENCY_PATTERN)]
    channels: list[Channel]

    @field_validator("currency")
    @classmethod
    def _money(cls, currency: str) -> str:
        if not is_money(currency):
            raise ValueError(f"{currency} is no money currency of ISO 4217")
        return currency

    @field_validator("channels")
    @classmethod
    def _unique(cls, channels: list[Channel]) -> list[Channel]:
        ids = [channel.id for channel in channels]
        twice = sorted({i for i in ids if ids.count(i) > 1})
        if twice:
            raise ValueError(f"a channel id twice: {twice}")
        return channels


class PackageManifest(_Closed):
    """``primer-package.yaml`` of the package, read by velpay too: the machine
    checks it against the product's range, velpay against what it reads."""

    schema_: Literal[1] = Field(alias="schema")
    contract: Annotated[str, StringConstraints(pattern=PACKAGE_CONTRACT_PATTERN)]
