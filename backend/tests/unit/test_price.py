from decimal import Decimal

import pytest

from competitorpulse.domain.price import Price, parse_price
from competitorpulse.domain.text import canonical_text
from tests.support.source_variants import noisy_payload, price_variants


@pytest.mark.parametrize(
    ("amount", "currency", "period", "display"),
    [
        (39, "USD", "month", "$39/mo"),
        (8, "EUR", "seat_month", "€8/seat/mo"),
        (96, "EUR", "year", "€96/yr"),
        (12, "GBP", "seat_month", "£12/seat/mo"),
        (9.99, "USD", "month", "$9.99/mo"),
        (39, "CAD", "year", "CAD 39/yr"),
        (1200, "USD", "year", "$1200/yr"),
    ],
)
def test_all_source_formats_agree(amount: float, currency: str, period: str, display: str) -> None:
    prices = [parse_price(str(canonical_text(v))) for v in price_variants(amount, currency, period)]
    assert len(prices) == 4
    assert {p.key for p in prices} == {prices[0].key}
    assert all(p.parsed and p.display == display for p in prices)


@pytest.mark.parametrize("raw", price_variants(0, "USD", "month"))
def test_free_source_formats_agree(raw: str) -> None:
    assert parse_price(raw) == Price("Free", "free", Decimal(0), None, None, True)


@pytest.mark.parametrize(
    "raw", ["Free", "$0/mo", "Free forever", "free", "€0.00/seat/mo", "USD 0 per year"]
)
def test_zero_is_free(raw: str) -> None:
    assert parse_price(raw) == Price("Free", "free", Decimal(0), None, None, True)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("$39/mo", "$29/mo"),
        ("$39/mo", "$39/yr"),
        ("$39/mo", "€39/mo"),
        ("€8/seat/mo", "€8/mo"),
        ("$39/mo", "Free"),
        ("CAD 39/mo", "AUD 39/mo"),
    ],
)
def test_real_differences_have_different_keys(a: str, b: str) -> None:
    assert parse_price(a).key != parse_price(b).key


def test_unparsed_price_falls_back_to_the_text() -> None:
    p = parse_price("Contact sales")
    assert (p.parsed, p.display, p.key) == (False, "Contact sales", "raw:contact sales")
    assert parse_price("contact SALES").key == p.key


@pytest.mark.parametrize("raw", ["$39", "39", "$/mo", "per month", "$39/decade"])
def test_incomplete_prices_do_not_parse(raw: str) -> None:
    assert parse_price(raw).parsed is False


def test_parsed_fields() -> None:
    p = parse_price("EUR 8 per seat per month")
    assert (p.amount, p.currency, p.period) == (Decimal(8), "EUR", "seat_month")


def test_amount_is_normalised_in_key() -> None:
    assert parse_price("$39.00/mo").key == parse_price("$39/mo").key == "39|USD|month"


def test_noisy_payload_is_deterministic_and_keeps_listing_fields() -> None:
    kwargs = {"title": "t", "tagline": "g", "price": "$1/mo", "description": "d"}
    a = noisy_payload("c1", seed=3, **kwargs)
    assert a == noisy_payload("c1", seed=3, **kwargs)
    assert {"renderedAt", "requestId", "promoBanner", "viewerCount", "cache"} <= a.keys()
    assert a["price"] == "$1/mo"


@pytest.mark.parametrize("digits", ["9" * 40, "1" + "0" * 30, "٣٩"])
def test_absurd_amounts_never_raise(digits: str) -> None:
    price = parse_price(f"${digits}/mo")
    assert price.parsed
    assert price.key == f"{digits}|USD|month" or digits == "٣٩"


def test_huge_amounts_with_different_digits_keep_different_keys() -> None:
    assert parse_price("$" + "9" * 40 + "/mo").key != parse_price("$" + "9" * 39 + "8/mo").key


def test_huge_fractional_amount_keeps_two_decimals() -> None:
    assert parse_price("$1" + "0" * 30 + ".5/mo").key == "1" + "0" * 30 + ".50|USD|month"
