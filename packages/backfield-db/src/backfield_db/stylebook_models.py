"""Stylebook tables (``stylebook_*``).

Catalogs, canonicals, aliases, meta, connections, activity, cleanup, review, and bundles.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import ConfigDict
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlmodel import Field, SQLModel

from backfield_db.model_types import JSONB_ON_POSTGRES, PostgresGeometry, new_uuid


class Stylebook(SQLModel, table=True):
    """Org-scoped Stylebook (canonical entities, editorial rules)."""

    __tablename__ = "stylebook"
    __table_args__ = (
        UniqueConstraint("organization_id", "slug", name="uq_stylebook_organization_slug"),
        UniqueConstraint("organization_id", "name", name="uq_stylebook_organization_name"),
        UniqueConstraint("organization_id", "id", name="uq_stylebook_organization_id"),
        Index(
            "uq_stylebook_org_one_default",
            "organization_id",
            unique=True,
            postgresql_where=text("is_default = true"),
            sqlite_where=text("is_default = 1"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    organization_id: int = Field(
        foreign_key="backfield_organization.id", ondelete="CASCADE", index=True
    )
    slug: str = Field(sa_column=Column(Text, nullable=False))
    name: str = Field(sa_column=Column(Text, nullable=False))
    is_default: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookMembership(SQLModel, table=True):
    """User role assignment for a specific Stylebook.

    Today we only use `role="editor"`; future roles (viewer, etc.) can be added without
    changing the table shape.
    """

    __tablename__ = "stylebook_membership"
    __table_args__ = (
        UniqueConstraint("stylebook_id", "user_id", name="uq_stylebook_member_stylebook_user"),
        Index("ix_stylebook_membership_stylebook_role", "stylebook_id", "role"),
    )

    id: int | None = Field(default=None, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", ondelete="CASCADE", index=True)
    user_id: int = Field(foreign_key="backfield_user.id", ondelete="CASCADE", index=True)
    role: str = Field(sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookSlugRedirect(SQLModel, table=True):
    """Prior slug for a stylebook row (used to redirect URLs after rename)."""

    __tablename__ = "stylebook_slug_redirect"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "old_slug",
            name="uq_stylebook_slug_redirect_org_old_slug",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    organization_id: int = Field(
        foreign_key="backfield_organization.id", ondelete="CASCADE", index=True
    )
    stylebook_id: int = Field(foreign_key="stylebook.id", ondelete="CASCADE", index=True)
    old_slug: str = Field(sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookBundleJob(SQLModel, table=True):
    """Async full stylebook ZIP export/import job (staging on S3-compatible object storage)."""

    __tablename__ = "stylebook_bundle_job"
    __table_args__ = (Index("ix_stylebook_bundle_job_org_status", "organization_id", "status"),)

    id: str = Field(default_factory=new_uuid, primary_key=True)
    organization_id: int = Field(foreign_key="backfield_organization.id", index=True)
    kind: str = Field(sa_column=Column(Text, nullable=False))
    status: str = Field(
        default="queued",
        sa_column=Column(Text, nullable=False, server_default="queued"),
    )
    created_by_user_id: int | None = Field(
        default=None,
        foreign_key="backfield_user.id",
        index=True,
    )
    source_stylebook_id: int | None = Field(
        default=None,
        foreign_key="stylebook.id",
        index=True,
    )
    result_stylebook_id: int | None = Field(
        default=None,
        foreign_key="stylebook.id",
        index=True,
    )
    s3_bucket: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    s3_key: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    error_message: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    progress_json: dict[str, Any] | list[Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    import_request_json: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookActivity(SQLModel, table=True):
    """Durable stylebook activity event stream for Recent feed."""

    __tablename__ = "stylebook_activity"
    __table_args__ = (
        Index("ix_stylebook_activity_feed", "stylebook_id", "created_at"),
        Index(
            "ix_stylebook_activity_stylebook_event",
            "stylebook_id",
            "event_type",
            "created_at",
        ),
        Index(
            "ix_stylebook_activity_stylebook_entity",
            "stylebook_id",
            "entity_type",
            "entity_id",
            "created_at",
        ),
        Index("ix_stylebook_activity_project_created", "project_id", "created_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", index=True)
    project_id: int | None = Field(
        default=None,
        foreign_key="backfield_project.id",
        index=True,
    )
    actor_type: str = Field(
        default="system",
        sa_column=Column(Text, nullable=False, server_default="system"),
    )
    actor_user_id: int | None = Field(
        default=None,
        foreign_key="backfield_user.id",
        index=True,
    )
    source: str = Field(sa_column=Column(Text, nullable=False))
    event_type: str = Field(sa_column=Column(Text, nullable=False))
    entity_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    entity_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    entity_label: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    related_entity_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    related_entity_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    related_entity_label: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    payload_json: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookCleanupRun(SQLModel, table=True):
    """A caller-opened grouping of cleanup actions, for attribution, the ledger, and undo."""

    __tablename__ = "stylebook_cleanup_run"
    __table_args__ = (Index("ix_stylebook_cleanup_run_stylebook_status", "stylebook_id", "status"),)

    id: str = Field(default_factory=new_uuid, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", index=True)
    label: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    client_run_ref: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="The caller's own reference for the run, stored as given.",
    )
    status: str = Field(
        default="open",
        sa_column=Column(Text, nullable=False, server_default="open"),
        description="open, closed, or aborted.",
    )
    credential_id: int | None = Field(
        default=None, foreign_key="backfield_api_credential.id", index=True
    )
    credential_label: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    closed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )


class StylebookCleanupAction(SQLModel, table=True):
    """Ledger row for one applied cleanup item, written in the same transaction as the change."""

    __tablename__ = "stylebook_cleanup_action"
    __table_args__ = (
        Index("ix_stylebook_cleanup_action_run_created", "run_id", "created_at"),
        Index("ix_stylebook_cleanup_action_stylebook_created", "stylebook_id", "created_at"),
        Index(
            "ix_stylebook_cleanup_action_subject",
            "stylebook_id",
            "entity_type",
            "canonical_id",
        ),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    run_id: str = Field(foreign_key="stylebook_cleanup_run.id")
    stylebook_id: int = Field(foreign_key="stylebook.id")
    operation: str = Field(sa_column=Column(Text, nullable=False))
    entity_type: str = Field(sa_column=Column(Text, nullable=False))
    canonical_id: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description=(
            "The canonical the operation acted on (a merge's source). Empty when there is none, "
            "as for a deferred candidate."
        ),
    )
    related_canonical_id: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="The second canonical, when there is one (a merge's survivor).",
    )
    client_item_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    provenance_json: dict[str, Any] | None = Field(
        default=None, sa_column=Column(JSON, nullable=True)
    )
    credential_id: int | None = Field(default=None, foreign_key="backfield_api_credential.id")
    credential_label: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    request_json: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False))
    result_json: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False))
    before_state_json: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False))
    reindex_queued: bool = Field(
        default=False, sa_column=Column(Boolean, nullable=False, server_default="false")
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    undone_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )


class StylebookCanonicalRedirect(SQLModel, table=True):
    """`merged_into`: where a merged-away canonical id went, so old ids still resolve."""

    __tablename__ = "stylebook_canonical_redirect"
    __table_args__ = (
        UniqueConstraint(
            "stylebook_id", "entity_type", "old_id", name="uq_stylebook_canonical_redirect_old"
        ),
        Index("ix_stylebook_canonical_redirect_new", "stylebook_id", "entity_type", "new_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id")
    entity_type: str = Field(sa_column=Column(Text, nullable=False))
    old_id: str = Field(sa_column=Column(Text, nullable=False))
    new_id: str = Field(sa_column=Column(Text, nullable=False))
    action_id: str | None = Field(
        default=None,
        foreign_key="stylebook_cleanup_action.id",
        description="The ledger row that made the merge; empty for merges made in the app.",
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookCleanupDismissal(SQLModel, table=True):
    """Editor dismissal of a cleanup issue (duplicate pair or list item)."""

    __tablename__ = "stylebook_cleanup_dismissal"
    __table_args__ = (
        UniqueConstraint(
            "stylebook_id",
            "check_id",
            "pair_key",
            name="uq_stylebook_cleanup_dismissal_key",
        ),
        Index("ix_stylebook_cleanup_dismissal_stylebook_check", "stylebook_id", "check_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", index=True)
    check_id: str = Field(sa_column=Column(Text, nullable=False))
    pair_key: str = Field(
        sa_column=Column(Text, nullable=False),
        description="Sorted canonical pair 'a|b' or single canonical id for list checks.",
    )
    created_by_user_id: int | None = Field(
        default=None,
        foreign_key="backfield_user.id",
        index=True,
    )
    reason_code: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="Why it was dismissed, as the caller gave it; empty when no reason was given.",
    )
    run_id: str | None = Field(
        default=None,
        foreign_key="stylebook_cleanup_run.id",
        index=True,
        description="The cleanup run that made the dismissal; empty when an editor made it.",
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookReviewRun(SQLModel, table=True):
    """One whole-Stylebook review: candidates, then every cleanup check, AI inline."""

    __tablename__ = "stylebook_review_run"
    __table_args__ = (
        Index("ix_stylebook_review_run_stylebook_created", "stylebook_id", "created_at"),
        Index(
            "uq_stylebook_review_run_in_flight",
            "stylebook_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
            sqlite_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", index=True)
    organization_id: int = Field(foreign_key="backfield_organization.id", index=True)
    status: str = Field(
        default="queued",
        sa_column=Column(Text, nullable=False, server_default="queued"),
    )
    phase: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    progress_json: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
        description="Per-phase status, counts, and model calls.",
    )
    cursor_json: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
        description="Where a resumed run picks up inside the current phase.",
    )
    model_config_id: str | None = Field(
        default=None,
        foreign_key="backfield_ai_model_config.id",
        index=True,
    )
    provider_model_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    estimate_json: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    model_call_count: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default="0"),
    )
    actual_cost: Decimal | None = Field(
        default=None,
        sa_column=Column(Numeric(18, 12), nullable=True),
    )
    error_message: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_by_user_id: int | None = Field(
        default=None,
        foreign_key="backfield_user.id",
        index=True,
    )
    started_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    finished_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookReviewVerdict(SQLModel, table=True):
    """Cached model answer for one review question, reused while the question is unchanged."""

    __tablename__ = "stylebook_review_verdict"
    __table_args__ = (
        UniqueConstraint(
            "stylebook_id",
            "entity_type",
            "question_kind",
            "fingerprint",
            "algorithm_version",
            name="uq_stylebook_review_verdict_key",
        ),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", index=True)
    entity_type: str = Field(sa_column=Column(Text, nullable=False))
    question_kind: str = Field(sa_column=Column(Text, nullable=False))
    fingerprint: str = Field(sa_column=Column(Text, nullable=False))
    algorithm_version: str = Field(sa_column=Column(Text, nullable=False))
    verdict_json: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False))
    provider_model_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    review_run_id: str | None = Field(
        default=None,
        sa_column=Column(
            Text,
            ForeignKey("stylebook_review_run.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookCleanupCheckRun(SQLModel, table=True):
    """Background execution of one Stylebook cleanup check for a scoped configuration."""

    __tablename__ = "stylebook_cleanup_check_run"
    __table_args__ = (
        Index(
            "ix_stylebook_cleanup_check_run_lookup",
            "stylebook_id",
            "check_id",
            "scope_hash",
            "status",
            "completed_at",
        ),
        Index(
            "ix_stylebook_cleanup_check_run_latest",
            "stylebook_id",
            "check_id",
            "scope_hash",
            "created_at",
        ),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", index=True)
    check_id: str = Field(sa_column=Column(Text, nullable=False))
    status: str = Field(
        default="queued",
        sa_column=Column(Text, nullable=False, server_default="queued"),
    )
    scope_hash: str = Field(sa_column=Column(Text, nullable=False))
    scope_json: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    algorithm_version: str = Field(sa_column=Column(Text, nullable=False))
    candidate_count: int = Field(default=0, sa_column=Column(Integer, nullable=False))
    review_run_id: str | None = Field(
        default=None,
        sa_column=Column(
            Text,
            ForeignKey("stylebook_review_run.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        description="The review run that produced this check run.",
    )
    error_message: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_by_user_id: int | None = Field(
        default=None,
        foreign_key="backfield_user.id",
        index=True,
    )
    started_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    completed_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookCleanupCheckResult(SQLModel, table=True):
    """Generic cached candidate row for a cleanup check run."""

    __tablename__ = "stylebook_cleanup_check_result"
    __table_args__ = (
        Index("ix_stylebook_cleanup_check_result_run_ordinal", "run_id", "ordinal"),
        UniqueConstraint("run_id", "item_key", name="uq_stylebook_cleanup_check_result_item"),
        Index(
            "ix_stylebook_cleanup_check_result_stylebook_check",
            "stylebook_id",
            "check_id",
            "run_id",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    run_id: str = Field(foreign_key="stylebook_cleanup_check_run.id", index=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", index=True)
    check_id: str = Field(sa_column=Column(Text, nullable=False))
    ordinal: int = Field(sa_column=Column(Integer, nullable=False))
    item_kind: str = Field(sa_column=Column(Text, nullable=False))
    item_key: str = Field(sa_column=Column(Text, nullable=False))
    label: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    canonical_ids_json: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    pair_keys_json: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    payload_json: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    recommendation_json: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
        description="Suggested action for this result (review run or cleanup tool).",
    )
    searchable_text: str = Field(
        default="",
        sa_column=Column(Text, nullable=False, server_default=""),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookLocationCanonical(SQLModel, table=True):
    """Canonical location row within a Stylebook."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    __tablename__ = "stylebook_location_canonical"
    __table_args__ = (
        UniqueConstraint(
            "stylebook_id",
            "slug",
            name="uq_stylebook_location_canonical_stylebook_slug",
        ),
        Index("ix_stylebook_location_canonical_city_name", "city_name"),
        Index(
            "ix_stylebook_location_canonical_country_subdivision",
            "country_code",
            "subdivision_code",
        ),
        Index("ix_stylebook_location_canonical_district_key", "district_key"),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", ondelete="CASCADE", index=True)
    label: str = Field(sa_column=Column(Text, nullable=False))
    slug: str = Field(sa_column=Column(Text, nullable=False))
    location_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    formatted_address: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    primary_substrate_location_id: int | None = Field(
        default=None,
        foreign_key="substrate_location.id",
        ondelete="SET NULL",
        index=True,
    )
    status: str = Field(
        default="active",
        sa_column=Column(Text, nullable=False, server_default="active"),
    )
    geometry: object | None = Field(
        default=None,
        sa_column=Column(PostgresGeometry(), nullable=True),
    )
    geometry_type: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True, index=True),
    )
    geometry_json: dict | None = Field(
        default=None,
        sa_column=Column(JSONB_ON_POSTGRES, nullable=True),
    )
    geometry_kind: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    # The stored boundary this location stands for, such as a county. When it is set, the shape is
    # the outline in backfield_boundary, and geometry and geometry_json here are empty.
    boundary_id: int | None = Field(
        default=None,
        foreign_key="backfield_boundary.id",
        ondelete="SET NULL",
        index=True,
    )
    h3_cell: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    h3_resolution: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    country_code: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    subdivision_code: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    city_name: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    district_kind: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    district_number: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    district_key: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True),
            server_default=func.now(),
            onupdate=func.now(),
            nullable=False,
        )
    )


