import pytest

from competitorpulse.domain.text import canonical_text
from tests.support.source_variants import text_variants


@pytest.mark.parametrize("raw", text_variants("Track leads & deals in one place."))
def test_every_source_variant_cleans_to_the_same_text(raw: str) -> None:
    assert canonical_text(raw) == "Track leads & deals in one place."


def test_entities_are_decoded_until_stable() -> None:
    assert canonical_text("AT&amp;amp;T") == canonical_text("AT&amp;T") == "AT&T"


def test_no_break_space_is_whitespace() -> None:
    assert canonical_text("a\u00a0\u00a0b") == "a b"


@pytest.mark.parametrize("value", [None, 5, 1.5, [], {}, "", "   ", "\n", "&nbsp;"])
def test_missing_or_empty_is_none(value: object) -> None:
    assert canonical_text(value) is None


def test_case_is_preserved() -> None:
    assert canonical_text("Acme CRM") != canonical_text("ACME CRM")


def test_decoding_is_bounded() -> None:
    assert canonical_text("&" + "amp;" * 10) == "&" + "amp;" * 5
