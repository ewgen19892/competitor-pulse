import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

Period = Literal["month", "year", "seat_month"]

_FREE_TEXTS = frozenset({"free", "free forever"})
_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP"}
_DISPLAY_SYMBOLS = {code: symbol for symbol, code in _SYMBOLS.items()}
# Keys are the period text with case and spaces removed.
_PERIODS: dict[str, Period] = {
    "/mo": "month",
    "/month": "month",
    "permonth": "month",
    "/yr": "year",
    "/year": "year",
    "peryear": "year",
    "/seat/mo": "seat_month",
    "/seat/month": "seat_month",
    "perseatpermonth": "seat_month",
}
_DISPLAY_PERIODS: dict[Period, str] = {"month": "/mo", "year": "/yr", "seat_month": "/seat/mo"}
# Currency is whatever precedes the amount; the period is whatever follows it.
_PRICE = re.compile(r"(?P<currency>\D+?)\s*(?P<amount>\d+(?:\.\d+)?)(?P<period>\D*)")


@dataclass(frozen=True, slots=True)
class Price:
    display: str
    key: str  # equal keys mean the same price
    amount: Decimal | None
    currency: str | None
    period: Period | None
    parsed: bool


def _free() -> Price:
    return Price("Free", "free", Decimal(0), None, None, True)


def _unparsed(text: str) -> Price:
    return Price(text, "raw:" + text.casefold(), None, None, None, False)


def _format_amount(amount: Decimal) -> str:
    """Whole amounts print without decimals, fractional ones with at least two.

    Works on the decimal string, not Decimal arithmetic, which would round past 28 digits.
    """
    text = format(amount, "f")
    if "." not in text:
        return text
    whole, fraction = text.split(".")
    fraction = fraction.rstrip("0")
    return f"{whole}.{fraction.ljust(2, '0')}" if fraction else whole


def parse_price(text: str) -> Price:
    """Parse canonical price text; text that is not a complete price is kept as written."""
    if text.casefold() in _FREE_TEXTS:
        return _free()
    match = _PRICE.fullmatch(text)
    if match is None:
        return _unparsed(text)
    period = _PERIODS.get("".join(match["period"].casefold().split()))
    token = match["currency"].strip()
    if period is None or not token:
        return _unparsed(text)
    amount = Decimal(match["amount"])
    if amount == 0:
        return _free()
    currency = _SYMBOLS.get(token, token)
    normalised = _format_amount(amount)
    symbol = _DISPLAY_SYMBOLS.get(currency, f"{currency} ")
    return Price(
        display=f"{symbol}{normalised}{_DISPLAY_PERIODS[period]}",
        key=f"{normalised}|{currency}|{period}",
        amount=amount,
        currency=currency,
        period=period,
        parsed=True,
    )
