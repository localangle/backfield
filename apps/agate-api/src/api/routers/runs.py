"""Run creation and status."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from agate_nodes.s3_output.node import s3_output_payloads_in_run_output
from agate_runtime.run_graph_spec import (
    merge_run_result_payload,
)
from agate_runtime.run_trigger import trigger_agate_run
from api.deps import get_auth, get_session
from api.processed_item import (
    OverlayGeometryValidationError,
    validate_processed_item_overlay_geometry,
)
from api.runs.ai_costs import (
    ai_cost_incomplete_aggregate,
    geocoder_provider_health_for_run,
    rollup_ai_cost_totals_for_run_ids,
    rollup_ai_costs_for_run,
)
from api.runs.article_meta import (
    create_processed_item_article_meta,
    delete_processed_item_article_meta,
    patch_processed_item_article_meta,
)
from api.runs.dispatch import (
    celery_app,
    celery_queue,
    kick_webhook_dispatch,
    send_execute_agate_run,
    send_execute_processed_item,
)
from api.runs.item_detail import (
    detail_from_agate_processed_row,
    maybe_detail_whole_graph_run,
    parse_if_match_overlay_version,
    repersist_reviewed_custom_records,
    reviewed_output_json_for_storage,
)
from api.runs.processed_items import (
    is_synthetic_whole_graph_item_view,
    processed_item_counts_for_run_ids,
    processed_item_input_preview,
    processed_item_processing_duration_ms,
    processed_items_page_for_run,
    synthetic_whole_run_counts,
)
from api.runs.run_state import (
    RUN_CANCELLED_MESSAGE,
    cancel_processed_items,
    continue_past_processing_guard,
    graph_project_id,
    live_graph_spec_json,
    replayable_processed_items,
    resolved_run_snapshot_json,
    run_configuration_fields,
    run_graph_spec_snapshot_json,
    use_current_flow,
)
from api.runs.schemas import (
    DEFAULT_AI_COST_CURRENCY,
    AiCostNodeBreakdown,
    ProcessedItemArticleMetaCreateIn,
    ProcessedItemArticleMetaPatchIn,
    ProcessedItemDetailOut,
    ProcessedItemOut,
    ProcessedItemOverlayPatchIn,
    ProcessedItemsPageOut,
    RerunItemResponse,
    RunCreate,
    RunEstimatedAiCostOut,
    RunOut,
    RunStatusOut,
    S3SyncItemResponse,
    UseCurrentFlowBody,
)
from api.runs.serialization import serialize_run, serialize_run_status
from backfield_auth.gate import require_project_access, visible_project_ids
from backfield_db import (
    AgateGraph,
    AgateNodeTiming,
    AgateProcessedItem,
    AgateRun,
    BackfieldAiCallRecord,
)
from backfield_events import (
    record_run_terminal_event,
)
from backfield_observability.lifecycle import api_identity, emit_item_terminal, emit_run_terminal
from fastapi import APIRouter, Body, Depends, Header, HTTPException, status
from sqlalchemy import delete, desc, func, update
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/runs", tags=["runs"])

@router.post("", response_model=RunOut)
def create_run(
    body: RunCreate,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
):
    g = session.get(AgateGraph, body.graph_id)
    if not g:
        raise HTTPException(404, "Graph not found")
    require_project_access(session, auth, int(g.project_id))

    def _enqueue(task_name: str, args: list[Any]) -> None:
        celery_app.send_task(task_name, args=args, queue=celery_queue())

    try:
        triggered = trigger_agate_run(
            session,
            graph=g,
            inputs=None,
            replace_article_geography_on_persist=body.replace_article_geography_on_persist,
            enqueue=_enqueue,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    run = triggered.run
    processed_items_out: list[ProcessedItemOut] = []
    if triggered.processed_item is not None:
        item = triggered.processed_item
        iid = int(item.id)  # type: ignore[arg-type]
        processed_items_out = [
            ProcessedItemOut(
                id=iid,
                run_id=run.id,
                source_file=item.source_file,
                input_preview=processed_item_input_preview(item.input_json),
                status=item.status,
                error_message=item.error_message,
                created_at=item.created_at,
                updated_at=item.updated_at,
                started_at=item.started_at,
                duration_ms=processed_item_processing_duration_ms(item),
            )
        ]
        (
            total_items,
            pending_items,
            running_items,
            succeeded_items,
            failed_items,
            needs_attention_items,
        ) = (
            1,
            1,
            0,
            0,
            0,
            0,
        )
    else:
        (
            total_items,
            pending_items,
            running_items,
            succeeded_items,
            failed_items,
            needs_attention_items,
        ) = (
            0,
            0,
            0,
            0,
            0,
            0,
        )

    snapshot_json, flow_changed = run_configuration_fields(
        session, run, include_flow_changed=True
    )
    return RunOut(
        id=run.id,
        graph_id=run.graph_id,
        project_id=g.project_id,
        status=run.status,
        created_at=run.created_at,
        updated_at=run.updated_at,
        total_items=total_items,
        pending_items=pending_items,
        running_items=running_items,
        succeeded_items=succeeded_items,
        failed_items=failed_items,
        needs_attention_items=needs_attention_items,
        processed_items=processed_items_out,
        graph_spec_snapshot_json=snapshot_json,
        flow_changed_since_run=flow_changed,
    )


@router.post("/{run_id}/replay", response_model=RunOut)
def replay_run(
    run_id: str,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
    body: UseCurrentFlowBody | None = Body(default=None),
):
    """Create a new run that replays the source run's pinned flow settings and item inputs."""
    source = session.get(AgateRun, run_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Run not found")
    pid = graph_project_id(session, source.graph_id)
    if pid:
        require_project_access(session, auth, pid)
    graph = session.get(AgateGraph, source.graph_id)
    if graph is None:
        raise HTTPException(status_code=404, detail="Graph not found")

    snapshot_json = (
        graph.spec_json
        if use_current_flow(body)
        else resolved_run_snapshot_json(session, source)
    )
    replayable = replayable_processed_items(session, source.id)

    new_run = AgateRun(
        graph_id=source.graph_id,
        status="pending",
        replace_article_geography_on_persist=source.replace_article_geography_on_persist,
    )
    session.add(new_run)
    session.commit()
    session.refresh(new_run)

    new_run.result_json = merge_run_result_payload(None, graph_spec_json=snapshot_json)
    new_run.updated_at = datetime.now(UTC)
    session.add(new_run)
    session.commit()
    session.refresh(new_run)

    if not replayable and is_synthetic_whole_graph_item_view(session, source.id, 1):
        new_run.status = "running"
        new_run.updated_at = datetime.now(UTC)
        session.add(new_run)
        session.commit()
        session.refresh(new_run)
        celery_app.send_task(
            "worker.tasks.execute_agate_run",
            args=[new_run.id],
            queue=celery_queue(),
        )
        return serialize_run(session, new_run)

    if not replayable:
        session.delete(new_run)
        session.commit()
        raise HTTPException(
            status_code=409,
            detail="This run is still preparing or has no replayable items yet.",
        )

    celery_app.send_task(
        "worker.tasks.execute_run_replay_setup",
        args=[source.id, new_run.id],
        queue=celery_queue(),
    )
    return serialize_run(session, new_run)


@router.get("", response_model=list[RunOut])
def list_runs(
    graph_id: str | None = None,
    project_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
    include_result: bool = True,
    include_graph_spec_snapshot: bool = True,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
):
    if graph_id:
        g = session.get(AgateGraph, graph_id)
        if not g:
            raise HTTPException(404, "Graph not found")
        require_project_access(session, auth, int(g.project_id))
    if project_id is not None:
        require_project_access(session, auth, project_id)
    if limit is not None and limit < 1:
        raise HTTPException(400, "limit must be at least 1")
    if offset < 0:
        raise HTTPException(400, "offset must be non-negative")
    q = select(AgateRun).order_by(desc(AgateRun.created_at))
    if graph_id:
        q = q.where(AgateRun.graph_id == graph_id)
    if project_id is not None:
        q = q.join(AgateGraph, AgateRun.graph_id == AgateGraph.id).where(
            AgateGraph.project_id == project_id
        )
    if offset:
        q = q.offset(offset)
    if limit is not None:
        q = q.limit(limit)
    rows = session.exec(q).all()
    visible = visible_project_ids(session, auth)
    graph_project_map: dict[str, int] = {}
    if rows:
        graph_rows = session.exec(
            select(AgateGraph).where(
                AgateGraph.id.in_({r.graph_id for r in rows})
            )
        ).all()
        graph_project_map = {g.id: int(g.project_id) for g in graph_rows}
    if visible is not None:
        allowed = set(visible)
        rows = [
            r
            for r in rows
            if graph_project_map.get(r.graph_id) in allowed
        ]
    cost_map = rollup_ai_cost_totals_for_run_ids(session, [r.id for r in rows])
    item_count_map = processed_item_counts_for_run_ids(session, [r.id for r in rows])
    out: list[RunOut] = []
    for r in rows:
        result = None
        if include_result and r.result_json:
            try:
                result = json.loads(r.result_json)
            except json.JSONDecodeError:
                result = {"raw": r.result_json}
        pid = graph_project_map.get(r.graph_id, 0)
        total_est, total_inc, cur = cost_map.get(
            r.id, (Decimal("0"), False, DEFAULT_AI_COST_CURRENCY)
        )
        (
            total_items,
            pending_items,
            running_items,
            succeeded_items,
            failed_items,
            needs_attention_items,
        ) = (
            item_count_map.get(r.id) or synthetic_whole_run_counts(session, r)
        )
        snapshot_json = (
            run_graph_spec_snapshot_json(r) if include_graph_spec_snapshot else None
        )
        out.append(
            RunOut(
                id=r.id,
                graph_id=r.graph_id,
                project_id=pid,
                status=r.status,
                result=result,
                error_message=r.error_message,
                created_at=r.created_at,
                updated_at=r.updated_at,
                total_items=total_items,
                pending_items=pending_items,
                running_items=running_items,
                succeeded_items=succeeded_items,
                failed_items=failed_items,
        needs_attention_items=needs_attention_items,
                whole_run_ai_cost_currency=cur,
                estimated_ai_cost_total=total_est,
                estimated_ai_cost_total_incomplete=total_inc,
                graph_spec_snapshot_json=snapshot_json,
            )
        )
    return out


@router.get("/{run_id}/items/{item_id}", response_model=ProcessedItemDetailOut)
def get_run_processed_item(
    run_id: str,
    item_id: int,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
):
    r = session.get(AgateRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    pid = graph_project_id(session, r.graph_id)
    if pid:
        require_project_access(session, auth, pid)
    by_item, null_b, currency = rollup_ai_costs_for_run(session, run_id)
    null_cost, null_incomplete = null_b

    row = session.get(AgateProcessedItem, item_id)
    if row is not None and row.run_id == run_id:
        rid = row.id
        iid = int(rid) if rid is not None else 0
        est, inc = by_item.get(iid, (Decimal("0"), False))
        return detail_from_agate_processed_row(
            row,
            session=session,
            project_id=pid,
            estimated_ai_cost=est,
            estimated_ai_cost_incomplete=inc,
            estimated_ai_cost_currency=currency,
        )

    synthetic = maybe_detail_whole_graph_run(
        session, r, item_id, null_cost=null_cost, null_incomplete=null_incomplete, currency=currency
    )
    if synthetic is not None:
        return synthetic

    raise HTTPException(404, "Processed item not found")


@router.patch("/{run_id}/items/{item_id}", response_model=ProcessedItemDetailOut)
def patch_run_processed_item_overlay(
    run_id: str,
    item_id: int,
    body: ProcessedItemOverlayPatchIn,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
    if_match: str | None = Header(default=None, alias="If-Match"),
):
    """Replace review overlay JSON with optimistic concurrency (``If-Match`` = ``overlay_version``).

    Returns **409** when ``If-Match`` does not match the stored version. Synthetic ``items/1``
    whole-graph rows are not backed by ``agate_processed_item`` and return **404**.
    """
    r = session.get(AgateRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    pid = graph_project_id(session, r.graph_id)
    if pid:
        require_project_access(session, auth, pid)

    item = session.get(AgateProcessedItem, item_id)
    if item is None or item.run_id != run_id:
        raise HTTPException(404, "Processed item not found")

    expected_version = parse_if_match_overlay_version(if_match)
    overlay_payload = body.overlay

    try:
        validate_processed_item_overlay_geometry(overlay_payload)
    except OverlayGeometryValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "overlay_geometry_invalid",
                "message": str(exc),
            },
        ) from exc

    reviewed_json = reviewed_output_json_for_storage(item.result_json, overlay_payload)

    repersist_reviewed_custom_records(
        session,
        item,
        project_id=pid,
        overlay_payload=overlay_payload,
        run_id=run_id,
    )

    stmt = (
        update(AgateProcessedItem)
        .where(
            AgateProcessedItem.id == item_id,
            AgateProcessedItem.run_id == run_id,
            AgateProcessedItem.overlay_version == expected_version,
        )
        .values(
            overlay_json=json.dumps(overlay_payload, ensure_ascii=False),
            reviewed_output_json=reviewed_json,
            overlay_version=AgateProcessedItem.overlay_version + 1,
            updated_at=datetime.now(UTC),
        )
    )
    result = session.execute(stmt)
    if result.rowcount != 1:
        session.rollback()
        session.refresh(item)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": "overlay_version_conflict",
                "current_version": int(item.overlay_version),
            },
        )
    session.commit()
    session.refresh(item)

    by_item, null_b, currency = rollup_ai_costs_for_run(session, run_id)
    rid = item.id
    iid = int(rid) if rid is not None else 0
    est, inc = by_item.get(iid, (Decimal("0"), False))
    return detail_from_agate_processed_row(
        item,
        session=session,
        project_id=pid,
        estimated_ai_cost=est,
        estimated_ai_cost_incomplete=inc,
        estimated_ai_cost_currency=currency,
    )


