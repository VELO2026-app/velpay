"""What a connection of this agent declares in the configuration package.

``params`` -- the merchant account and its site (TZ 13.8, 13.9) and how the
page opens the agent's payment page for each method (DM-262):

* ``merchantAccount`` -- the account at the agent;
* ``merchantDomainName`` -- the domain of the shop's site;
* ``pages`` -- exactly every method of the agent (``METHODS``), each
  ``frame`` (the agent's page in the payment page's frame) or ``external``
  (an external window the product opens). No default: a key missing or one
  more is a wrong form, at the start and in ``accepts``. The measurement on
  the stand (DM-263) changes these values by a tag of the package, never
  code.

``secrets`` -- ``merchantSecretKey``, the key of the signatures (TZ 13.1),
from the instance's passport alone. The merchant's password is not used and
not taken (TZ 13.9).
"""

from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

METHODS: Final = frozenset({"card", "apple_pay", "google_pay", "qr"})
"""The methods a channel may name (the core's ``Ident``: no case of the
agent's); each is turned into the agent's code inside the adapter."""

Page = Literal["frame", "external"]

Domain = Annotated[
    str,
    StringConstraints(
        max_length=253,
        pattern=r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$",
    ),
]
"""A lower-case DNS name: the shop's site, no scheme, port or path."""


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Params(_Closed):
    """The ``params`` of a connection of this agent."""

    merchant_account: str = Field(alias="merchantAccount", min_length=1, max_length=255)
    merchant_domain_name: Domain = Field(alias="merchantDomainName")
    pages: dict[str, Page]

    @field_validator("pages")
    @classmethod
    def _every_method(cls, pages: dict[str, Page]) -> dict[str, Page]:
        missing = sorted(METHODS - set(pages))
        extra = sorted(set(pages) - METHODS)
        if missing or extra:
            raise ValueError(
                f"pages names exactly the methods {sorted(METHODS)}:"
                f" missing {missing}, extra {extra}"
            )
        return pages


class Secrets(_Closed):
    """A connection's entry of ``VELPAY_CONNECTION_SECRETS``."""

    merchant_secret_key: str = Field(alias="merchantSecretKey", min_length=1)

    def __repr__(self) -> str:
        return "Secrets(merchantSecretKey=...)"
