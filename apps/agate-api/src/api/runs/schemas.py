"""Request and response models for run routes."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

DEFAULT_AI_COST_CURRENCY = "USD"


class AiCostNodeBreakdown(BaseModel):
    node_id: str | None
    node_type: str | None = None
    estimated_total: Decimal


class GeocoderProviderHealthOut(BaseModel):
    provider: str
    auth_error: int = 0
    rate_limit: int = 0
    http_error: int = 0


class RunEstimatedAiCostOut(BaseModel):
    run_id: str
    currency: str
    estimated_total: Decimal
    incomplete_estimate: bool
    attempt_count: int
    node_breakdown: list[AiCostNodeBreakdown]
    geocoder_provider_health: list[GeocoderProviderHealthOut] = []
    geocoder_degraded: bool = False


class RunCreate(BaseModel):
    graph_id: str
    replace_article_geography_on_persist: bool = False


class ProcessedItemOut(BaseModel):
    """Row from ``agate_processed_item`` (S3 batch and future multi-item runs)."""

    id: int
    run_id: str
    source_file: str | None = None
    input_preview: str | None = None
    status: str
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    duration_ms: float | None = None
    estimated_ai_cost: Decimal = Decimal("0")
    estimated_ai_cost_incomplete: bool = False
    estimated_ai_cost_currency: str = DEFAULT_AI_COST_CURRENCY


class ProcessedItemNodeTimingOut(BaseModel):
    node_id: str
    node_type: str
    elapsed_ms: float


class ArticleContextOut(BaseModel):
    """Article text for verification UI (substrate-backed or inline fallback)."""

    article_id: int | None = None
    headline: str | None = None
    body: str = ""
    resolution: Literal["substrate", "inline_fallback", "none"]
    reason: str | None = None


class ProcessedItemConnectionEdgeOut(BaseModel):
    """One auto-created connection edge for processed item detail."""

    from_display_name: str
    to_display_name: str
    description: str | None = None
    nature: str | None = None
    confidence: float | None = None


class ProcessedItemConnectionsOut(BaseModel):
    """Compact automatic connections status for processed item detail."""

    status: Literal[
        "disabled",
        "ineligible",
        "pending",
        "running",
        "succeeded",
        "failed",
    ]
    enabled: bool = False
    created_count: int = 0
    edges: list[ProcessedItemConnectionEdgeOut] = Field(default_factory=list)
    error: str | None = None


class ProcessedItemSemanticIndexingOut(BaseModel):
    """Compact semantic indexing status for processed item detail."""

    status: Literal[
        "not_enabled",
        "pending",
        "running",
        "succeeded",
        "partial",
        "failed",
    ]
    enabled: bool = False
    document_count: int = 0
    indexed_count: int = 0
    pending_count: int = 0
    failed_count: int = 0
    indexed_at: datetime | None = None
    embedding_model: str | None = None
    error: str | None = None


class ProcessedItemArticleEmbeddingOut(BaseModel):
    """Compact article embedding status for processed item detail."""

    status: Literal[
        "not_present",
        "pending",
        "running",
        "succeeded",
        "skipped",
        "failed",
    ]
    present: bool = False
    persisted: bool = False
    embedding_model: str | None = None
    embedding_dimensions: int | None = None
    embedded_at: datetime | None = None
    error: str | None = None


class ProcessedItemArticleMetaRowOut(BaseModel):
    """One persisted article metadata tag for processed item Meta review."""

    id: int
    meta_type: str
    category: str
    rationale: str
    confidence: float
    prompt_preset: str | None = None
    updated_at: datetime | None = None
    source: Literal["model", "review"] = "model"


class ProcessedItemArticleMetaPatchIn(BaseModel):
    category: str = Field(min_length=1)


class ProcessedItemArticleMetaCreateIn(BaseModel):
    meta_type: str = Field(min_length=1)
    category: str = Field(min_length=1)
    rationale: str | None = None
    confidence: float | None = None
    prompt_preset: str | None = None


class ProcessedItemDetailOut(BaseModel):
    """Single processed item for run detail / item drill-down."""

    id: int
    run_id: str
    #: True for UI-only ``items/1`` when the run has no ``agate_processed_item`` rows.
    synthetic: bool = False
    source_file: str | None = None
    input_preview: str | None = None
    input: dict[str, Any]
    output: dict[str, Any] | None = None
    node_outputs: dict[str, Any] | None = None
    node_logs: dict[str, list[str]] | None = None
    status: str
    error: str | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    duration_ms: float | None = None
    node_timings: list[ProcessedItemNodeTimingOut] = Field(default_factory=list)
    estimated_ai_cost: Decimal = Decimal("0")
    estimated_ai_cost_incomplete: bool = False
    estimated_ai_cost_currency: str = DEFAULT_AI_COST_CURRENCY
    #: Human review overlay (mutable); model output stays in ``output`` / ``node_outputs``.
    overlay: dict[str, Any] | None = None
    overlay_version: int = 0
    #: Materialized model output + overlay for export; ``null`` when no review content saved.
    reviewed_output: dict[str, Any] | None = None
    #: Single merged lane: model + user places with provenance.
    #: See ``docs/api/processed-item-review.md``.
    merged_locations: list[dict[str, Any]] = Field(default_factory=list)
    #: Single merged lane: model + user people with provenance.
    #: See ``docs/api/processed-item-review.md``.
    merged_people: list[dict[str, Any]] = Field(default_factory=list)
    #: Single merged lane: model + user organizations with provenance.
    #: See ``docs/api/processed-item-review.md``.
    merged_organizations: list[dict[str, Any]] = Field(default_factory=list)
    #: Overlay patches whose anchor no longer exists in current model output.
    stale_overlay_entries: list[dict[str, Any]] = Field(default_factory=list)
    stale_people_overlay_entries: list[dict[str, Any]] = Field(default_factory=list)
    stale_organizations_overlay_entries: list[dict[str, Any]] = Field(default_factory=list)
    #: Resolved article body/headline for the item (see ``docs/api/processed-item-review.md``).
    article_context: ArticleContextOut
    #: Semantic search indexing status from Backfield Output.
    #: See ``docs/api/processed-item-review.md``.
    semantic_indexing: ProcessedItemSemanticIndexingOut
    #: Article-level text embedding from Embed Text (see ``docs/api/processed-item-review.md``).
    article_embedding: ProcessedItemArticleEmbeddingOut
    #: Persisted article metadata tags for Meta review (see ``docs/api/processed-item-review.md``).
    article_meta: list[ProcessedItemArticleMetaRowOut] = Field(default_factory=list)
    #: Automatic Stylebook connections status from Backfield Output.
    connections: ProcessedItemConnectionsOut


class ProcessedItemOverlayPatchIn(BaseModel):
    """Body for ``PATCH …/items/{item_id}`` — replaces stored overlay JSON."""

    overlay: dict[str, Any]


class UseCurrentFlowBody(BaseModel):
    """Optional body for rerun and replay: execute the current saved flow."""

    use_current_flow: bool = False
    #: One rerun attempt keeps going after Processing Guard limits are exceeded.
    continue_past_processing_guard: bool = False


class RerunItemResponse(BaseModel):
    """Response when re-queuing a single batch processed item."""

    item_id: int
    run_id: str
    status: str
    message: str


class S3SyncItemResponse(BaseModel):
    """Response when queueing an S3 Output re-sync for a processed item."""

    item_id: int
    run_id: str
    message: str


class RunOut(BaseModel):
    id: str
    graph_id: str
    project_id: int
    status: str
    result: dict | list | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
    total_items: int = 0
    pending_items: int = 0
    running_items: int = 0
    succeeded_items: int = 0
    failed_items: int = 0
    needs_attention_items: int = 0
    processed_items: list[ProcessedItemOut] = []
    #: Sum of ``BackfieldAiCallRecord`` rows with ``processed_item_id IS NULL`` (single-graph runs).
    whole_run_ai_cost_estimate: Decimal = Decimal("0")
    whole_run_ai_cost_incomplete: bool = False
    whole_run_ai_cost_currency: str = DEFAULT_AI_COST_CURRENCY
    #: Sum of all tracked LLM costs for this run (whole-graph + per processed item).
    estimated_ai_cost_total: Decimal = Decimal("0")
    estimated_ai_cost_total_incomplete: bool = False
    #: Flow spec pinned on ``result_json`` at run start (S3 batch setup or single-item create).
    graph_spec_snapshot_json: str | None = None
    #: ``True`` when live flow differs from ``graph_spec_snapshot_json``; ``None`` without snapshot.
    flow_changed_since_run: bool | None = None


class S3BatchSummaryOut(BaseModel):
    """Scan counters from S3 batch setup (``result_json.s3_batch``)."""

    total_json_objects: int = 0
    skipped_invalid: int = 0
    skipped_cap: int = 0
    skipped_unchanged: int = 0
    skipped_claim_conflict: int = 0
    valid_executed: int = 0


class RunStatusOut(BaseModel):
    """Compact status for active-run polling without processed-item rows."""

    id: str
    graph_id: str
    project_id: int
    status: str
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
    total_items: int = 0
    pending_items: int = 0
    running_items: int = 0
    succeeded_items: int = 0
    failed_items: int = 0
    needs_attention_items: int = 0
    estimated_ai_cost_total: Decimal = Decimal("0")
    estimated_ai_cost_total_incomplete: bool = False
    graph_spec_snapshot_json: str | None = None
    flow_changed_since_run: bool | None = None
    s3_batch: S3BatchSummaryOut | None = None


class ProcessedItemsPageOut(BaseModel):
    """Paged processed-item summary rows for a run detail table."""

    run_id: str
    total: int
    limit: int
    offset: int
    sort: str
    direction: Literal["asc", "desc"]
    items: list[ProcessedItemOut]
