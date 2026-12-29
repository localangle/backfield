"""Shared content and entity substrate tables (``substrate_*``).

Articles, images, entities, mentions, and the location cache.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import ConfigDict
from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlmodel import Field, SQLModel

from backfield_db.model_types import JSONB_ON_POSTGRES, PostgresGeometry


class SubstrateArticle(SQLModel, table=True):
    """Project-scoped article/content item used by stateful ingestion."""

    __tablename__ = "substrate_article"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "external_source",
            "external_id",
            name="uq_substrate_article_project_external",
        ),
        UniqueConstraint("project_id", "url", name="uq_substrate_article_project_url"),
        Index("idx_substrate_article_project_pub_date", "project_id", "pub_date"),
        Index("idx_substrate_article_project_published", "project_id", "published"),
        Index("idx_substrate_article_project_updated", "project_id", "updated"),
        Index("idx_substrate_article_project_entry_id", "project_id", "entry_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    external_source: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    external_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    url: str | None = Field(default=None, sa_column=Column(Text, nullable=True, index=True))
    headline: str = Field(sa_column=Column(Text, nullable=False, index=True))
    author: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    pub_date: date | None = Field(default=None, index=True)
    published: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    updated: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    entry_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    s3_bucket: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    s3_key: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    text: str = Field(sa_column=Column(Text, nullable=False))
    source_run_id: str | None = Field(
        default=None, foreign_key="agate_run.id", ondelete="SET NULL", index=True
    )
    source_item_id: int | None = Field(default=None)
    added: bool = Field(default=False, index=True)
    edited: bool = Field(default=False, index=True)
    deleted: bool = Field(default=False, index=True)
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class SubstrateImage(SQLModel, table=True):
    """Image attached to a substrate article row."""

    __tablename__ = "substrate_image"
    __table_args__ = (
        UniqueConstraint("article_id", "image_id", name="uq_substrate_image_article_image_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    article_id: int = Field(foreign_key="substrate_article.id", ondelete="CASCADE", index=True)
    image_id: str = Field(sa_column=Column(Text, nullable=False, index=True))
    url: str = Field(sa_column=Column(Text, nullable=False))
    caption: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    credit: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class SubstrateLocation(SQLModel, table=True):
    """Durable shared location entity for stateful article ingestion."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    __tablename__ = "substrate_location"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "external_source",
            "external_id",
            name="uq_substrate_location_project_external",
        ),
        UniqueConstraint(
            "project_id",
            "identity_fingerprint",
            name="uq_substrate_location_project_fingerprint",
        ),
        Index("idx_substrate_location_project_status", "project_id", "status"),
        Index("idx_substrate_location_project_name", "project_id", "normalized_name"),
        Index("idx_substrate_location_project_type", "project_id", "location_type"),
        Index(
            "ix_substrate_location_project_canonical",
            "project_id",
            "stylebook_location_canonical_id",
        ),
        Index(
            "ix_substrate_location_project_link_status",
            "project_id",
            "canonical_link_status",
        ),
        Index("idx_substrate_location_project_h3_resolution", "project_id", "h3_resolution"),
        Index("idx_substrate_location_project_h3_cell", "project_id", "h3_cell"),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    name: str = Field(sa_column=Column(Text, nullable=False))
    normalized_name: str = Field(sa_column=Column(Text, nullable=False, index=True))
    location_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    status: str = Field(
        default="provisional",
        sa_column=Column(Text, nullable=False, server_default="provisional"),
    )
    stylebook_location_canonical_id: str | None = Field(
        default=None,
        foreign_key="stylebook_location_canonical.id",
        ondelete="SET NULL",
        index=True,
    )
    canonical_link_status: str = Field(
        default="unlinked",
        sa_column=Column(Text, nullable=False, server_default="unlinked"),
    )
    canonical_review_reasons_json: list[Any] | dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    external_source: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    external_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    identity_fingerprint: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    geocode_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    geocode_layer: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    formatted_address: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    source_kind: str = Field(
        default="unknown",
        sa_column=Column(Text, nullable=False, server_default="unknown"),
    )
    source_details_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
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
        sa_column=Column(JSON, nullable=True),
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
    # GeocodeAgent structured router audit (from ``agate_geocode_router_audit``).
    geocode_router_audit_json: dict[str, Any] | list[Any] | None = Field(
        default=None,
        sa_column=Column(JSONB_ON_POSTGRES, nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class SubstrateLocationMention(SQLModel, table=True):
    """One aggregate article-to-location association."""

    __tablename__ = "substrate_location_mention"
    __table_args__ = (
        UniqueConstraint(
            "article_id",
            "location_id",
            name="uq_substrate_location_mention_article_location",
        ),
        Index(
            "idx_substrate_location_mention_article_review",
            "article_id",
            "needs_review",
            "deleted",
        ),
        Index("idx_substrate_location_mention_location", "location_id", "deleted"),
    )

    id: int | None = Field(default=None, primary_key=True)
    article_id: int = Field(foreign_key="substrate_article.id", ondelete="CASCADE", index=True)
    location_id: int = Field(foreign_key="substrate_location.id", ondelete="CASCADE", index=True)
    role_in_story: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    nature: str | None = Field(default=None, sa_column=Column(Text, nullable=True, index=True))
    nature_secondary_tags_json: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    # Whether the location's stored geometry IS this article's event ("coextensive")
    # or merely CONTAINS it ("within_place"). It lives on the mention, not on the
    # location, because one location row serves many articles: Annapolis is the whole
    # story in one and the container of a single shooting in the next.
    #
    # NULL is a third state, not a default. Nothing was recorded, so no containment
    # claim can be read off this row either way.
    #
    # Derived from the location's geometry when that geometry is a point, and taken
    # from the extractor otherwise. A derived value can go stale if an editor later
    # redraws the shared location row; re-ingesting the article recomputes it.
    extent: str | None = Field(default=None, sa_column=Column(Text, nullable=True, index=True))
    needs_review: bool = Field(default=False, index=True)
    review_data_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    added: bool = Field(default=False, index=True)
    edited: bool = Field(default=False, index=True)
    deleted: bool = Field(default=False, index=True)
    source_kind: str = Field(
        default="unknown",
        sa_column=Column(Text, nullable=False, server_default="unknown"),
    )
    source_details_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class SubstrateLocationMentionOccurrence(SQLModel, table=True):
    """Supporting textual evidence for a location mention aggregate."""

    __tablename__ = "substrate_location_mention_occurrence"
    __table_args__ = (
        Index(
            "idx_substrate_location_occurrence_mention_source",
            "location_mention_id",
            "source_kind",
            "suppressed",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    location_mention_id: int = Field(
        foreign_key="substrate_location_mention.id", ondelete="CASCADE", index=True
    )
    source_kind: str = Field(
        default="system_extraction",
        sa_column=Column(Text, nullable=False, server_default="system_extraction"),
    )
    source_details_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    mention_text: str = Field(sa_column=Column(Text, nullable=False))
    quote_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    start_char: int | None = Field(default=None)
    end_char: int | None = Field(default=None)
    occurrence_order: int | None = Field(default=None)
    labels_json: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    suppressed: bool = Field(default=False, index=True)
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class SubstratePerson(SQLModel, table=True):
    """Durable shared person entity for stateful article ingestion."""

    __tablename__ = "substrate_person"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "external_source",
            "external_id",
            name="uq_substrate_person_project_external",
        ),
        UniqueConstraint(
            "project_id",
            "identity_fingerprint",
            name="uq_substrate_person_project_fingerprint",
        ),
        Index("idx_substrate_person_project_status", "project_id", "status"),
        Index("idx_substrate_person_project_name", "project_id", "normalized_name"),
        Index("idx_substrate_person_project_type", "project_id", "person_type"),
        Index(
            "idx_substrate_person_project_public_figure",
            "project_id",
            "public_figure",
        ),
        Index(
            "ix_substrate_person_project_sort_key",
            "project_id",
            "sort_key",
        ),
        Index(
            "ix_substrate_person_project_canonical",
            "project_id",
            "stylebook_person_canonical_id",
        ),
        Index(
            "ix_substrate_person_project_link_status",
            "project_id",
            "canonical_link_status",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    name: str = Field(sa_column=Column(Text, nullable=False))
    normalized_name: str = Field(sa_column=Column(Text, nullable=False, index=True))
    title: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    affiliation: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    public_figure: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    person_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    sort_key: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    status: str = Field(
        default="provisional",
        sa_column=Column(Text, nullable=False, server_default="provisional"),
    )
    stylebook_person_canonical_id: str | None = Field(
        default=None,
        foreign_key="stylebook_person_canonical.id",
        ondelete="SET NULL",
        index=True,
    )
    canonical_link_status: str = Field(
        default="unlinked",
        sa_column=Column(Text, nullable=False, server_default="unlinked"),
    )
    canonical_review_reasons_json: list[Any] | dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    external_source: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    external_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    identity_fingerprint: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    source_kind: str = Field(
        default="unknown",
        sa_column=Column(Text, nullable=False, server_default="unknown"),
    )
    source_details_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class SubstratePersonMention(SQLModel, table=True):
    """One aggregate article-to-person association."""

    __tablename__ = "substrate_person_mention"
    __table_args__ = (
        UniqueConstraint(
            "article_id",
            "person_id",
            name="uq_substrate_person_mention_article_person",
        ),
        Index(
            "idx_substrate_person_mention_article_review",
            "article_id",
            "needs_review",
            "deleted",
        ),
        Index("idx_substrate_person_mention_person", "person_id", "deleted"),
    )

    id: int | None = Field(default=None, primary_key=True)
    article_id: int = Field(foreign_key="substrate_article.id", ondelete="CASCADE", index=True)
    person_id: int = Field(foreign_key="substrate_person.id", ondelete="CASCADE", index=True)
    role_in_story: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    nature: str | None = Field(default=None, sa_column=Column(Text, nullable=True, index=True))
    nature_secondary_tags_json: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    needs_review: bool = Field(default=False, index=True)
    review_data_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    added: bool = Field(default=False, index=True)
    edited: bool = Field(default=False, index=True)
    deleted: bool = Field(default=False, index=True)
    source_kind: str = Field(
        default="unknown",
        sa_column=Column(Text, nullable=False, server_default="unknown"),
    )
    source_details_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class SubstratePersonMentionOccurrence(SQLModel, table=True):
    """Supporting textual evidence for a person mention aggregate."""

    __tablename__ = "substrate_person_mention_occurrence"
    __table_args__ = (
        Index(
            "idx_substrate_person_occurrence_mention_source",
            "person_mention_id",
            "source_kind",
            "suppressed",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    person_mention_id: int = Field(
        foreign_key="substrate_person_mention.id", ondelete="CASCADE", index=True
    )
    source_kind: str = Field(
        default="system_extraction",
        sa_column=Column(Text, nullable=False, server_default="system_extraction"),
    )
    source_details_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    mention_text: str = Field(sa_column=Column(Text, nullable=False))
    quote_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    start_char: int | None = Field(default=None)
    end_char: int | None = Field(default=None)
    occurrence_order: int | None = Field(default=None)
    labels_json: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    suppressed: bool = Field(default=False, index=True)
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class SubstrateOrganization(SQLModel, table=True):
    """Durable shared organization entity for stateful article ingestion."""

    __tablename__ = "substrate_organization"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "external_source",
            "external_id",
            name="uq_substrate_organization_project_external",
        ),
        UniqueConstraint(
            "project_id",
            "identity_fingerprint",
            name="uq_substrate_organization_project_fingerprint",
        ),
        Index("idx_substrate_organization_project_status", "project_id", "status"),
        Index("idx_substrate_organization_project_name", "project_id", "normalized_name"),
        Index("idx_substrate_organization_project_type", "project_id", "organization_type"),
        Index(
            "ix_substrate_organization_project_canonical",
            "project_id",
            "stylebook_organization_canonical_id",
        ),
        Index(
            "ix_substrate_organization_project_link_status",
            "project_id",
            "canonical_link_status",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    name: str = Field(sa_column=Column(Text, nullable=False))
    normalized_name: str = Field(sa_column=Column(Text, nullable=False, index=True))
    organization_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    status: str = Field(
        default="provisional",
        sa_column=Column(Text, nullable=False, server_default="provisional"),
    )
    stylebook_organization_canonical_id: str | None = Field(
        default=None,
        foreign_key="stylebook_organization_canonical.id",
        ondelete="SET NULL",
        index=True,
    )
    canonical_link_status: str = Field(
        default="unlinked",
        sa_column=Column(Text, nullable=False, server_default="unlinked"),
    )
    canonical_review_reasons_json: list[Any] | dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    external_source: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    external_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    identity_fingerprint: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    source_kind: str = Field(
        default="unknown",
        sa_column=Column(Text, nullable=False, server_default="unknown"),
    )
    source_details_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class SubstrateOrganizationMention(SQLModel, table=True):
    """One aggregate article-to-organization association."""

    __tablename__ = "substrate_organization_mention"
    __table_args__ = (
        UniqueConstraint(
            "article_id",
            "organization_id",
            name="uq_substrate_organization_mention_article_organization",
        ),
        Index(
            "idx_substrate_organization_mention_article_review",
            "article_id",
            "needs_review",
            "deleted",
        ),
        Index("idx_substrate_organization_mention_organization", "organization_id", "deleted"),
    )

    id: int | None = Field(default=None, primary_key=True)
    article_id: int = Field(foreign_key="substrate_article.id", ondelete="CASCADE", index=True)
    organization_id: int = Field(
        foreign_key="substrate_organization.id", ondelete="CASCADE", index=True
    )
    role_in_story: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    nature: str | None = Field(default=None, sa_column=Column(Text, nullable=True, index=True))
    nature_secondary_tags_json: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    needs_review: bool = Field(default=False, index=True)
    review_data_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    added: bool = Field(default=False, index=True)
    edited: bool = Field(default=False, index=True)
    deleted: bool = Field(default=False, index=True)
    source_kind: str = Field(
        default="unknown",
        sa_column=Column(Text, nullable=False, server_default="unknown"),
    )
    source_details_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class SubstrateOrganizationMentionOccurrence(SQLModel, table=True):
    """Supporting textual evidence for an organization mention aggregate."""

    __tablename__ = "substrate_organization_mention_occurrence"
    __table_args__ = (
        Index(
            "idx_substrate_organization_occurrence_mention_source",
            "organization_mention_id",
            "source_kind",
            "suppressed",
        ),
        Index("ix_sub_org_mention_occ_org_mention_id", "organization_mention_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    organization_mention_id: int = Field(
        foreign_key="substrate_organization_mention.id",
        ondelete="CASCADE",
    )
    source_kind: str = Field(
        default="system_extraction",
        sa_column=Column(Text, nullable=False, server_default="system_extraction"),
    )
    source_details_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    mention_text: str = Field(sa_column=Column(Text, nullable=False))
    quote_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    start_char: int | None = Field(default=None)
    end_char: int | None = Field(default=None)
    occurrence_order: int | None = Field(default=None)
    labels_json: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    suppressed: bool = Field(default=False, index=True)
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class SubstrateLocationCache(SQLModel, table=True):
    """Project-scoped dumb cache of external geocoding or resolution results."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    __tablename__ = "substrate_location_cache"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "query_fingerprint",
            name="uq_substrate_location_cache_project_query",
        ),
        Index("idx_substrate_location_cache_project_query_text", "project_id", "normalized_query"),
        Index("idx_substrate_location_cache_project_type", "project_id", "location_type"),
        Index("idx_substrate_location_cache_project_h3_resolution", "project_id", "h3_resolution"),
        Index("idx_substrate_location_cache_project_h3_cell", "project_id", "h3_cell"),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    query_text: str = Field(sa_column=Column(Text, nullable=False))
    normalized_query: str = Field(sa_column=Column(Text, nullable=False, index=True))
    query_fingerprint: str = Field(sa_column=Column(Text, nullable=False))
    request_components_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    external_source: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    external_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    location_name: str = Field(sa_column=Column(Text, nullable=False))
    location_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    geocode_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    geocode_layer: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    formatted_address: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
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
        sa_column=Column(JSON, nullable=True),
    )
    geometry_kind: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    # The stored boundary whose outline is the shape of this row, as on substrate_location.
    boundary_id: int | None = Field(
        default=None,
        foreign_key="backfield_boundary.id",
        ondelete="SET NULL",
        index=True,
    )
    h3_cell: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    h3_resolution: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    response_payload_json: dict | None = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
    )
    expires_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