@router.post(
    "/{run_id}/items/{item_id}/article-meta",
    response_model=ProcessedItemDetailOut,
)
def create_run_processed_item_article_meta(
    run_id: str,
    item_id: int,
    body: ProcessedItemArticleMetaCreateIn,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
    if_match: str | None = Header(default=None, alias="If-Match"),
):
    """Add one article metadata tag during review and merge into overlay."""
    return create_processed_item_article_meta(
        run_id=run_id,
        item_id=item_id,
        body=body,
        session=session,
        auth=auth,
        if_match=if_match,
    )


@router.patch(
    "/{run_id}/items/{item_id}/article-meta/{meta_row_id}",
    response_model=ProcessedItemDetailOut,
)
def patch_run_processed_item_article_meta(
    run_id: str,
    item_id: int,
    meta_row_id: int,
    body: ProcessedItemArticleMetaPatchIn,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
    if_match: str | None = Header(default=None, alias="If-Match"),
):
    """Update one article metadata row category and merge into review overlay."""
    return patch_processed_item_article_meta(
        run_id=run_id,
        item_id=item_id,
        meta_row_id=meta_row_id,
        body=body,
        session=session,
        auth=auth,
        if_match=if_match,
    )


@router.delete(
    "/{run_id}/items/{item_id}/article-meta/{meta_row_id}",
    response_model=ProcessedItemDetailOut,
)
def delete_run_processed_item_article_meta(
    run_id: str,
    item_id: int,
    meta_row_id: int,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
    if_match: str | None = Header(default=None, alias="If-Match"),
):
    """Remove one article metadata row from review and merge into overlay."""
    return delete_processed_item_article_meta(
        run_id=run_id,
        item_id=item_id,
        meta_row_id=meta_row_id,
        session=session,
        auth=auth,
        if_match=if_match,
    )


