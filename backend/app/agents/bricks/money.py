"""An amount between the core's whole minor units and the agent's form
(brick 3, TZ 13.4): the one place of the turn, both ways, by ISO 4217."""

from decimal import Decimal, InvalidOperation

from app.agents.bricks.form import Amount
from app.agents.interface import minor_units


class FormError(Exception):
    """An answer of the agent not of its form: an error of the connection."""


def digits_of(currency: str) -> int:
    digits = minor_units(currency)
    if digits is None:
        raise FormError(f"{currency!r} is no money currency")
    return digits


def to_agent(amount: int, currency: str, form: Amount) -> str:
    """Whole minor units -> the agent's text: ``minor`` as they are,
    ``decimal`` in the shortest form ("20", "20.5", "1547.36")."""
    digits = digits_of(currency)
    if amount < 0:
        raise ValueError("an amount is not negative")
    if form.kind == "minor":
        return str(amount)
    text = format(Decimal(amount).scaleb(-digits), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def from_agent(value: Decimal, currency: str, form: Amount) -> int:
    """The agent's number -> whole minor units; one with more decimals than
    its form has, negative or not finite, is not of the form."""
    digits = 0 if form.kind == "minor" else digits_of(currency)
    if not value.is_finite() or value < 0:
        raise FormError("the amount is not a sum of money")
    scaled = value.scaleb(digits)
    if scaled != scaled.to_integral_value():
        raise FormError("the amount has more decimals than its currency")
    return int(scaled)


def number(value: str | None) -> Decimal:
    """The value of an amount: the text of a number, never a float."""
    if value is None:
        raise FormError("the amount is not a string or a number")
    try:
        return Decimal(value)
    except InvalidOperation:
        raise FormError("the amount is not a number") from None


def currency_to_agent(currency: str, form: Amount) -> str:
    return currency.lower() if form.currency == "lower" else currency


def currency_from_agent(text: str, form: Amount) -> str:
    """The ISO 4217 code of the agent's text, in the case the agent writes
    it in alone: another case is not of the form."""
    code = text.upper() if form.currency == "lower" else text
    if currency_to_agent(code, form) != text:
        raise FormError("the currency is not in the agent's case")
    digits_of(code)
    return code
