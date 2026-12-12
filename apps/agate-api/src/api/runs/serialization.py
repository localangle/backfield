"""Run list, detail, and status response serialization."""

from __future__ import annotations

import json
from decimal import Decimal

from agate_runtime.run_graph_spec import (
    parse_run_result_payload,
)
from api.runs.ai_costs import (
    rollup_ai_cost_totals_for_run_ids,
    rollup_ai_costs_for_run,
    total_ai_cost_from_rollup,
)
from api.runs.processed_items import (
    processed_item_counts_for_run_ids,
    processed_items_for_run,
    run_item_counts,
    synthetic_whole_run_counts,
)
from api.runs.run_state import graph_project_id, run_configuration_fields
from api.runs.schemas import DEFAULT_AI_COST_CURRENCY, RunOut, RunStatusOut, S3BatchSummaryOut
from backfield_db import (
    AgateRun,
)
from sqlmodel import Session


def _s3_batch_summary_from_run(run: AgateRun) -> S3BatchSummaryOut | None:
    raw = parse_run_result_payload(run.result_json).get("s3_batch")
    if not isinstance(raw, dict):
        return None

    def _int_field(key: str) -> int:
        value = raw.get(key, 0)
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    return S3BatchSummaryOut(
        total_json_objects=_int_field("total_json_objects"),
        skipped_invalid=_int_field("skipped_invalid"),
        skipped_cap=_int_field("skipped_cap"),
        skipped_unchanged=_int_field("skipped_unchanged"),
        skipped_claim_conflict=_int_field("skipped_claim_conflict"),
        valid_executed=_int_field("valid_executed"),
    )


def serialize_run(session: Session, r: AgateRun) -> RunOut:
    """Build the complete ``RunOut`` response for ``GET /runs/{id}``."""
    pid = graph_project_id(session, r.graph_id)
    result = None
    if r.result_json:
        try:
            result = json.loads(r.result_json)
        except json.JSONDecodeError:
            result = {"raw": r.result_json}
    by_item, null_b, wr_currency = rollup_ai_costs_for_run(session, r.id)
    null_cost, null_incomplete = null_b
    processed = processed_items_for_run(session, r.id, cost_by_item=by_item, currency=wr_currency)
    total_est, total_inc = total_ai_cost_from_rollup(by_item, null_b)
    (
        total_items,
        pending_items,
        running_items,
        succeeded_items,
        failed_items,
        needs_attention_items,
    ) = run_item_counts(session, r, processed)
    snapshot_json, flow_changed = run_configuration_fields(session, r, include_flow_changed=True)
    return RunOut(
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
        processed_items=processed,
        whole_run_ai_cost_estimate=null_cost,
        whole_run_ai_cost_incomplete=null_incomplete,
        whole_run_ai_cost_currency=wr_currency,
        estimated_ai_cost_total=total_est,
        estimated_ai_cost_total_incomplete=total_inc,
        graph_spec_snapshot_json=snapshot_json,
        flow_changed_since_run=flow_changed,
    )


def serialize_run_status(
    session: Session,
    r: AgateRun,
    *,
    include_graph_spec_snapshot: bool = True,
) -> RunStatusOut:
    pid = graph_project_id(session, r.graph_id)
    (
        total_items,
        pending_items,
        running_items,
        succeeded_items,
        failed_items,
        needs_attention_items,
    ) = processed_item_counts_for_run_ids(session, [r.id]).get(r.id) or synthetic_whole_run_counts(
        session, r
    )
    cost_map = rollup_ai_cost_totals_for_run_ids(session, [r.id])
    total_est, total_inc, _currency = cost_map.get(
        r.id, (Decimal("0"), False, DEFAULT_AI_COST_CURRENCY)
    )
    snapshot_json, flow_changed = run_configuration_fields(session, r, include_flow_changed=True)
    return RunStatusOut(
        id=r.id,
        graph_id=r.graph_id,
        project_id=pid,
        status=r.status,
        error_message=r.error_message,
        created_at=r.created_at,
        updated_at=r.updated_at,
        total_items=total_items,
        pending_items=pending_items,
        running_items=running_items,
        succeeded_items=succeeded_items,
        failed_items=failed_items,
        needs_attention_items=needs_attention_items,
        estimated_ai_cost_total=total_est,
        estimated_ai_cost_total_incomplete=total_inc,
        graph_spec_snapshot_json=snapshot_json if include_graph_spec_snapshot else None,
        flow_changed_since_run=flow_changed,
        s3_batch=_s3_batch_summary_from_run(r),
    )
