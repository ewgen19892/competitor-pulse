import pytest

from competitorpulse.domain.change import (
    DELISTED_SUMMARY,
    RELISTED_SUMMARY,
    CompetitorState,
    Decision,
    decide_failed,
    decide_not_found,
    decide_ok,
)
from competitorpulse.domain.listing import Listing, parse_listing

OLD = parse_listing(
    {"title": "Acme CRM", "tagline": "Simple", "price": "$39/mo", "description": "Desc"}
)
NEW = parse_listing(
    {"title": "Acme CRM", "tagline": "Simple", "price": "$29/mo", "description": "Desc"}
)
assert isinstance(OLD, Listing)
assert isinstance(NEW, Listing)
PRICE_CHANGE = [{"field": "price", "from": "$39/mo", "to": "$29/mo"}]


def _state(listed: bool | None) -> CompetitorState:
    return CompetitorState(listed, OLD.values(), OLD.content_hash)


def test_first_listing_is_a_baseline() -> None:
    state = CompetitorState(None, None, None)
    assert decide_ok(state, OLD) == Decision(
        False, None, None, "none", None, "first_snapshot", None, True, True
    )


def test_first_listing_after_404s_is_a_baseline() -> None:
    assert decide_not_found(CompetitorState(None, None, None)) == Decision(
        False, None, None, "none", None, "listing_unavailable", None, False, False
    )
    state = CompetitorState(False, None, None)
    assert decide_not_found(state) == Decision(
        False, None, None, "none", None, "listing_unavailable", None, False, False
    )
    assert decide_ok(state, OLD) == Decision(
        False, None, None, "none", None, "first_snapshot", None, True, True
    )


def test_same_content_is_no_change() -> None:
    assert decide_ok(_state(True), OLD) == Decision(
        False, None, None, "none", None, "no_change", None, True, False
    )


def test_different_content_is_a_change() -> None:
    assert decide_ok(_state(True), NEW) == Decision(
        True, "content", PRICE_CHANGE, "pending", None, "queued", None, True, True
    )


def test_back_with_same_content_is_relisted() -> None:
    assert decide_ok(_state(False), OLD) == Decision(
        True, "relisted", None, "ready", "system", None, RELISTED_SUMMARY, True, False
    )


def test_back_with_new_content_is_relisted_and_pending() -> None:
    assert decide_ok(_state(False), NEW) == Decision(
        True, "relisted", PRICE_CHANGE, "pending", None, "queued", None, True, True
    )


def test_disappearing_is_delisted() -> None:
    assert decide_not_found(_state(True)) == Decision(
        True, "delisted", None, "ready", "system", None, DELISTED_SUMMARY, False, False
    )


@pytest.mark.parametrize("listed", [False, None])
def test_still_missing_is_not_a_change(listed: bool | None) -> None:
    state = CompetitorState(listed, OLD.values() if listed is False else None, None)
    assert decide_not_found(state) == Decision(
        False, None, None, "none", None, "listing_unavailable", None, False, False
    )


@pytest.mark.parametrize("listed", [True, False, None])
def test_failure_leaves_state_alone(listed: bool | None) -> None:
    assert decide_failed(_state(listed)) == Decision(
        False, None, None, "none", None, "poll_failed", None, listed, False
    )
