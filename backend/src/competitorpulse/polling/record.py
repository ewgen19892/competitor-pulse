"""Recording one poll: the snapshot, the listing version and the competitor's state, atomically."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.db.models import Competitor, ListingVersion, Snapshot
from competitorpulse.domain.change import (
    CompetitorState,
    Decision,
    decide_failed,
    decide_not_found,
    decide_ok,
)
from competitorpulse.domain.listing import Listing, ListingValues, parse_listing
from competitorpulse.source.client import Fetched, FetchFailed, NotFound
from competitorpulse.types import Outcome

logger = logging.getLogger(__name__)

# Beyond any real interval already; without a cap a long failure streak overflows the float.
_MAX_BACKOFF_EXPONENT = 64


@dataclass(frozen=True, slots=True)
class RecordedPoll:
    snapshot_id: int
    outcome: Outcome
    changed: bool
    summary_pending: bool


async def _state(session: AsyncSession, competitor: Competitor) -> CompetitorState:
    if competitor.current_version_id is None:
        return CompetitorState(competitor.listed, None, None)
    version = await session.get_one(ListingVersion, competitor.current_version_id)
    values = ListingValues(
        version.title,
        version.tagline,
        version.description,
        version.price_display,
        version.price_key,
    )
    return CompetitorState(competitor.listed, values, version.content_hash)


async def _find_or_insert_version(
    session: AsyncSession, competitor_id: str, listing: Listing, fetched_at: datetime
) -> ListingVersion:
    """Plain select-then-insert: the competitor row lock serialises writers for this competitor."""
    version = await session.scalar(
        select(ListingVersion).where(
            ListingVersion.competitor_id == competitor_id,
            ListingVersion.content_hash == listing.content_hash,
        )
    )
    if version is None:
        version = ListingVersion(
            competitor_id=competitor_id,
            content_hash=listing.content_hash,
            first_seen_at=fetched_at,
            title=listing.title,
            tagline=listing.tagline,
            description=listing.description,
            price_display=listing.price.display,
            price_key=listing.price.key,
            price_amount=listing.price.amount,
            price_currency=listing.price.currency,
            price_period=listing.price.period,
        )
        session.add(version)
        await session.flush()
    return version


def _retry_delay(failures: int, interval_seconds: float, retry_base_seconds: float) -> float:
    exponent = min(failures - 1, _MAX_BACKOFF_EXPONENT)
    return min(interval_seconds, retry_base_seconds * 2.0**exponent)


async def record_poll(
    sessions: async_sessionmaker[AsyncSession],
    competitor_id: str,
    result: Fetched | NotFound | FetchFailed,
    fetched_at: datetime,
    *,
    interval_seconds: float,
    retry_base_seconds: float,
) -> RecordedPoll | None:
    """Store a poll, apply the change rule; None, writing nothing, if the competitor is gone."""
    async with sessions.begin() as session:
        competitor = await session.scalar(
            select(Competitor).where(Competitor.id == competitor_id).with_for_update()
        )
        if competitor is None or competitor.removed_at is not None:
            return None
        state = await _state(session, competitor)

        outcome: Outcome
        detail: str | None = None
        version: ListingVersion | None = None
        decision: Decision
        match result:
            case Fetched(payload):
                parsed = parse_listing(payload)
                if isinstance(parsed, Listing):
                    outcome = "ok"
                    if not parsed.price.parsed:
                        logger.warning(
                            "Price of %s did not parse: %r", competitor_id, payload.get("price")
                        )
                    version = await _find_or_insert_version(
                        session, competitor_id, parsed, fetched_at
                    )
                    decision = decide_ok(state, parsed)
                else:
                    outcome = "incomplete"
                    detail = "missing: " + ", ".join(parsed.missing)
                    decision = decide_failed(state)
            case NotFound():
                outcome = "not_found"
                decision = decide_not_found(state)
            case FetchFailed(failed_outcome, failed_detail):
                outcome, detail = failed_outcome, failed_detail
                decision = decide_failed(state)

        pending = decision.summary_status == "pending"
        snapshot = Snapshot(
            competitor_id=competitor_id,
            fetched_at=fetched_at,
            outcome=outcome,
            detail=detail,
            version_id=version.id if version is not None else None,
            changed=decision.changed,
            change_kind=decision.change_kind,
            # Every kind of change is relative to the version that was current before this poll.
            prev_version_id=competitor.current_version_id if decision.changed else None,
            changed_fields=decision.changed_fields,
            summary=decision.summary,
            summary_status=decision.summary_status,
            summary_source=decision.summary_source,
            summary_reason=decision.summary_reason,
            summary_next_attempt_at=func.now() if pending else None,
        )
        session.add(snapshot)

        competitor.last_polled_at = fetched_at
        competitor.last_outcome = outcome
        competitor.listed = decision.listed_after
        if decision.becomes_current and version is not None:
            competitor.current_version_id = version.id
        if decision.changed:
            competitor.last_changed_at = fetched_at
        if outcome in ("ok", "not_found"):
            competitor.consecutive_failures = 0
        else:
            competitor.consecutive_failures += 1
            delay = _retry_delay(
                competitor.consecutive_failures, interval_seconds, retry_base_seconds
            )
            # Only ever earlier: the claim already set the regular next poll.
            competitor.next_poll_at = min(
                competitor.next_poll_at, fetched_at + timedelta(seconds=delay)
            )
        await session.flush()
        return RecordedPoll(snapshot.id, outcome, decision.changed, pending)