class StylebookLocationAlias(SQLModel, table=True):
    """Alias string for a canonical location (hybrid provenance)."""

    __tablename__ = "stylebook_location_alias"
    __table_args__ = (
        UniqueConstraint(
            "location_canonical_id",
            "normalized_alias",
            name="uq_stylebook_location_alias_canonical_normalized",
        ),
        Index("ix_stylebook_location_alias_normalized", "normalized_alias"),
    )

    id: int | None = Field(default=None, primary_key=True)
    location_canonical_id: str = Field(
        foreign_key="stylebook_location_canonical.id", ondelete="CASCADE", index=True
    )
    alias_text: str = Field(sa_column=Column(Text, nullable=False))
    normalized_alias: str = Field(sa_column=Column(Text, nullable=False))
    provenance: str = Field(sa_column=Column(Text, nullable=False))
    suppressed: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookLocationMeta(SQLModel, table=True):
    """Typed scalar metadata attributes for a canonical location."""

    __tablename__ = "stylebook_location_meta"
    __table_args__ = (
        UniqueConstraint(
            "stylebook_location_canonical_id",
            "meta_type",
            name="uq_stylebook_location_meta_canonical_type",
        ),
        Index("ix_stylebook_location_meta_type_text", "meta_type", "value_text"),
        Index("ix_stylebook_location_meta_type_number", "meta_type", "value_number"),
        CheckConstraint(
            "value_type IN ('text', 'number', 'boolean')",
            name="ck_stylebook_location_meta_value_type",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    stylebook_location_canonical_id: str = Field(
        foreign_key="stylebook_location_canonical.id",
        ondelete="CASCADE",
        index=True,
    )
    meta_type: str = Field(sa_column=Column(Text, nullable=False, index=True))
    value_type: str = Field(sa_column=Column(Text, nullable=False))
    value_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    value_number: Decimal | None = Field(
        default=None,
        sa_column=Column(Numeric(24, 8), nullable=True),
    )
    value_boolean: bool | None = Field(default=None, sa_column=Column(Boolean, nullable=True))
    added: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    edited: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookPersonCanonical(SQLModel, table=True):
    """Canonical person row within a Stylebook."""

    __tablename__ = "stylebook_person_canonical"
    __table_args__ = (
        UniqueConstraint(
            "stylebook_id",
            "slug",
            name="uq_stylebook_person_canonical_stylebook_slug",
        ),
        Index("ix_stylebook_person_canonical_stylebook_type", "stylebook_id", "person_type"),
        Index(
            "ix_stylebook_person_canonical_stylebook_public_figure",
            "stylebook_id",
            "public_figure",
        ),
        Index(
            "ix_stylebook_person_canonical_stylebook_sort_key",
            "stylebook_id",
            "sort_key",
        ),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", ondelete="CASCADE", index=True)
    label: str = Field(sa_column=Column(Text, nullable=False))
    slug: str = Field(sa_column=Column(Text, nullable=False))
    title: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    affiliation: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    public_figure: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    person_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    sort_key: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    primary_substrate_person_id: int | None = Field(
        default=None,
        foreign_key="substrate_person.id",
        ondelete="SET NULL",
        index=True,
    )
    status: str = Field(
        default="active",
        sa_column=Column(Text, nullable=False, server_default="active"),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True),
            server_default=func.now(),
            onupdate=func.now(),
            nullable=False,
        )
    )


class StylebookPersonAlias(SQLModel, table=True):
    """Alias string for a canonical person (hybrid provenance)."""

    __tablename__ = "stylebook_person_alias"
    __table_args__ = (
        UniqueConstraint(
            "person_canonical_id",
            "normalized_alias",
            name="uq_stylebook_person_alias_canonical_normalized",
        ),
        Index("ix_stylebook_person_alias_normalized", "normalized_alias"),
    )

    id: int | None = Field(default=None, primary_key=True)
    person_canonical_id: str = Field(
        foreign_key="stylebook_person_canonical.id", ondelete="CASCADE", index=True
    )
    alias_text: str = Field(sa_column=Column(Text, nullable=False))
    normalized_alias: str = Field(sa_column=Column(Text, nullable=False))
    provenance: str = Field(sa_column=Column(Text, nullable=False))
    suppressed: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookPersonMeta(SQLModel, table=True):
    """Typed scalar metadata attributes for a canonical person."""

    __tablename__ = "stylebook_person_meta"
    __table_args__ = (
        UniqueConstraint(
            "stylebook_person_canonical_id",
            "meta_type",
            name="uq_stylebook_person_meta_canonical_type",
        ),
        Index("ix_stylebook_person_meta_type_text", "meta_type", "value_text"),
        Index("ix_stylebook_person_meta_type_number", "meta_type", "value_number"),
        CheckConstraint(
            "value_type IN ('text', 'number', 'boolean')",
            name="ck_stylebook_person_meta_value_type",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    stylebook_person_canonical_id: str = Field(
        foreign_key="stylebook_person_canonical.id",
        ondelete="CASCADE",
        index=True,
    )
    meta_type: str = Field(sa_column=Column(Text, nullable=False, index=True))
    value_type: str = Field(sa_column=Column(Text, nullable=False))
    value_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    value_number: Decimal | None = Field(
        default=None,
        sa_column=Column(Numeric(24, 8), nullable=True),
    )
    value_boolean: bool | None = Field(default=None, sa_column=Column(Boolean, nullable=True))
    added: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    edited: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookOrganizationCanonical(SQLModel, table=True):
    """Canonical organization row within a Stylebook."""

    __tablename__ = "stylebook_organization_canonical"
    __table_args__ = (
        UniqueConstraint(
            "stylebook_id",
            "slug",
            name="uq_stylebook_organization_canonical_stylebook_slug",
        ),
        Index(
            "ix_stylebook_organization_canonical_stylebook_type",
            "stylebook_id",
            "organization_type",
        ),
        Index("ix_sb_org_canon_primary_substrate_org_id", "primary_substrate_organization_id"),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", ondelete="CASCADE", index=True)
    label: str = Field(sa_column=Column(Text, nullable=False))
    slug: str = Field(sa_column=Column(Text, nullable=False))
    organization_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    primary_substrate_organization_id: int | None = Field(
        default=None,
        foreign_key="substrate_organization.id",
        ondelete="SET NULL",
    )
    status: str = Field(
        default="active",
        sa_column=Column(Text, nullable=False, server_default="active"),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True),
            server_default=func.now(),
            onupdate=func.now(),
            nullable=False,
        )
    )


class StylebookOrganizationAlias(SQLModel, table=True):
    """Alias string for a canonical organization (hybrid provenance)."""

    __tablename__ = "stylebook_organization_alias"
    __table_args__ = (
        UniqueConstraint(
            "organization_canonical_id",
            "normalized_alias",
            name="uq_stylebook_organization_alias_canonical_normalized",
        ),
        Index("ix_stylebook_organization_alias_normalized", "normalized_alias"),
    )

    id: int | None = Field(default=None, primary_key=True)
    organization_canonical_id: str = Field(
        foreign_key="stylebook_organization_canonical.id",
        ondelete="CASCADE",
        index=True,
    )
    alias_text: str = Field(sa_column=Column(Text, nullable=False))
    normalized_alias: str = Field(sa_column=Column(Text, nullable=False))
    provenance: str = Field(sa_column=Column(Text, nullable=False))
    suppressed: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookOrganizationMeta(SQLModel, table=True):
    """Typed scalar metadata attributes for a canonical organization."""

    __tablename__ = "stylebook_organization_meta"
    __table_args__ = (
        UniqueConstraint(
            "stylebook_organization_canonical_id",
            "meta_type",
            name="uq_stylebook_organization_meta_canonical_type",
        ),
        Index("ix_stylebook_organization_meta_type_text", "meta_type", "value_text"),
        Index("ix_stylebook_organization_meta_type_number", "meta_type", "value_number"),
        CheckConstraint(
            "value_type IN ('text', 'number', 'boolean')",
            name="ck_stylebook_organization_meta_value_type",
        ),
        Index("ix_sb_org_meta_sb_org_canonical_id", "stylebook_organization_canonical_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    stylebook_organization_canonical_id: str = Field(
        foreign_key="stylebook_organization_canonical.id",
        ondelete="CASCADE",
    )
    meta_type: str = Field(sa_column=Column(Text, nullable=False, index=True))
    value_type: str = Field(sa_column=Column(Text, nullable=False))
    value_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    value_number: Decimal | None = Field(
        default=None,
        sa_column=Column(Numeric(24, 8), nullable=True),
    )
    value_boolean: bool | None = Field(default=None, sa_column=Column(Boolean, nullable=True))
    added: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    edited: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookConnection(SQLModel, table=True):
    """Directed edge between two Stylebook canonicals (polymorphic entity ids).

    Identity scope is ``stylebook_id``: one open edge per
    ``(stylebook_id, ends, coalesce(nature, ''))`` (see ``uq_stylebook_connection_open_edge``).
    Narrative and citations live on ``stylebook_connection_evidence`` children.
    ``project_id`` remains for write provenance / project-scoped lists.

    ``from_entity_id`` / ``to_entity_id`` are TEXT UUID strings for ``location``, ``person``,
    and ``organization``; decimal strings for stub work ids until that catalog uses UUIDs.

    ``closed_at`` null means open; soft-close hides the edge from default public/Stylebook lists.
    """

    __tablename__ = "stylebook_connections"
    __table_args__ = (
        CheckConstraint(
            "currentness IN ('current', 'former', 'unknown')",
            name="ck_stylebook_connection_currentness",
        ),
        Index(
            "ix_stylebook_connection_from",
            "project_id",
            "from_entity_type",
            "from_entity_id",
        ),
        Index(
            "ix_stylebook_connection_to",
            "project_id",
            "to_entity_type",
            "to_entity_id",
        ),
        Index("ix_stylebook_connection_nature", "project_id", "nature"),
        Index(
            "ix_stylebook_connection_currentness_evidence",
            "currentness_evidence_id",
        ),
        Index(
            "ix_stylebook_connection_sb_from",
            "stylebook_id",
            "from_entity_type",
            "from_entity_id",
        ),
        Index(
            "ix_stylebook_connection_sb_to",
            "stylebook_id",
            "to_entity_type",
            "to_entity_id",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    stylebook_id: int | None = Field(
        default=None,
        foreign_key="stylebook.id",
    )
    from_entity_type: str = Field(sa_column=Column(Text, nullable=False, index=True))
    from_entity_id: str = Field(sa_column=Column(Text, nullable=False, index=True))
    to_entity_type: str = Field(sa_column=Column(Text, nullable=False, index=True))
    to_entity_id: str = Field(sa_column=Column(Text, nullable=False, index=True))
    nature: str | None = Field(default=None, sa_column=Column(Text, nullable=True, index=True))
    currentness: str = Field(
        default="unknown",
        sa_column=Column(Text, nullable=False, server_default="unknown"),
    )
    currentness_as_of: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    currentness_evidence_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("stylebook_connection_evidence.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    closed_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookConnectionEvidence(SQLModel, table=True):
    """Citation / provenance row for a Stylebook connection (one edge, many evidence)."""

    __tablename__ = "stylebook_connection_evidence"
    __table_args__ = (
        CheckConstraint(
            "asserted_currentness IN ('current', 'former', 'unspecified')",
            name="ck_stylebook_conn_evidence_currentness",
        ),
        CheckConstraint(
            "currentness_review_source IN ('unreviewed', 'llm', 'manual', 'deterministic')",
            name="ck_stylebook_conn_evidence_review_source",
        ),
        Index("ix_stylebook_conn_evidence_connection", "connection_id", "created_at"),
        Index("ix_stylebook_conn_evidence_article", "article_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    connection_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("stylebook_connections.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    article_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("substrate_article.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    quote: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    reason: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    confidence: float | None = Field(default=None)
    source: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    prompt_version: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    run_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    processed_item_id: int | None = Field(default=None)
    match_basis: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    asserted_currentness: str = Field(
        default="unspecified",
        sa_column=Column(Text, nullable=False, server_default="unspecified"),
    )
    currentness_review_source: str = Field(
        default="unreviewed",
        sa_column=Column(Text, nullable=False, server_default="unreviewed"),
    )
    observed_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    payload_json: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class StylebookConnectionNatureCustom(SQLModel, table=True):
    """Org/Stylebook custom connection nature (escape hatch beside the code catalog)."""

    __tablename__ = "stylebook_connection_nature_custom"
    __table_args__ = (
        UniqueConstraint(
            "stylebook_id",
            "slug",
            name="uq_stylebook_connection_nature_custom_slug",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    stylebook_id: int = Field(foreign_key="stylebook.id", index=True)
    slug: str = Field(sa_column=Column(Text, nullable=False))
    label: str = Field(sa_column=Column(Text, nullable=False))
    equivalent_to: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    temporal_kind: str = Field(
        default="dynamic",
        sa_column=Column(Text, nullable=False, server_default="dynamic"),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