@router.post("/{run_id}/items/{item_id}/rerun", response_model=RerunItemResponse)
def rerun_run_processed_item(
    run_id: str,
    item_id: int,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
    body: UseCurrentFlowBody | None = Body(default=None),
) -> RerunItemResponse:
    """Re-queue processing for one item or a whole-graph run.

    Batch rows reset ``agate_processed_item`` and enqueue ``execute_processed_item``.
    Synthetic ``items/1`` (no batch rows) resets ``agate_run`` and enqueues
    ``execute_agate_run``.
    """
    r = session.get(AgateRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    pid = graph_project_id(session, r.graph_id)
    if pid:
        require_project_access(session, auth, pid)

    spec_override: str | None = None
    if use_current_flow(body):
        spec_override = live_graph_spec_json(session, r.graph_id)

    if is_synthetic_whole_graph_item_view(session, run_id, item_id):
        snapshot = run_graph_spec_snapshot_json(r)
        if r.status in ("succeeded", "failed", "timed_out", "needs_attention"):
            # Explicit rerun of a terminal run starts a new execution attempt.
            r.execution_attempt = int(r.execution_attempt or 1) + 1
        r.status = "pending"
        r.error_message = None
        if spec_override is None:
            r.result_json = (
                merge_run_result_payload(None, graph_spec_json=snapshot) if snapshot else None
            )
        r.updated_at = datetime.now(UTC)
        session.add(r)
        session.commit()
        session.refresh(r)
        send_execute_agate_run(
            r.id,
            spec_json=spec_override,
            continue_past_processing_guard=continue_past_processing_guard(body),
        )
        return RerunItemResponse(
            item_id=1,
            run_id=r.id,
            status=r.status,
            message="Run reset to pending and re-queued for processing",
        )

    item = session.get(AgateProcessedItem, item_id)
    if item is None or item.run_id != run_id:
        raise HTTPException(404, "Processed item not found")

    if r.status != "running":
        if r.status in ("succeeded", "failed", "timed_out", "needs_attention"):
            # Explicit rerun of a terminal run starts a new execution attempt.
            r.execution_attempt = int(r.execution_attempt or 1) + 1
        r.status = "running"
        r.updated_at = datetime.now(UTC)
        session.add(r)

    item.status = "pending"
    item.started_at = None
    item.result_json = None
    item.substrate_article_id = None
    item.error_message = None
    item.overlay_json = None
    item.reviewed_output_json = None
    item.overlay_version = 0
    item.updated_at = datetime.now(UTC)
    session.exec(
        delete(AgateNodeTiming).where(AgateNodeTiming.processed_item_id == int(item_id))
    )
    session.add(item)
    session.commit()
    session.refresh(item)

    send_execute_processed_item(
        int(item.id),
        spec_json=spec_override,
        continue_past_processing_guard=continue_past_processing_guard(body),
    )

    iid = item.id
    if iid is None:
        raise HTTPException(500, "Processed item id missing after save")

    return RerunItemResponse(
        item_id=int(iid),
        run_id=r.id,
        status=item.status,
        message=f"Item {iid} reset to pending and re-queued for processing",
    )


@router.post("/{run_id}/items/{item_id}/s3-sync", response_model=S3SyncItemResponse)
def sync_run_processed_item_s3_output(
    run_id: str,
    item_id: int,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> S3SyncItemResponse:
    """Queue a worker task that overwrites the item's S3 Output file with current JSON.

    Requires a succeeded batch item whose run output recorded an S3 Output upload
    (``s3_bucket`` + ``s3_key``). When review edits exist, the worker uploads the
    reviewed output; otherwise it re-uploads the original output.
    """
    r = session.get(AgateRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    pid = graph_project_id(session, r.graph_id)
    if pid:
        require_project_access(session, auth, pid)

    if is_synthetic_whole_graph_item_view(session, run_id, item_id):
        raise HTTPException(400, "S3 sync is available for batch stories only")

    item = session.get(AgateProcessedItem, item_id)
    if item is None or item.run_id != run_id:
        raise HTTPException(404, "Processed item not found")
    if item.status != "succeeded" or not item.result_json:
        raise HTTPException(400, "S3 sync requires a completed story with output")

    try:
        output = json.loads(item.result_json)
    except json.JSONDecodeError:
        output = None
    if not isinstance(output, dict) or not s3_output_payloads_in_run_output(output):
        raise HTTPException(400, "This story has no S3 Output file to sync")

    celery_app.send_task(
        "worker.tasks.sync_processed_item_s3_output",
        args=[item.id],
        queue=celery_queue(),
    )

    return S3SyncItemResponse(
        item_id=int(item_id),
        run_id=r.id,
        message="S3 sync queued; the file in S3 will be overwritten shortly",
    )


@router.post("/{run_id}/cancel", response_model=RunStatusOut)
def cancel_run(
    run_id: str,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> RunStatusOut:
    """Mark a pending or running run as stopped and fail in-flight batch items.

    Repeated cancellation returns the same compact terminal status.
    """
    r = session.get(AgateRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    pid = graph_project_id(session, r.graph_id)
    if pid:
        require_project_access(session, auth, pid)

    r = session.exec(
        select(AgateRun)
        .where(AgateRun.id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    if r.status == "failed" and r.error_message == RUN_CANCELLED_MESSAGE:
        return serialize_run_status(session, r)
    if r.status not in ("pending", "running"):
        raise HTTPException(
            400,
            detail=(
                f"Cannot cancel run with status '{r.status}'. "
                "Only pending or running runs can be stopped."
            ),
        )

    now = datetime.now(UTC)
    previous_status = r.status
    cancelled_items = cancel_processed_items(session, run_id, now=now)
    r.status = "failed"
    r.error_message = RUN_CANCELLED_MESSAGE
    r.updated_at = now
    session.add(r)
    record_run_terminal_event(session, r)
    session.commit()
    kick_webhook_dispatch(session)
    identity = api_identity("agate-api")
    for _ in range(cancelled_items):
        emit_item_terminal(
            previous_status="running",
            new_status="failed",
            identity=identity,
            started_at=None,
            finished_at=now,
            correlation={"run_id": run_id},
        )
    emit_run_terminal(
        previous_status=previous_status,
        new_status="failed",
        identity=identity,
        correlation={"run_id": run_id},
    )
    session.refresh(r)
    return serialize_run_status(session, r)


@router.get("/{run_id}/status", response_model=RunStatusOut)
def get_run_status(
    run_id: str,
    include_graph_spec_snapshot: bool = True,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
):
    r = session.get(AgateRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    pid = graph_project_id(session, r.graph_id)
    if pid:
        require_project_access(session, auth, pid)
    return serialize_run_status(
        session,
        r,
        include_graph_spec_snapshot=include_graph_spec_snapshot,
    )


@router.get("/{run_id}/items", response_model=ProcessedItemsPageOut)
def list_run_processed_items(
    run_id: str,
    limit: int = 100,
    offset: int = 0,
    sort: str = "id",
    direction: Literal["asc", "desc"] = "asc",
    status: str | None = None,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
):
    r = session.get(AgateRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    pid = graph_project_id(session, r.graph_id)
    if pid:
        require_project_access(session, auth, pid)
    if limit < 1 or limit > 500:
        raise HTTPException(400, "limit must be between 1 and 500")
    if offset < 0:
        raise HTTPException(400, "offset must be non-negative")
    allowed_sorts = {"id", "source", "status", "duration", "estimated_cost", "created_at"}
    sort_key = sort if sort in allowed_sorts else "id"
    allowed_statuses = {
        "pending",
        "running",
        "succeeded",
        "failed",
        "timed_out",
        "skipped",
        "needs_attention",
    }
    if status is not None and status not in allowed_statuses:
        raise HTTPException(400, "status is not a recognized item status")
    return processed_items_page_for_run(
        session,
        run_id,
        limit=limit,
        offset=offset,
        sort=sort_key,
        direction=direction,
        status=status,
    )


@router.get("/{run_id}", response_model=RunOut)
def get_run(
    run_id: str,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
):
    r = session.get(AgateRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    pid = graph_project_id(session, r.graph_id)
    if pid:
        require_project_access(session, auth, pid)
    return serialize_run(session, r)


@router.get("/{run_id}/estimated-ai-cost", response_model=RunEstimatedAiCostOut)
def get_run_estimated_ai_cost(
    run_id: str,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
):
    r = session.get(AgateRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    pid = graph_project_id(session, r.graph_id)
    if pid:
        require_project_access(session, auth, pid)

    grouped = session.exec(
        select(
            BackfieldAiCallRecord.node_id,
            func.max(BackfieldAiCallRecord.node_type),
            func.sum(func.coalesce(BackfieldAiCallRecord.estimated_cost, 0)),
            ai_cost_incomplete_aggregate(),
            func.max(BackfieldAiCallRecord.currency),
            func.count(),
        )
        .where(BackfieldAiCallRecord.run_id == run_id)
        .group_by(BackfieldAiCallRecord.node_id)
    ).all()
    total = Decimal("0")
    incomplete = False
    attempt_count = 0
    currency = "USD"
    breakdown_rows: list[tuple[str | None, str | None, Decimal]] = []
    for node_id, node_type, node_total, incomplete_flag, row_currency, call_count in grouped:
        if row_currency:
            currency = str(row_currency)
        node_cost = Decimal(str(node_total)) if node_total is not None else Decimal("0")
        total += node_cost
        attempt_count += int(call_count or 0)
        if incomplete_flag:
            incomplete = True
        breakdown_rows.append((node_id, str(node_type) if node_type else None, node_cost))

    breakdown = [
        AiCostNodeBreakdown(node_id=node_id, node_type=node_type, estimated_total=cost)
        for node_id, node_type, cost in sorted(
            breakdown_rows, key=lambda row: (row[0] is None, str(row[0]))
        )
    ]

    health_rows, geocoder_degraded = geocoder_provider_health_for_run(r.result_json)

    return RunEstimatedAiCostOut(
        run_id=run_id,
        currency=currency,
        estimated_total=total,
        incomplete_estimate=incomplete,
        attempt_count=attempt_count,
        node_breakdown=breakdown,
        geocoder_provider_health=health_rows,
        geocoder_degraded=geocoder_degraded,
    )
