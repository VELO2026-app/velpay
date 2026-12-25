"""Settings of the running backend, read from the environment at start.

Every variable is required but four; a missing, empty or malformed one
stops the start with its name (refusal by default, par0 3). The first is
``VELPAY_PAYMENTS_DIR``: the product connects its Brand to the page or does
not (contract for products 1.5), and with no Brand the page shows its neutral
look -- the owner's decision (TZ 8.3), not a default of money. Given, it is
checked as strictly as the others. The second is
``VELPAY_CONNECTION_SECRETS``: a fault of one connection never takes the
instance down (TZ 10.4, DM-327), so neither a text of a wrong form nor no
variable at all stops the start -- both are "the secrets are not readable",
an alarm of ``/health`` and a line ``error`` of the start
(``app.connection_secrets``). Not given, it is read as the empty text; the
field stays declared, with no default, where ``ci/check_config.py`` checks
that every place names the variable: that is its form, not its value on a
server. The third is ``VELPAY_CHANNEL_TARIFFS`` (DM-330), the same way: a
fault of one channel's tariff, or of the whole parameter, never stops the
start (``app.channel_tariffs``). The fourth is ``VELPAY_FRAME_ANCESTORS``
(DM-404): with none, or an empty one, the page is framed by the product's
frontend alone, no alarm; of a wrong form -- the same, with one
(``app.frame_ancestors``). Through compose (``${VAR:?}``) neither a
variable absent nor an empty one reaches the app -- the machine's plan is
refused first; the app's own reading of them is for a direct run. The text
of the refusal never carries the value given (``hide_input_in_errors``,
par0 15): two of the variables are keys and one holds the secrets of the
agents' connections.

Where each variable comes from is ``env`` of ``primer.yaml``:

* ``VELPAY_INVOICE_KEY``, ``VELPAY_API_KEY`` -- minted by the machine and
  given to the product as seams (``provides``);
* ``VELPAY_PUBLIC_URL`` -- the seam from the product: the address of the
  payment page, the root of its own domain;
* ``VELPAY_PRODUCT_ORIGIN`` -- the seam from the product: the origin of its
  frontend: the page may be framed in it and signals to it alone;
* ``VELPAY_CONNECTION_SECRETS`` -- asked in the instance's passport: a JSON
  object by connection identifier (TZ 10.4); read and judged at the start by
  ``app.connection_secrets`` and the loader, never here (DM-327);
* ``VELPAY_PROFILE`` -- a parameter of the passport: the opaque label of the
  instance's profile (TZ 7.1);
* ``VELPAY_CHANNEL_TARIFFS`` -- a parameter of the passport
  (``params.velpay.VELPAY_CHANNEL_TARIFFS``): the fee and the limits of each
  channel of the profile by its ``id``, a JSON object (DM-330); not a
  secret; read and judged at the start by ``app.channel_tariffs`` and the
  loader, never here;
* ``VELPAY_FRAME_ANCESTORS`` -- a parameter of the passport
  (``params.velpay.VELPAY_FRAME_ANCESTORS``): the origins the page may be
  framed in beside the frontend's, a JSON list, ``[]`` for none (DM-404); not
  a secret; read and judged at the start by ``app.frame_ancestors``, never
  here;
* ``VELPAY_SERVER_ROLE`` -- the role of the server in the instance's passport
  (``server.role``: ``test``, ``prod`` or ``preview`` at the machine v0.1.21);
  taken as any non-empty word, never narrowed here: a new role of the machine
  must not stop the start. What runs on the literal ``test`` alone: the
  stand's command (``app.stand_invoice``, DM-263), the raw bodies of the log
  (``app.agents.boundary``, DM-313), the measurement page (``app.stand_page``,
  DM-368);
* ``VELPAY_CONFIG_DIR`` -- not a key of ``env``: the machine gives it as the
  path of the product's package ``velpay-config`` mounted in velpay, the
  variable of ``accepts.velpay-config`` (contract for products 1.3); an
  absolute path, read by ``app.configuration`` at the start;
* ``VELPAY_PAYMENTS_DIR`` -- not a key of ``env`` either: the path of the
  section ``payments`` of the product's package of the slot ``texts``, the
  variable of ``accepts.texts`` (contract for products 1.5); the machine
  gives it only when the instance's passport gives that package, so it may
  not come; an absolute path, read by ``app.brand`` at the start (DM-261),
  which takes what is of the form and logs the rest, never refuses (DM-292);
* ``PRIMER_RELEASE``, ``PRIMER_COMMIT`` -- build arguments the image turns
  into its environment (contract 3 rule 19).

``VELPAY_URL`` (``source: address``) is not here: the machine renders the
service's own address for the product and reads it back from the env file;
the backend never needs it (``ci/check_config.py`` names the exception, and
names ``VELPAY_CONFIG_DIR`` and ``VELPAY_PAYMENTS_DIR``, the variables of
``accepts``, as the ones compose does not give).
"""

