"""Python mirror of the cosmetic variation the provided listing source can emit.

Re-created from its observable behaviour; never imports it.
"""

import random
from typing import Any

_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£"}
_PERIODS = {
    "month": ("/mo", " / month", "per month"),
    "year": ("/yr", " / year", "per year"),
    "seat_month": ("/seat/mo", " / seat / month", "per seat per month"),
}
_PROMO_BANNERS = ["Spring sale: 20% off annual plans", "New: integrations marketplace", None]


def text_variants(text: str) -> list[str]:
    return [
        text,
        f"  {text} ",
        text.replace(" ", "  "),
        text.replace("&", "&amp;"),
        text.replace(" ", "&nbsp;", 1),
        f"{text}\n",
    ]


def _amount(amount: float, with_cents: bool) -> str:
    if with_cents or amount != int(amount):
        return f"{amount:.2f}"
    return str(int(amount))


def price_variants(amount: float, currency: str, period: str) -> list[str]:
    if amount == 0:
        return ["Free", "$0/mo", "Free forever"]
    symbol = _SYMBOLS.get(currency, f"{currency} ")
    short, spaced, words = _PERIODS[period]
    plain = _amount(amount, False)
    return [
        f"{symbol}{plain}{short}",
        f"{symbol}{plain}{spaced}",
        f"{currency} {plain} {words}",
        f"{symbol}{_amount(amount, True)}{short}",
    ]


def noisy_payload(
    competitor_id: str, *, title: str, tagline: str, price: str, description: str, seed: int
) -> dict[str, object]:
    rng = random.Random(seed)
    payload: dict[str, Any] = {
        "id": competitor_id,
        "title": title,
        "tagline": tagline,
        "price": price,
        "description": description,
        "renderedAt": "2026-12-02T10:00:00.000Z",
        "requestId": f"{rng.getrandbits(128):032x}",
        "promoBanner": rng.choice(_PROMO_BANNERS),
        "viewerCount": rng.randrange(200),
        "cache": {"hit": rng.random() < 0.5, "ageSeconds": rng.randrange(300)},
    }
    keys = list(payload)
    rng.shuffle(keys)
    return {key: payload[key] for key in keys}
