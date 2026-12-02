from dataclasses import dataclass
from typing import Final

from competitorpulse.domain.listing import Listing, ListingValues, diff_fields
from competitorpulse.types import (
    ChangeKind,
    FieldChange,
    SummaryReason,
    SummarySource,
    SummaryStatus,
)

DELISTED_SUMMARY: Final = "The listing is no longer available at the source."
RELISTED_SUMMARY: Final = "The listing is available again; its content is unchanged."


@dataclass(frozen=True, slots=True)
class CompetitorState:
    listed: bool | None
    current: ListingValues | None  # None means never seen
    current_hash: str | None


@dataclass(frozen=True, slots=True)
class Decision:
    changed: bool
    change_kind: ChangeKind | None
    changed_fields: list[FieldChange] | None
    summary_status: SummaryStatus
    summary_source: SummarySource | None
    summary_reason: SummaryReason | None
    summary: str | None
    listed_after: bool | None
    becomes_current: bool  # the polled listing becomes the competitor's current version


def _is_listed(state: CompetitorState) -> bool:
    return state.current is not None and state.listed is not False


def _unchanged(reason: SummaryReason, listed_after: bool | None, becomes_current: bool) -> Decision:
    return Decision(False, None, None, "none", None, reason, None, listed_after, becomes_current)


def decide_ok(state: CompetitorState, listing: Listing) -> Decision:
    if state.current is None:
        return _unchanged("first_snapshot", True, True)
    same = state.current_hash == listing.content_hash
    if _is_listed(state):
        if same:
            return _unchanged("no_change", True, False)
        kind: ChangeKind = "content"
    else:
        kind = "relisted"
        if same:
            return Decision(
                True, kind, None, "ready", "system", None, RELISTED_SUMMARY, True, False
            )
    fields = diff_fields(state.current, listing.values())
    return Decision(True, kind, fields, "pending", None, "queued", None, True, True)


def decide_not_found(state: CompetitorState) -> Decision:
    if _is_listed(state):
        return Decision(
            True, "delisted", None, "ready", "system", None, DELISTED_SUMMARY, False, False
        )
    # The source has answered, so it is no longer unknown whether it has a listing.
    return _unchanged("listing_unavailable", False, False)


def decide_failed(state: CompetitorState) -> Decision:
    return _unchanged("poll_failed", state.listed, False)
