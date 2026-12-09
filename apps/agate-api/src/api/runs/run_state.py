"""Run graph snapshots, replay selection, project lookup, and cancellation helpers."""

from __future__ import annotations

import json
from datetime import datetime

from agate_runtime.run_graph_spec import (
    GRAPH_SPEC_JSON_KEY,
    parse_run_result_payload,
)
from api.runs.schemas import UseCurrentFlowBody
from backfield_db import (
    AgateGraph,
    AgateProcessedItem,
    AgateRun,
)
from fastapi import HTTPException
from sqlalchemy import case, update
from sqlmodel import Session, col, select

# Matches worker checks — parent run marked failed with this message when the user stops a run.
RUN_CANCELLED_MESSAGE = "Run cancelled by user"


def run_graph_spec_snapshot_json(run: AgateRun) -> str | None:
    snap = parse_run_result_payload(run.result_json).get(GRAPH_SPEC_JSON_KEY)
    if isinstance(snap, str) and snap.strip():
        return snap
    return None


def use_current_flow(body: UseCurrentFlowBody | None) -> bool:
    return bool(body and body.use_current_flow)


def continue_past_processing_guard(body: UseCurrentFlowBody | None) -> bool:
    return bool(body and body.continue_past_processing_guard)


def live_graph_spec_json(session: Session, graph_id: str) -> str:
    graph = session.get(AgateGraph, graph_id)
    if graph is None:
        raise HTTPException(status_code=404, detail="Graph not found")
    return graph.spec_json


def _flow_changed_since_run(session: Session, run: AgateRun) -> bool | None:
    snapshot = run_graph_spec_snapshot_json(run)
    if snapshot is None:
        return None
    graph = session.get(AgateGraph, run.graph_id)
    if graph is None:
        return None
    try:
        return json.loads(snapshot) != json.loads(graph.spec_json)
    except json.JSONDecodeError:
        return snapshot.strip() != (graph.spec_json or "").strip()


def run_configuration_fields(
    session: Session,
    run: AgateRun,
    *,
    include_flow_changed: bool,
) -> tuple[str | None, bool | None]:
    snapshot = run_graph_spec_snapshot_json(run)
    flow_changed = _flow_changed_since_run(session, run) if include_flow_changed else None
    return snapshot, flow_changed


def resolved_run_snapshot_json(session: Session, run: AgateRun) -> str:
    snapshot = run_graph_spec_snapshot_json(run)
    if snapshot is not None:
        return snapshot
    graph = session.get(AgateGraph, run.graph_id)
    if graph is None:
        raise HTTPException(status_code=404, detail="Graph not found")
    return graph.spec_json


def replayable_processed_items(session: Session, run_id: str) -> list[AgateProcessedItem]:
    rows = list(
        session.exec(
            select(AgateProcessedItem)
            .where(AgateProcessedItem.run_id == run_id)
            .order_by(AgateProcessedItem.id)
        ).all()
    )
    return [
        row for row in rows if row.input_json and (row.status or "").strip().lower() != "skipped"
    ]


def graph_project_id(session: Session, graph_id: str) -> int:
    g = session.get(AgateGraph, graph_id)
    return g.project_id if g else 0


def cancel_processed_items(session: Session, run_id: str, *, now: datetime) -> int:
    """Fail pending/running items in one bounded update without hydrating payload columns."""
    result = session.execute(
        update(AgateProcessedItem)
        .where(
            AgateProcessedItem.run_id == run_id,
            col(AgateProcessedItem.status).in_(("pending", "running")),
        )
        .values(
            status="failed",
            error_message=case(
                (
                    AgateProcessedItem.status == "running",
                    RUN_CANCELLED_MESSAGE + " (was running)",
                ),
                else_=RUN_CANCELLED_MESSAGE,
            ),
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)
