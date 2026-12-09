"""Processed item detail assembly, review overlay storage, and custom record re-persistence."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from api.processed_item import (
    build_merged_locations_lane,
    build_merged_organizations_lane,
    build_merged_people_lane,
    build_processed_item_article_context,
    build_reviewed_output,
    enrich_merged_locations_for_review,
    enrich_merged_organizations_for_review,
    enrich_merged_people_for_review,
)
from api.processed_item.custom_records_merge import (
    custom_records_overlay_has_content,
    reviewed_custom_records_block,
)
from api.runs.processed_items import (
    any_agate_processed_items,
    node_timings_for_processed_item,
    processed_item_input_preview,
    processed_item_processing_duration_ms,
)
from api.runs.run_state import graph_project_id
from api.runs.schemas import (
    ArticleContextOut,
    ProcessedItemArticleEmbeddingOut,
    ProcessedItemArticleMetaRowOut,
    ProcessedItemConnectionsOut,
    ProcessedItemDetailOut,
    ProcessedItemSemanticIndexingOut,
)
from backfield_db import (
    AgateProcessedItem,
    AgateRun,
)
from backfield_entities.connections.processed_item import (
    build_processed_item_connections_summary,
)
from backfield_entities.ingest.article_embedding.processed_item import (
    build_processed_item_article_embedding_summary,
)
from backfield_entities.ingest.article_metadata.processed_item import (
    build_processed_item_article_meta_rows,
)
from backfield_entities.ingest.custom_record.persist import (
    persist_custom_records_after_db_output,
)
from backfield_entities.ingest.semantic_indexing.processed_item import (
    build_processed_item_semantic_indexing_summary,
)
from fastapi import HTTPException, status
from sqlmodel import Session


def _processed_item_semantic_indexing(
    session: Session,
    *,
    project_id: int,
    item_status: str,
    output_obj: dict[str, Any] | None,
    article_id: int | None,
    item_updated_at: datetime,
) -> ProcessedItemSemanticIndexingOut:
    summary = build_processed_item_semantic_indexing_summary(
        session,
        project_id=project_id,
        item_status=item_status,
        result_obj=output_obj,
        article_id=article_id,
        item_updated_at=item_updated_at,
    )
    return ProcessedItemSemanticIndexingOut.model_validate(summary)


def _processed_item_article_embedding(
    session: Session,
    *,
    item_status: str,
    output_obj: dict[str, Any] | None,
    article_id: int | None,
    item_updated_at: datetime,
) -> ProcessedItemArticleEmbeddingOut:
    summary = build_processed_item_article_embedding_summary(
        session,
        item_status=item_status,
        result_obj=output_obj,
        article_id=article_id,
        item_updated_at=item_updated_at,
    )
    return ProcessedItemArticleEmbeddingOut.model_validate(summary)


def _processed_item_article_meta(
    session: Session,
    *,
    article_id: int | None,
    overlay: dict[str, Any] | None,
    output_obj: dict[str, Any] | None = None,
) -> list[ProcessedItemArticleMetaRowOut]:
    rows = build_processed_item_article_meta_rows(
        session,
        article_id=article_id,
        overlay=overlay,
        output=output_obj,
    )
    return [ProcessedItemArticleMetaRowOut.model_validate(row) for row in rows]


def _processed_item_connections(
    *,
    item_status: str,
    output_obj: dict[str, Any] | None,
) -> ProcessedItemConnectionsOut:
    summary = build_processed_item_connections_summary(
        item_status=item_status,
        result_obj=output_obj,
    )
    return ProcessedItemConnectionsOut.model_validate(summary)


def detail_from_agate_processed_row(
    row: AgateProcessedItem,
    *,
    session: Session,
    project_id: int,
    estimated_ai_cost: Decimal,
    estimated_ai_cost_incomplete: bool,
    estimated_ai_cost_currency: str,
) -> ProcessedItemDetailOut:
    input_obj: dict[str, Any] = {}
    if row.input_json:
        try:
            parsed = json.loads(row.input_json)
            if isinstance(parsed, dict):
                input_obj = parsed
        except json.JSONDecodeError:
            input_obj = {}

    output_obj: dict[str, Any] | None = None
    if row.result_json:
        try:
            parsed = json.loads(row.result_json)
            if isinstance(parsed, dict):
                output_obj = parsed
        except json.JSONDecodeError:
            output_obj = None

    overlay_obj: dict[str, Any] | None = None
    if row.overlay_json:
        try:
            parsed_o = json.loads(row.overlay_json)
            if isinstance(parsed_o, dict):
                overlay_obj = parsed_o
        except json.JSONDecodeError:
            overlay_obj = None

    reviewed_output_obj: dict[str, Any] | None = None
    if row.reviewed_output_json:
        try:
            parsed_r = json.loads(row.reviewed_output_json)
            if isinstance(parsed_r, dict):
                reviewed_output_obj = parsed_r
        except json.JSONDecodeError:
            reviewed_output_obj = None

    merged_locations, stale_overlay_entries = build_merged_locations_lane(
        output=output_obj, overlay=overlay_obj
    )
    merged_people, stale_people_overlay_entries = build_merged_people_lane(
        output=output_obj, overlay=overlay_obj
    )
    merged_organizations, stale_organizations_overlay_entries = build_merged_organizations_lane(
        output=output_obj, overlay=overlay_obj
    )

    article_ctx_dict = build_processed_item_article_context(
        session, project_id=project_id, input_obj=input_obj, result_obj=output_obj
    )
    article_ctx = ArticleContextOut.model_validate(article_ctx_dict)

    merged_locations = enrich_merged_locations_for_review(
        session,
        project_id=project_id,
        run_id=row.run_id,
        article_id=article_ctx_dict.get("article_id"),
        merged_locations=merged_locations,
    )
    merged_people = enrich_merged_people_for_review(
        session,
        project_id=project_id,
        run_id=row.run_id,
        article_id=article_ctx_dict.get("article_id"),
        merged_people=merged_people,
    )
    merged_organizations = enrich_merged_organizations_for_review(
        session,
        project_id=project_id,
        run_id=row.run_id,
        article_id=article_ctx_dict.get("article_id"),
        merged_organizations=merged_organizations,
    )

    semantic_indexing = _processed_item_semantic_indexing(
        session,
        project_id=project_id,
        item_status=row.status,
        output_obj=output_obj,
        article_id=article_ctx_dict.get("article_id"),
        item_updated_at=row.updated_at,
    )
    article_embedding = _processed_item_article_embedding(
        session,
        item_status=row.status,
        output_obj=output_obj,
        article_id=article_ctx_dict.get("article_id"),
        item_updated_at=row.updated_at,
    )
    article_meta = _processed_item_article_meta(
        session,
        article_id=article_ctx_dict.get("article_id"),
        overlay=overlay_obj,
        output_obj=output_obj,
    )
    connections = _processed_item_connections(
        item_status=row.status,
        output_obj=output_obj,
    )

    rid = row.id
    if rid is None:
        raise HTTPException(404, "Processed item not found")
    return ProcessedItemDetailOut(
        id=int(rid),
        run_id=row.run_id,
        synthetic=False,
        source_file=row.source_file,
        input_preview=processed_item_input_preview(row.input_json),
        input=input_obj,
        output=output_obj,
        node_outputs=output_obj,
        node_logs=None,
        status=row.status,
        error=row.error_message,
        created_at=row.created_at,
        updated_at=row.updated_at,
        started_at=row.started_at,
        duration_ms=processed_item_processing_duration_ms(row),
        node_timings=node_timings_for_processed_item(session, int(rid)),
        estimated_ai_cost=estimated_ai_cost,
        estimated_ai_cost_incomplete=estimated_ai_cost_incomplete,
        estimated_ai_cost_currency=estimated_ai_cost_currency,
        overlay=overlay_obj,
        overlay_version=int(row.overlay_version),
        reviewed_output=reviewed_output_obj,
        merged_locations=merged_locations,
        stale_overlay_entries=stale_overlay_entries,
        merged_people=merged_people,
        stale_people_overlay_entries=stale_people_overlay_entries,
        merged_organizations=merged_organizations,
        stale_organizations_overlay_entries=stale_organizations_overlay_entries,
        article_context=article_ctx,
        semantic_indexing=semantic_indexing,
        article_embedding=article_embedding,
        article_meta=article_meta,
        connections=connections,
    )


def reviewed_output_json_for_storage(
    result_json_text: str | None,
    overlay_payload: dict[str, Any],
) -> str | None:
    """Serialize materialized reviewed output for ``reviewed_output_json``, or ``None``."""
    if not result_json_text:
        return None
    try:
        parsed = json.loads(result_json_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    reviewed = build_reviewed_output(parsed, overlay_payload)
    if reviewed is None:
        return None
    return json.dumps(reviewed, ensure_ascii=False)


def maybe_detail_whole_graph_run(
    session: Session,
    run: AgateRun,
    item_id: int,
    *,
    null_cost: Decimal,
    null_incomplete: bool,
    currency: str,
) -> ProcessedItemDetailOut | None:
    """Item ``1`` is the whole run when there are no S3 processed-item rows.

    Matches UI ``normalizeRun``: worker stores JSON on ``agate_run.result_json`` only.
    """
    if item_id != 1:
        return None
    if any_agate_processed_items(session, run.id):
        return None

    output_obj: dict[str, Any] | None = None
    if run.result_json:
        try:
            parsed = json.loads(run.result_json)
            if isinstance(parsed, dict):
                output_obj = parsed
        except json.JSONDecodeError:
            output_obj = None

    st = run.status
    if st not in ("pending", "running", "succeeded", "failed", "skipped", "needs_attention"):
        st = "failed"

    err: str | None = run.error_message if st == "failed" else None

    merged_locations, stale_overlay_entries = build_merged_locations_lane(
        output=output_obj, overlay=None
    )
    merged_people, stale_people_overlay_entries = build_merged_people_lane(
        output=output_obj, overlay=None
    )
    merged_organizations, stale_organizations_overlay_entries = build_merged_organizations_lane(
        output=output_obj, overlay=None
    )

    project_id = graph_project_id(session, run.graph_id)
    article_ctx_dict = build_processed_item_article_context(
        session, project_id=project_id, input_obj={}, result_obj=output_obj
    )
    article_ctx = ArticleContextOut.model_validate(article_ctx_dict)

    merged_locations = enrich_merged_locations_for_review(
        session,
        project_id=project_id,
        run_id=run.id,
        article_id=article_ctx_dict.get("article_id"),
        merged_locations=merged_locations,
    )
    merged_people = enrich_merged_people_for_review(
        session,
        project_id=project_id,
        run_id=run.id,
        article_id=article_ctx_dict.get("article_id"),
        merged_people=merged_people,
    )
    merged_organizations = enrich_merged_organizations_for_review(
        session,
        project_id=project_id,
        run_id=run.id,
        article_id=article_ctx_dict.get("article_id"),
        merged_organizations=merged_organizations,
    )

    semantic_indexing = _processed_item_semantic_indexing(
        session,
        project_id=project_id,
        item_status=st,
        output_obj=output_obj,
        article_id=article_ctx_dict.get("article_id"),
        item_updated_at=run.updated_at,
    )
    article_embedding = _processed_item_article_embedding(
        session,
        item_status=st,
        output_obj=output_obj,
        article_id=article_ctx_dict.get("article_id"),
        item_updated_at=run.updated_at,
    )
    article_meta = _processed_item_article_meta(
        session,
        article_id=article_ctx_dict.get("article_id"),
        overlay=None,
        output_obj=output_obj,
    )
    connections = _processed_item_connections(
        item_status=st,
        output_obj=output_obj,
    )

    return ProcessedItemDetailOut(
        id=1,
        run_id=run.id,
        synthetic=True,
        source_file=None,
        input_preview=None,
        input={},
        output=output_obj,
        node_outputs=output_obj,
        node_logs=None,
        status=st,
        error=err,
        created_at=run.created_at,
        updated_at=run.updated_at,
        estimated_ai_cost=null_cost,
        estimated_ai_cost_incomplete=null_incomplete,
        estimated_ai_cost_currency=currency,
        overlay=None,
        overlay_version=0,
        reviewed_output=None,
        merged_locations=merged_locations,
        stale_overlay_entries=stale_overlay_entries,
        merged_people=merged_people,
        stale_people_overlay_entries=stale_people_overlay_entries,
        merged_organizations=merged_organizations,
        stale_organizations_overlay_entries=stale_organizations_overlay_entries,
        article_context=article_ctx,
        semantic_indexing=semantic_indexing,
        article_embedding=article_embedding,
        article_meta=article_meta,
        connections=connections,
    )


def parse_if_match_overlay_version(if_match: str | None) -> int:
    """Parse ``If-Match`` as the integer ``overlay_version`` the client believes it is updating."""
    if if_match is None or not str(if_match).strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="If-Match header is required for overlay updates",
        )
    raw = if_match.strip()
    if "," in raw:
        raw = raw.split(",", 1)[0].strip()
    if raw.upper().startswith("W/"):
        raw = raw[2:].lstrip()
    if len(raw) >= 2 and ((raw[0] == '"' and raw[-1] == '"') or (raw[0] == "'" and raw[-1] == "'")):
        raw = raw[1:-1].strip()
    try:
        version = int(raw, 10)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="If-Match must be the integer overlay version",
        ) from None
    if version < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="If-Match overlay version must be non-negative",
        )
    return version


def repersist_reviewed_custom_records(
    session: Session,
    item: AgateProcessedItem,
    *,
    project_id: int | None,
    overlay_payload: dict[str, Any],
    run_id: str,
) -> None:
    """Replace substrate custom-record rows with the reviewed state on overlay save.

    Skipped when the overlay carries no custom-record edits or the item has no
    substrate article (for example JSON Output flows that never persisted).
    """
    if not custom_records_overlay_has_content(overlay_payload):
        return

    output_obj: dict[str, Any] | None = None
    if item.result_json:
        try:
            parsed = json.loads(item.result_json)
            if isinstance(parsed, dict):
                output_obj = parsed
        except json.JSONDecodeError:
            output_obj = None
    if output_obj is None:
        return

    merged_block = reviewed_custom_records_block(output_obj, overlay_payload)
    if not merged_block:
        return

    input_obj: dict[str, Any] = {}
    if item.input_json:
        try:
            parsed_input = json.loads(item.input_json)
            if isinstance(parsed_input, dict):
                input_obj = parsed_input
        except json.JSONDecodeError:
            input_obj = {}

    article_ctx = build_processed_item_article_context(
        session,
        project_id=project_id,
        input_obj=input_obj,
        result_obj=output_obj,
    )
    article_id = article_ctx.get("article_id")
    if article_id is None:
        return

    persist_custom_records_after_db_output(
        session,
        article_id=int(article_id),
        consolidated={"custom_records": merged_block},
        policy="replace",
        source_run_id=run_id,
    )
