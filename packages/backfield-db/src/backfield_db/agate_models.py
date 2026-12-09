"""Agate graph, run, processed item, timing, template, and ingestion tables (``agate_*``)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlmodel import Field, SQLModel

from backfield_db.model_types import new_uuid


class AgateGraph(SQLModel, table=True):
    __tablename__ = "agate_graph"

    id: str = Field(default_factory=new_uuid, primary_key=True)
    name: str = Field(sa_column=Column(Text, nullable=False))
    description: str = Field(default="", sa_column=Column(Text, nullable=False, server_default=""))
    spec_json: str = Field(sa_column=Column(Text, nullable=False))
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="RESTRICT", index=True)
    public_run_enabled: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class AgateRun(SQLModel, table=True):
    __tablename__ = "agate_run"

    id: str = Field(default_factory=new_uuid, primary_key=True)
    graph_id: str = Field(foreign_key="agate_graph.id", index=True)
    status: str = Field(default="pending", sa_column=Column(Text, nullable=False))
    #: Explicit execution attempt (1-based). Incremented only when a terminal run is
    #: explicitly rerun; worker claim/recovery keeps the current attempt.
    execution_attempt: int = Field(
        default=1,
        sa_column=Column(Integer, nullable=False, server_default=text("1")),
    )
    result_json: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    error_message: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    #: When true, the next DBOutput persist for this run replaces pipeline geography per article.
    replace_article_geography_on_persist: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class AgateS3IngestionLedger(SQLModel, table=True):
    """Cross-run idempotency ledger for S3 Input object revisions."""

    __tablename__ = "agate_s3_ingestion_ledger"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "source_id",
            "logical_item_id",
            "content_fingerprint",
            name="uq_agate_s3_ingestion_ledger_revision",
        ),
        Index(
            "ix_agate_s3_ingestion_ledger_source_item",
            "project_id",
            "source_id",
            "logical_item_id",
        ),
        Index("ix_agate_s3_ingestion_ledger_status_lease", "status", "lease_expires_at"),
        Index("ix_agate_s3_ingestion_ledger_project", "project_id"),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    project_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("backfield_project.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    source_id: str = Field(sa_column=Column(Text, nullable=False))
    logical_item_id: str = Field(sa_column=Column(Text, nullable=False))
    bucket: str = Field(sa_column=Column(Text, nullable=False))
    key: str = Field(sa_column=Column(Text, nullable=False))
    version_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    content_fingerprint: str = Field(sa_column=Column(Text, nullable=False))
    etag: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    size_bytes: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    last_modified: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    status: str = Field(sa_column=Column(Text, nullable=False))
    claim_token: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    lease_expires_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    attempt_count: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default=text("0")),
    )
    flow_run_id: str | None = Field(
        default=None,
        sa_column=Column(
            Text,
            ForeignKey("agate_run.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    processed_item_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("agate_processed_item.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    first_seen_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    started_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    completed_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    last_error: str | None = Field(default=None, sa_column=Column(Text, nullable=True))


class AgateProcessedItem(SQLModel, table=True):
    """Per-S3-object execution unit for S3Input batch runs (parent ``agate_run``)."""

    __tablename__ = "agate_processed_item"
    __table_args__ = (Index("ix_agate_processed_item_run_status", "run_id", "status"),)

    id: int | None = Field(default=None, primary_key=True)
    run_id: str = Field(foreign_key="agate_run.id", ondelete="CASCADE")
    source_file: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    input_json: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    status: str = Field(
        default="pending",
        sa_column=Column(Text, nullable=False),
    )
    error_message: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    result_json: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    #: Human review overlay (JSON text); immutable model output stays in ``result_json``.
    overlay_json: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    overlay_version: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default=text("0")),
    )
    #: Materialized model + overlay for JSON export; immutable output stays in ``result_json``.
    reviewed_output_json: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    #: When true, next DBOutput persist replaces pipeline geography for this item's article.
    replace_article_geography_on_persist: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
    )
    started_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    #: Denormalized link for public article provenance and hub queries (set on persist).
    substrate_article_id: int | None = Field(
        default=None,
        foreign_key="substrate_article.id",
        ondelete="SET NULL",
        index=True,
    )
    #: S3 ingestion ledger revision claimed for this item (idempotent batch path).
    ingestion_ledger_id: str | None = Field(
        default=None,
        sa_column=Column(
            Text,
            ForeignKey("agate_s3_ingestion_ledger.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class AgateNodeTiming(SQLModel, table=True):
    """Per-node wall-clock timing for a processed item graph execution."""

    __tablename__ = "agate_node_timing"
    __table_args__ = (Index("ix_agate_node_timing_node_type", "node_type"),)

    id: str = Field(default_factory=new_uuid, primary_key=True)
    run_id: str = Field(
        sa_column=Column(
            Text,
            ForeignKey("agate_run.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    processed_item_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("agate_processed_item.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    node_id: str = Field(sa_column=Column(Text, nullable=False))
    node_type: str = Field(sa_column=Column(Text, nullable=False))
    elapsed_s: float = Field(sa_column=Column(Float, nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class AgateTemplate(SQLModel, table=True):
    __tablename__ = "agate_template"

    id: str = Field(default_factory=new_uuid, primary_key=True)
    name: str = Field(sa_column=Column(Text, nullable=False))
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    category: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    spec_json: str = Field(sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class AgateRunOutputArticle(SQLModel, table=True):
    """Immutable association between one run execution attempt and a persisted article."""

    __tablename__ = "agate_run_output_article"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "execution_attempt",
            "article_id",
            name="uq_agate_run_output_article_attempt",
        ),
        Index("ix_agate_run_output_article_run_attempt", "run_id", "execution_attempt"),
        Index("ix_agate_run_output_article_article", "article_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    run_id: str = Field(
        sa_column=Column(
            Text,
            ForeignKey("agate_run.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    execution_attempt: int = Field(sa_column=Column(Integer, nullable=False))
    article_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("substrate_article.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    processed_item_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("agate_processed_item.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
