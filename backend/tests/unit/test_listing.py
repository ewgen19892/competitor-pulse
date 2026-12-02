import itertools

import pytest

from competitorpulse.domain.listing import (
    IncompleteListing,
    Listing,
    diff_fields,
    parse_listing,
)
from competitorpulse.domain.price import parse_price
from tests.support.source_variants import noisy_payload, price_variants, text_variants

GOOD = {
    "title": "Acme CRM",
    "tagline": "Simple CRM for small teams",
    "price": "$39/mo",
    "description": "Track leads & deals in one place.",
}


def _listing(**overrides: str) -> Listing:
    result = parse_listing({**GOOD, **overrides})
    assert isinstance(result, Listing)
    return result


def test_noise_and_formats_never_change_the_hash() -> None:
    hashes = {
        parse_listing(
            noisy_payload(
                "acme-crm",
                title=t,
                tagline="Simple CRM for small teams",
                price=p,
                description=d,
                seed=i,
            )
        ).content_hash  # type: ignore[union-attr]
        for i, (t, p, d) in enumerate(
            itertools.product(
                text_variants("Acme CRM"),
                price_variants(39, "USD", "month"),
                text_variants("Track leads & deals in one place."),
            )
        )
    }
    assert len(hashes) == 1


def test_only_the_four_fields_are_read() -> None:
    plain = _listing()
    extra = parse_listing({**GOOD, "id": "x", "promoBanner": "sale", "future": {"a": 1}})
    assert isinstance(extra, Listing)
    assert extra.content_hash == plain.content_hash


@pytest.mark.parametrize("damage", ["missing", "empty", "null"])
@pytest.mark.parametrize("field", ["title", "tagline", "price", "description"])
def test_damaged_field_is_incomplete(field: str, damage: str) -> None:
    payload: dict[str, object] = dict(GOOD)
    if damage == "missing":
        del payload[field]
    else:
        payload[field] = "" if damage == "empty" else None
    assert parse_listing(payload) == IncompleteListing((field,))  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [5, 1.5, True, [], {"amount": 39}])
def test_non_string_field_is_incomplete(value: object) -> None:
    assert parse_listing({**GOOD, "price": value}) == IncompleteListing(("price",))


def test_missing_lists_every_bad_field_in_order() -> None:
    assert parse_listing({"tagline": "x"}) == IncompleteListing(("title", "price", "description"))


def test_content_hash_depends_on_every_field() -> None:
    base = _listing().content_hash
    for field, value in [
        ("title", "Other"),
        ("tagline", "Other"),
        ("price", "$40/mo"),
        ("description", "Other"),
    ]:
        assert _listing(**{field: value}).content_hash != base


def test_diff_reports_display_values_in_order() -> None:
    old = _listing().values()
    new = _listing(tagline="The CRM small teams love", price="$29/mo").values()
    assert diff_fields(old, new) == [
        {
            "field": "tagline",
            "from": "Simple CRM for small teams",
            "to": "The CRM small teams love",
        },
        {"field": "price", "from": "$39/mo", "to": "$29/mo"},
    ]


def test_diff_reports_title_and_description() -> None:
    old = _listing().values()
    new = _listing(title="B", description="C").values()
    assert diff_fields(old, new) == [
        {"field": "title", "from": "Acme CRM", "to": "B"},
        {"field": "description", "from": "Track leads & deals in one place.", "to": "C"},
    ]


def test_diff_ignores_price_formatting() -> None:
    old = _listing().values()
    new = _listing(price="USD 39 per month").values()
    assert new.price_key == parse_price("$39/mo").key
    assert diff_fields(old, new) == []
