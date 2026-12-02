"""Value sets shared by the database, the domain code and the API."""

from datetime import UTC, datetime
from typing import Final, Literal, TypedDict

Outcome = Literal[
    "ok", "not_found", "incomplete", "http_error", "timeout", "network_error", "invalid_response"
]
ChangeKind = Literal["content", "delisted", "relisted"]
SummaryStatus = Literal["none", "pending", "ready", "failed"]
SummarySource = Literal["llm", "reused", "system"]
SummaryReason = Literal[
    "no_change",
    "first_snapshot",
    "poll_failed",
    "listing_unavailable",
    "queued",
    "retry_scheduled",
    "daily_cap_reached",
    "llm_timeout",
    "llm_error",
    "llm_unusable_output",
    "expired",
]
FieldName = Literal["title", "tagline", "price", "description"]

# Functional syntax because "from" is a keyword.
FieldChange = TypedDict("FieldChange", {"field": FieldName, "from": str, "to": str})

# A due time that sorts ahead of any backlog, so new and re-added competitors are polled next.
FRONT_OF_QUEUE: Final = datetime(1970, 1, 1, tzinfo=UTC)
