"""ORM models. Migrations are the source of truth for the schema; these must match them."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, get_args

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    MetaData,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from competitorpulse.types import (
    FRONT_OF_QUEUE,
    ChangeKind,
    FieldChange,
    Outcome,
    SummaryReason,
    SummarySource,
    SummaryStatus,
)

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map: dict[Any, Any] = {  # noqa: RUF012 - read by SQLAlchemy, never mutated
        datetime: DateTime(timezone=True),
        str: Text,
    }


def _one_of(column: str, literal: Any) -> CheckConstraint:
    """A CHECK constraint, named after the column, limiting it to the members of a Literal."""
    values = ", ".join(f"'{value}'" for value in get_args(literal))
    return CheckConstraint(f"{column} IN ({values})", name=column)


class Competitor(Base):
    __tablename__ = "competitors"

    id: Mapped[str] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    removed_at: Mapped[datetime | None]
    next_poll_at: Mapped[datetime] = mapped_column(
        default=FRONT_OF_QUEUE, server_default=text(f"'{FRONT_OF_QUEUE.isoformat()}'")
    )
    last_polled_at: Mapped[datetime | None]
    last_outcome: Mapped[Outcome | None] = mapped_column(Text)
    consecutive_failures: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    # The source's last answer: None until it has answered, True for a listing, False for a 404.
    # Failed polls leave it alone.
    listed: Mapped[bool | None]
    # use_alter: the two tables reference each other, so this key is added once both exist.
    current_version_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("listing_versions.id", ondelete="SET NULL", use_alter=True)
    )
    last_changed_at: Mapped[datetime | None]

    __table_args__ = (
        _one_of("last_outcome", Outcome),
        Index(None, "next_poll_at", postgresql_where=text("removed_at IS NULL")),
    )


class ListingVersion(Base):
    __tablename__ = "listing_versions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    competitor_id: Mapped[str] = mapped_column(ForeignKey("competitors.id", ondelete="CASCADE"))
    content_hash: Mapped[str]
    first_seen_at: Mapped[datetime]
    title: Mapped[str]
    tagline: Mapped[str]
    description: Mapped[str]
    price_display: Mapped[str]
    price_key: Mapped[str]
    price_amount: Mapped[Decimal | None]
    price_currency: Mapped[str | None]
    price_period: Mapped[str | None]

    __table_args__ = (UniqueConstraint("competitor_id", "content_hash"),)


class Snapshot(Base):
    __tablename__ = "snapshots"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    competitor_id: Mapped[str] = mapped_column(ForeignKey("competitors.id", ondelete="CASCADE"))
    fetched_at: Mapped[datetime]
    outcome: Mapped[Outcome] = mapped_column(Text)
    detail: Mapped[str | None]
    version_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("listing_versions.id"))
    changed: Mapped[bool] = mapped_column(default=False, server_default=false())
    change_kind: Mapped[ChangeKind | None] = mapped_column(Text)
    prev_version_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("listing_versions.id")
    )
    changed_fields: Mapped[list[FieldChange] | None] = mapped_column(JSONB)
    summary: Mapped[str | None]
    summary_status: Mapped[SummaryStatus] = mapped_column(
        Text, default="none", server_default=text("'none'")
    )
    summary_source: Mapped[SummarySource | None] = mapped_column(Text)
    summary_reason: Mapped[SummaryReason | None] = mapped_column(Text)
    summary_detail: Mapped[str | None]
    summary_attempts: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    summary_next_attempt_at: Mapped[datetime | None]

    __table_args__ = (
        _one_of("outcome", Outcome),
        _one_of("change_kind", ChangeKind),
        _one_of("summary_status", SummaryStatus),
        _one_of("summary_source", SummarySource),
        _one_of("summary_reason", SummaryReason),
        Index(
            None,
            "summary_next_attempt_at",
            postgresql_where=text("summary_status = 'pending'"),
        ),
        # The claim takes the newest due pending row. Walking this backwards visits only pending
        # rows instead of the whole primary key, and the due time in the key lets the walk skip
        # rows that are not due yet without fetching them from the table.
        Index(
            None,
            "id",
            "summary_next_attempt_at",
            postgresql_where=text("summary_status = 'pending'"),
        ),
        Index(
            None,
            "competitor_id",
            "prev_version_id",
            "version_id",
            postgresql_where=text("summary_status = 'ready'"),
        ),
    )


# Declared outside the class because a descending column needs the mapped attribute.
Index(None, Snapshot.competitor_id, Snapshot.id.desc())


class LlmUsage(Base):
    __tablename__ = "llm_usage"

    day: Mapped[date] = mapped_column(primary_key=True)
    calls: Mapped[int]
