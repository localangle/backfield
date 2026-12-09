"""Processed item listing, paging, counts, previews, and timings for runs."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from agate_runtime.s3_batch import graph_spec_json_contains_s3_input
from api.runs.ai_costs import rollup_ai_costs_for_processed_item_ids
from api.runs.schemas import (
    DEFAULT_AI_COST_CURRENCY,
    ProcessedItemNodeTimingOut,
    ProcessedItemOut,
    ProcessedItemsPageOut,
)
from backfield_db import (
    AgateGraph,
    AgateNodeTiming,
    AgateProcessedItem,
    AgateRun,
    BackfieldAiCallRecord,
)
from sqlalchemy import desc, func
from sqlmodel import Session, asc, col, select


def any_agate_processed_items(session: Session, run_id: str) -> bool:
    return (
        session.exec(
            select(AgateProcessedItem.id).where(AgateProcessedItem.run_id == run_id).limit(1)
        ).first()
        is not None
    )


def is_synthetic_whole_graph_item_view(
    session: Session,
    run_id: str,
    item_id: int,
) -> bool:
    """``items/1`` with no batch rows — whole-graph result on ``agate_run`` only."""
    return item_id == 1 and not any_agate_processed_items(session, run_id)


def _preview_text(value: Any, *, max_words: int = 6) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = " ".join(value.split()).strip()
    if not normalized:
        return None
    words = normalized.split(" ")
    if len(words) <= max_words:
        return normalized
    return f"{' '.join(words[:max_words])}…"


def processed_item_processing_duration_ms(row: AgateProcessedItem) -> float | None:
    return _processed_item_processing_duration_ms_fields(
        status=row.status,
        started_at=row.started_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _processed_item_processing_duration_ms_fields(
    *,
    status: str,
    started_at: datetime | None,
    created_at: datetime,
    updated_at: datetime,
) -> float | None:
    if status in ("pending", "running"):
        return None
    start = started_at or created_at
    ms = (updated_at - start).total_seconds() * 1000
    return max(0.0, ms)


def node_timings_for_processed_item(
    session: Session,
    processed_item_id: int,
) -> list[ProcessedItemNodeTimingOut]:
    rows = list(
        session.exec(
            select(AgateNodeTiming)
            .where(AgateNodeTiming.processed_item_id == processed_item_id)
            .order_by(col(AgateNodeTiming.elapsed_s).desc())
        ).all()
    )
    return [
        ProcessedItemNodeTimingOut(
            node_id=str(row.node_id),
            node_type=str(row.node_type),
            elapsed_ms=round(float(row.elapsed_s) * 1000.0, 1),
        )
        for row in rows
    ]


def processed_item_input_preview(input_json: str | None) -> str | None:
    if not input_json:
        return None
    try:
        parsed = json.loads(input_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    for key in ("text", "body", "content", "article_text", "input_text", "headline", "title"):
        preview = _preview_text(parsed.get(key))
        if preview:
            return preview
    return None


def processed_items_for_run(
    session: Session,
    run_id: str,
    *,
    cost_by_item: dict[int, tuple[Decimal, bool]],
    currency: str,
) -> list[ProcessedItemOut]:
    rows = session.exec(
        select(
            AgateProcessedItem.id,
            AgateProcessedItem.run_id,
            AgateProcessedItem.source_file,
            AgateProcessedItem.input_json,
            AgateProcessedItem.status,
            AgateProcessedItem.error_message,
            AgateProcessedItem.created_at,
            AgateProcessedItem.updated_at,
            AgateProcessedItem.started_at,
        )
        .where(AgateProcessedItem.run_id == run_id)
        .order_by(asc(AgateProcessedItem.id))
    ).all()
    out: list[ProcessedItemOut] = []
    for (
        row_id,
        row_run_id,
        source_file,
        input_json,
        item_status,
        error_message,
        created_at,
        updated_at,
        started_at,
    ) in rows:
        if row_id is None:
            continue
        iid = int(row_id)
        est, inc = cost_by_item.get(iid, (Decimal("0"), False))
        out.append(
            ProcessedItemOut(
                id=iid,
                run_id=str(row_run_id),
                source_file=source_file,
                input_preview=processed_item_input_preview(input_json),
                status=item_status,
                error_message=error_message,
                created_at=created_at,
                updated_at=updated_at,
                started_at=started_at,
                duration_ms=_processed_item_processing_duration_ms_fields(
                    status=item_status,
                    started_at=started_at,
                    created_at=created_at,
                    updated_at=updated_at,
                ),
                estimated_ai_cost=est,
                estimated_ai_cost_incomplete=inc,
                estimated_ai_cost_currency=currency,
            )
        )
    return out


def _processed_item_sort_expr(sort: str, cost_expr: Any) -> Any:
    if sort == "source":
        return AgateProcessedItem.source_file
    if sort == "status":
        return AgateProcessedItem.status
    if sort == "created_at":
        return AgateProcessedItem.created_at
    if sort == "estimated_cost":
        return cost_expr
    if sort == "duration":
        # Cross-database duration arithmetic is awkward under SQLite tests and Postgres
        # runtime; updated_at keeps completed rows broadly ordered by finish time.
        return AgateProcessedItem.updated_at
    return AgateProcessedItem.id


def processed_items_page_for_run(
    session: Session,
    run_id: str,
    *,
    limit: int,
    offset: int,
    sort: str,
    direction: Literal["asc", "desc"],
    status: str | None = None,
) -> ProcessedItemsPageOut:
    filters = [AgateProcessedItem.run_id == run_id]
    if status:
        filters.append(AgateProcessedItem.status == status)
    total = int(
        session.exec(select(func.count()).select_from(AgateProcessedItem).where(*filters)).one()
        or 0
    )
    cost_rows = None
    cost_expr: Any = 0
    if sort == "estimated_cost":
        cost_rows = (
            select(
                BackfieldAiCallRecord.processed_item_id.label("processed_item_id"),
                func.sum(func.coalesce(BackfieldAiCallRecord.estimated_cost, 0)).label(
                    "estimated_cost"
                ),
            )
            .where(
                BackfieldAiCallRecord.run_id == run_id,
                BackfieldAiCallRecord.processed_item_id.is_not(None),
            )
            .group_by(BackfieldAiCallRecord.processed_item_id)
            .subquery()
        )
        cost_expr = func.coalesce(cost_rows.c.estimated_cost, 0)
    sort_expr = _processed_item_sort_expr(sort, cost_expr)
    primary_order = desc(sort_expr) if direction == "desc" else asc(sort_expr)

    stmt = select(
        AgateProcessedItem.id,
        AgateProcessedItem.run_id,
        AgateProcessedItem.source_file,
        AgateProcessedItem.input_json,
        AgateProcessedItem.status,
        AgateProcessedItem.error_message,
        AgateProcessedItem.created_at,
        AgateProcessedItem.updated_at,
        AgateProcessedItem.started_at,
    ).where(*filters)
    if cost_rows is not None:
        stmt = stmt.outerjoin(cost_rows, cost_rows.c.processed_item_id == AgateProcessedItem.id)
    rows = session.exec(
        stmt.order_by(primary_order, asc(AgateProcessedItem.id)).offset(offset).limit(limit)
    ).all()
    cost_by_item = rollup_ai_costs_for_processed_item_ids(
        session,
        run_id=run_id,
        item_ids=[int(row[0]) for row in rows if row[0] is not None],
    )

    items: list[ProcessedItemOut] = []
    for (
        row_id,
        row_run_id,
        source_file,
        input_json,
        item_status,
        error_message,
        created_at,
        updated_at,
        started_at,
    ) in rows:
        if row_id is None:
            continue
        estimated_cost, cost_incomplete, row_currency = cost_by_item.get(
            int(row_id),
            (Decimal("0"), False, DEFAULT_AI_COST_CURRENCY),
        )
        items.append(
            ProcessedItemOut(
                id=int(row_id),
                run_id=str(row_run_id),
                source_file=source_file,
                input_preview=processed_item_input_preview(input_json),
                status=item_status,
                error_message=error_message,
                created_at=created_at,
                updated_at=updated_at,
                started_at=started_at,
                duration_ms=_processed_item_processing_duration_ms_fields(
                    status=item_status,
                    started_at=started_at,
                    created_at=created_at,
                    updated_at=updated_at,
                ),
                estimated_ai_cost=Decimal(str(estimated_cost or 0)),
                estimated_ai_cost_incomplete=bool(cost_incomplete),
                estimated_ai_cost_currency=str(row_currency or DEFAULT_AI_COST_CURRENCY),
            )
        )

    return ProcessedItemsPageOut(
        run_id=run_id,
        total=total,
        limit=limit,
        offset=offset,
        sort=sort,
        direction=direction,
        items=items,
    )


def _count_processed_items(
    processed_items: list[ProcessedItemOut],
) -> tuple[int, int, int, int, int, int]:
    total = len(processed_items)
    pending = 0
    running = 0
    succeeded = 0
    failed = 0
    needs_attention = 0
    for item in processed_items:
        if item.status == "pending":
            pending += 1
        elif item.status == "running":
            running += 1
        elif item.status == "succeeded":
            succeeded += 1
        elif item.status == "needs_attention":
            needs_attention += 1
        elif item.status in ("failed", "timed_out"):
            failed += 1
    return total, pending, running, succeeded, failed, needs_attention


def synthetic_whole_run_counts(
    session: Session, run: AgateRun
) -> tuple[int, int, int, int, int, int]:
    graph = session.get(AgateGraph, run.graph_id)
    if graph is None or graph_spec_json_contains_s3_input(graph.spec_json):
        return 0, 0, 0, 0, 0, 0
    if run.status == "pending":
        return 1, 1, 0, 0, 0, 0
    if run.status == "running":
        return 1, 0, 1, 0, 0, 0
    if run.status == "succeeded":
        return 1, 0, 0, 1, 0, 0
    if run.status == "failed":
        return 1, 0, 0, 0, 1, 0
    if run.status == "needs_attention":
        return 1, 0, 0, 0, 0, 1
    return 0, 0, 0, 0, 0, 0


def run_item_counts(
    session: Session,
    run: AgateRun,
    processed_items: list[ProcessedItemOut],
) -> tuple[int, int, int, int, int, int]:
    if processed_items:
        return _count_processed_items(processed_items)
    return synthetic_whole_run_counts(session, run)


def processed_item_counts_for_run_ids(
    session: Session,
    run_ids: list[str],
) -> dict[str, tuple[int, int, int, int, int, int]]:
    if not run_ids:
        return {}
    rows = session.exec(
        select(
            AgateProcessedItem.run_id,
            AgateProcessedItem.status,
            func.count(),
        )
        .where(AgateProcessedItem.run_id.in_(run_ids))
        .group_by(AgateProcessedItem.run_id, AgateProcessedItem.status)
    ).all()
    counts: dict[str, list[int]] = {}
    for run_id, item_status, n in rows:
        bucket = counts.setdefault(run_id, [0, 0, 0, 0, 0, 0])
        count = int(n)
        bucket[0] += count
        if item_status == "pending":
            bucket[1] += count
        elif item_status == "running":
            bucket[2] += count
        elif item_status == "succeeded":
            bucket[3] += count
        elif item_status in ("failed", "timed_out"):
            bucket[4] += count
        elif item_status == "needs_attention":
            bucket[5] += count
    return {
        run_id: (bucket[0], bucket[1], bucket[2], bucket[3], bucket[4], bucket[5])
        for run_id, bucket in counts.items()
    }