import re
from pathlib import PurePosixPath
from typing import Final
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# A minted value is 43 characters (token_urlsafe(32)); a shorter key is not one.
MAX_BODY_BYTES: Final = 65_536
"""The largest body of a request velpay reads, on any path (DM-316, owner
2026-12-15: a token and an agent's callback are a few kilobytes). One number
for every instance -- not a variable of the environment, no data of an
instance: a new number is a new release."""

MIN_KEY_LENGTH = 32

PROFILE_LABEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")


def _https_root(value: str, name: str) -> str:
    """An https address ending with ``/``, with no credentials, query or
    fragment: the form both seams from the product have."""
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError(f"{name} is not an https address")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{name} carries credentials")
    if parts.query or parts.fragment or "?" in value or "#" in value:
        raise ValueError(f"{name} carries a query or a fragment")
    if not parts.path.endswith("/"):
        raise ValueError(f"{name} does not end with /")
    return value


class Settings(BaseSettings):
    """The environment of the app container."""

    model_config = SettingsConfigDict(
        populate_by_name=True, extra="ignore", hide_input_in_errors=True
    )

    release: str = Field(validation_alias="PRIMER_RELEASE", min_length=1)
    commit: str = Field(validation_alias="PRIMER_COMMIT", min_length=1)
    invoice_key: SecretStr = Field(
        validation_alias="VELPAY_INVOICE_KEY", min_length=MIN_KEY_LENGTH
    )
    api_key: SecretStr = Field(
        validation_alias="VELPAY_API_KEY", min_length=MIN_KEY_LENGTH
    )
    public_url: str = Field(validation_alias="VELPAY_PUBLIC_URL")
    product_origin: str = Field(validation_alias="VELPAY_PRODUCT_ORIGIN")
    connection_secrets: SecretStr = Field(validation_alias="VELPAY_CONNECTION_SECRETS")
    profile: str = Field(validation_alias="VELPAY_PROFILE")
    channel_tariffs: str = Field(validation_alias="VELPAY_CHANNEL_TARIFFS")
    frame_ancestors: str = Field(validation_alias="VELPAY_FRAME_ANCESTORS")
    server_role: str = Field(validation_alias="VELPAY_SERVER_ROLE", min_length=1)
    config_dir: str = Field(validation_alias="VELPAY_CONFIG_DIR")
    payments_dir: str | None = Field(
        default=None, validation_alias="VELPAY_PAYMENTS_DIR"
    )

    @field_validator("public_url")
    @classmethod
    def _public_url(cls, value: str) -> str:
        return _https_root(value, "VELPAY_PUBLIC_URL")

    @field_validator("product_origin")
    @classmethod
    def _product_origin(cls, value: str) -> str:
        _https_root(value, "VELPAY_PRODUCT_ORIGIN")
        if urlsplit(value).path != "/":
            raise ValueError("VELPAY_PRODUCT_ORIGIN is an origin: its path is /")
        return value

    @model_validator(mode="before")
    @classmethod
    def _given_or_empty(cls, values: object) -> object:
        """No ``VELPAY_CONNECTION_SECRETS`` (DM-327) or no
        ``VELPAY_CHANNEL_TARIFFS`` (DM-330) at all is read as the empty
        text: "not readable", the start goes on (the module's docstring); no
        ``VELPAY_FRAME_ANCESTORS`` (DM-404) as the empty text too: none."""
        if not isinstance(values, dict):
            return values
        given = {str(name).lower() for name in values}
        found = dict(values)
        for variable, name in (
            ("VELPAY_CONNECTION_SECRETS", "connection_secrets"),
            ("VELPAY_CHANNEL_TARIFFS", "channel_tariffs"),
            ("VELPAY_FRAME_ANCESTORS", "frame_ancestors"),
        ):
            if variable.lower() not in given and name not in given:
                found[variable] = ""
        return found

    @field_validator("profile")
    @classmethod
    def _profile(cls, value: str) -> str:
        if not PROFILE_LABEL.fullmatch(value):
            raise ValueError(f"VELPAY_PROFILE is not ^{PROFILE_LABEL.pattern}$")
        return value

    @field_validator("config_dir")
    @classmethod
    def _config_dir(cls, value: str) -> str:
        if not PurePosixPath(value).is_absolute():
            raise ValueError("VELPAY_CONFIG_DIR is not an absolute path")
        return value

    @field_validator("payments_dir")
    @classmethod
    def _payments_dir(cls, value: str | None) -> str | None:
        if value is not None and not PurePosixPath(value).is_absolute():
            raise ValueError("VELPAY_PAYMENTS_DIR is not an absolute path")
        return value
