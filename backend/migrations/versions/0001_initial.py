"""Initial schema: competitors, listing versions, snapshots and LLM usage.

Revision ID: 0001
Revises:
Create Date: 2026-12-02 15:21:52.999514

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OUTCOMES = (
    "'ok', 'not_found', 'incomplete', 'http_error', 'timeout', 'network_error', 'invalid_response'"
)


def upgrade() -> None:
    op.create_table(
        "competitors",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "next_poll_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("'1970-01-01T00:00:00+00:00'"),
            nullable=False,
        ),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_outcome", sa.Text(), nullable=True),
        sa.Column(
            "consecutive_failures", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("listed", sa.Boolean(), nullable=True),
        sa.Column("current_version_id", sa.BigInteger(), nullable=True),
        sa.Column("last_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            f"last_outcome IN ({OUTCOMES})", name=op.f("ck_competitors_last_outcome")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_competitors")),
    )
    op.create_index(
        op.f("ix_competitors_next_poll_at"),
        "competitors",
        ["next_poll_at"],
        unique=False,
        postgresql_where=sa.text("removed_at IS NULL"),
    )
    op.create_table(
        "llm_usage",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("day", name=op.f("pk_llm_usage")),
    )
    op.create_table(
        "listing_versions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("competitor_id", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("tagline", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("price_display", sa.Text(), nullable=False),
        sa.Column("price_key", sa.Text(), nullable=False),
        sa.Column("price_amount", sa.Numeric(), nullable=True),
        sa.Column("price_currency", sa.Text(), nullable=True),
        sa.Column("price_period", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["competitor_id"],
            ["competitors.id"],
            name=op.f("fk_listing_versions_competitor_id_competitors"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_listing_versions")),
        sa.UniqueConstraint(
            "competitor_id",
            "content_hash",
            name=op.f("uq_listing_versions_competitor_id_content_hash"),
        ),
    )
    # The tables reference each other, so this key can only be added once both exist.
    op.create_foreign_key(
        op.f("fk_competitors_current_version_id_listing_versions"),
        "competitors",
        "listing_versions",
        ["current_version_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_table(
        "snapshots",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("competitor_id", sa.Text(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("version_id", sa.BigInteger(), nullable=True),
        sa.Column("changed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("change_kind", sa.Text(), nullable=True),
        sa.Column("prev_version_id", sa.BigInteger(), nullable=True),
        sa.Column("changed_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("summary_status", sa.Text(), server_default=sa.text("'none'"), nullable=False),
        sa.Column("summary_source", sa.Text(), nullable=True),
        sa.Column("summary_reason", sa.Text(), nullable=True),
        sa.Column("summary_detail", sa.Text(), nullable=True),
        sa.Column("summary_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("summary_next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(f"outcome IN ({OUTCOMES})", name=op.f("ck_snapshots_outcome")),
        sa.CheckConstraint(
            "change_kind IN ('content', 'delisted', 'relisted')",
            name=op.f("ck_snapshots_change_kind"),
        ),
        sa.CheckConstraint(
            "summary_status IN ('none', 'pending', 'ready', 'failed')",
            name=op.f("ck_snapshots_summary_status"),
        ),
        sa.CheckConstraint(
            "summary_source IN ('llm', 'reused', 'system')",
            name=op.f("ck_snapshots_summary_source"),
        ),
        sa.CheckConstraint(
            "summary_reason IN ('no_change', 'first_snapshot', 'poll_failed', "
            "'listing_unavailable', 'queued', 'retry_scheduled', 'daily_cap_reached', "
            "'llm_timeout', 'llm_error', 'llm_unusable_output', 'expired')",
            name=op.f("ck_snapshots_summary_reason"),
        ),
        sa.ForeignKeyConstraint(
            ["competitor_id"],
            ["competitors.id"],
            name=op.f("fk_snapshots_competitor_id_competitors"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["listing_versions.id"],
            name=op.f("fk_snapshots_version_id_listing_versions"),
        ),
        sa.ForeignKeyConstraint(
            ["prev_version_id"],
            ["listing_versions.id"],
            name=op.f("fk_snapshots_prev_version_id_listing_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_snapshots")),
    )
    op.create_index(
        op.f("ix_snapshots_competitor_id_id"),
        "snapshots",
        ["competitor_id", sa.literal_column("id DESC")],
        unique=False,
    )
    op.create_index(
        op.f("ix_snapshots_summary_next_attempt_at"),
        "snapshots",
        ["summary_next_attempt_at"],
        unique=False,
        postgresql_where=sa.text("summary_status = 'pending'"),
    )
    op.create_index(
        op.f("ix_snapshots_id_summary_next_attempt_at"),
        "snapshots",
        ["id", "summary_next_attempt_at"],
        unique=False,
        postgresql_where=sa.text("summary_status = 'pending'"),
    )
    op.create_index(
        op.f("ix_snapshots_competitor_id_prev_version_id_version_id"),
        "snapshots",
        ["competitor_id", "prev_version_id", "version_id"],
        unique=False,
        postgresql_where=sa.text("summary_status = 'ready'"),
    )


def downgrade() -> None:
    # Dropping a table drops its indexes; the cross-table key must go before its target table.
    op.drop_table("snapshots")
    op.drop_constraint(
        op.f("fk_competitors_current_version_id_listing_versions"),
        "competitors",
        type_="foreignkey",
    )
    op.drop_table("listing_versions")
    op.drop_table("llm_usage")
    op.drop_table("competitors")
