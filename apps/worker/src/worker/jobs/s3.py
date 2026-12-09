"""S3 batch setup, parent run finalization, and processed item output sync tasks."""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from agate_nodes.s3_output.node import (
    normalize_s3_output_bucket,
    s3_output_payloads_in_run_output,
    upload_s3_output_body,
)
from agate_runtime import GraphSpec
from agate_runtime.run_graph_spec import (
    merge_run_result_payload,
    resolve_run_graph_spec_json,
)
from agate_runtime.s3_batch import (
    empty_s3_prefix_message,
    first_s3_input_params,
    list_json_objects_under_prefix,
    s3_input_bucket_and_prefix,
    s3_max_files_from_params,
)
from agate_runtime.s3_credentials import env_overlay, s3_client_from_env
from backfield_ai.credentials import merge_project_and_org_llm_api_keys
from backfield_db import (
    AgateGraph,
    AgateProcessedItem,
    AgateRun,
)
from backfield_db.session import get_engine, null_pool_session
from backfield_entities.processed_item_article_link import (
    resolve_substrate_article_id_for_processed_item,
)
from backfield_events import record_run_terminal_event
from backfield_observability.lifecycle import (
    emit_run_terminal,
    worker_identity,
)
from sqlalchemy import update
from sqlmodel import Session, select

from worker.celery_app import celery_app
from worker.jobs.runs import (
    STALE_RUNNING_AFTER_S,
    finalize_s3_parent_run_in_session,
    run_has_unfinished_items,
)
from worker.jobs.webhooks import kick_webhook_dispatch
from worker.s3_batch_dispatch import (
    batch_max_inflight,
    clear_batch_pending_ids,
    dispatch_intake_chunk,
    order_batch_item_ids_by_text_length,
    queue_execute_processed_item_chord,
    store_batch_pending_ids,
)
from worker.s3_batch_intake import (
    IntakeRamp,
    IntakeTiming,
    chunked,
    intake_chunk_size,
    ramp_seconds,
)
from worker.s3_batch_setup_intake import (
    S3IntakeCounters,
    commit_s3_intake_progress,
    ingest_s3_chunk,
)
from worker.s3_ingestion_ledger import (
    ensure_s3_input_source_id,
)

logger = logging.getLogger(__name__)


def _s3_client_from_env() -> Any:
    return s3_client_from_env(
        missing_credentials_message=(
            "AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY must be set for S3Input batch listing."
        )
    )


@celery_app.task(name="worker.tasks.execute_s3_batch_setup")
def execute_s3_batch_setup(run_id: str) -> None:
    engine = get_engine()
    with Session(engine) as session:
        run = session.get(AgateRun, run_id)
        if not run:
            return
        graph = session.get(AgateGraph, run.graph_id)
        if not graph:
            previous_status = run.status
            run.status = "failed"
            run.error_message = "Graph not found"
            run.updated_at = datetime.now(UTC)
            session.add(run)
            record_run_terminal_event(session, run)
            session.commit()
            emit_run_terminal(
                previous_status=previous_status,
                new_status="failed",
                identity=worker_identity(),
                correlation={"run_id": run_id},
            )
            kick_webhook_dispatch(session)
            return

        claimed_at = datetime.now(UTC)
        claim_result = session.execute(
            update(AgateRun)
            .where(
                AgateRun.id == run_id,
                AgateRun.status == "pending",
            )
            .values(status="running", updated_at=claimed_at)
        )
        session.commit()
        if int(claim_result.rowcount or 0) != 1:
            return

        run = session.get(AgateRun, run_id)
        if not run or run.status != "running":
            return

        try:
            spec_json = resolve_run_graph_spec_json(
                run_result_json=run.result_json,
                graph_spec_json=graph.spec_json,
            )
            spec = GraphSpec.model_validate_json(spec_json)
            params = first_s3_input_params(spec)
            source_id, spec_json, params = ensure_s3_input_source_id(
                params=params,
                graph_spec_json=spec_json,
            )
            if str(graph.spec_json or "") != spec_json:
                graph.spec_json = spec_json
                session.add(graph)
                session.commit()
            bucket, prefix = s3_input_bucket_and_prefix(params)
            max_files = s3_max_files_from_params(params)
            reprocess_unchanged = bool(params.get("reprocess_unchanged"))
            lease_duration = timedelta(seconds=STALE_RUNNING_AFTER_S)
            project_id = int(graph.project_id)

            overlay = merge_project_and_org_llm_api_keys(session, graph.project_id)
            listing_started = time.perf_counter()
            with env_overlay(overlay):
                s3_client = _s3_client_from_env()
                listings = list_json_objects_under_prefix(s3_client, bucket=bucket, prefix=prefix)
            listing_s = time.perf_counter() - listing_started

            counters = S3IntakeCounters()
            timing = IntakeTiming(listing_s=listing_s)

            if not listings:
                run = session.exec(
                    select(AgateRun)
                    .where(AgateRun.id == run_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).first()
                if run is None or run.status != "running":
                    session.rollback()
                    return
                previous_status = run.status
                run.status = "failed"
                run.error_message = empty_s3_prefix_message(bucket=bucket, prefix=prefix)
                run.result_json = merge_run_result_payload(
                    run.result_json,
                    s3_batch={
                        "total_json_objects": 0,
                        "skipped_invalid": 0,
                        "skipped_cap": 0,
                        "skipped_unchanged": 0,
                        "skipped_claim_conflict": 0,
                        "valid_executed": 0,
                    },
                    graph_spec_json=spec_json,
                )
                run.updated_at = datetime.now(UTC)
                session.add(run)
                record_run_terminal_event(session, run)
                session.commit()
                emit_run_terminal(
                    previous_status=previous_status,
                    new_status="failed",
                    identity=worker_identity(),
                    correlation={"run_id": run_id},
                )
                kick_webhook_dispatch(session)
                return

            chunk_size = intake_chunk_size()
            max_inflight = batch_max_inflight()
            # Big batches stream: each chunk is committed and queued while later chunks are
            # still being read, so items appear and start within seconds. Small batches (one
            # chunk), uncapped runs, and runs without Redis queue everything after loading.
            streaming = (
                max_inflight > 0
                and len(listings) > chunk_size
                # An empty store resets the pending list and confirms Redis is reachable.
                and store_batch_pending_ids(run_id, [])
            )
            ramp = IntakeRamp(window=max_inflight, ramp_s=ramp_seconds())
            intake_flag = False if streaming else None
            legacy_pending: list[tuple[int, int]] = []

            if streaming and not commit_s3_intake_progress(
                session,
                run_id,
                spec_json,
                counters.as_meta(len(listings), intake_complete=False),
            ):
                clear_batch_pending_ids(run_id)
                return

            with env_overlay(overlay):
                s3_client = _s3_client_from_env()
                for chunk in chunked(listings, chunk_size):
                    chunk_pending = ingest_s3_chunk(
                        session,
                        run_id=run_id,
                        project_id=project_id,
                        source_id=source_id,
                        bucket=bucket,
                        s3_client=s3_client,
                        chunk=chunk,
                        reprocess_unchanged=reprocess_unchanged,
                        max_files=max_files,
                        lease_duration=lease_duration,
                        counters=counters,
                        timing=timing,
                    )
                    if not commit_s3_intake_progress(
                        session,
                        run_id,
                        spec_json,
                        counters.as_meta(len(listings), intake_complete=intake_flag),
                    ):
                        clear_batch_pending_ids(run_id)
                        return
                    timing.chunks += 1
                    if streaming:
                        dispatch_started = time.perf_counter()
                        dispatch_intake_chunk(session, run_id, chunk_pending, ramp)
                        timing.dispatch_s += time.perf_counter() - dispatch_started
                    else:
                        legacy_pending.extend(chunk_pending)

            if streaming and not commit_s3_intake_progress(
                session,
                run_id,
                spec_json,
                counters.as_meta(len(listings), intake_complete=True),
            ):
                clear_batch_pending_ids(run_id)
                return
            timing.log(run_id=run_id, items=counters.valid, objects=len(listings))

            if counters.valid == 0:
                run = session.exec(
                    select(AgateRun)
                    .where(AgateRun.id == run_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).first()
                if run is None or run.status != "running":
                    session.rollback()
                    return
                previous_status = run.status
                # Caught up: keys existed but nothing new to claim.
                if counters.skipped_unchanged > 0 or counters.skipped_claim_conflict > 0:
                    run.status = "succeeded"
                    run.error_message = None
                    run.updated_at = datetime.now(UTC)
                    session.add(run)
                    record_run_terminal_event(session, run)
                    session.commit()
                    emit_run_terminal(
                        previous_status=previous_status,
                        new_status="succeeded",
                        identity=worker_identity(),
                        correlation={"run_id": run_id},
                    )
                    kick_webhook_dispatch(session)
                    return
                run.status = "failed"
                run.error_message = (
                    "No valid JSON files with a non-empty top-level 'text' field under the prefix."
                )
                run.updated_at = datetime.now(UTC)
                session.add(run)
                record_run_terminal_event(session, run)
                session.commit()
                emit_run_terminal(
                    previous_status=previous_status,
                    new_status="failed",
                    identity=worker_identity(),
                    correlation={"run_id": run_id},
                )
                kick_webhook_dispatch(session)
                return

            if streaming:
                # Every item may already have finished while the last chunks were loading. Skip
                # otherwise: queued items still waiting to start would look stranded.
                if not run_has_unfinished_items(session, run_id):
                    finalize_s3_parent_run_in_session(session, run_id)
                return

            # Queue all ``execute_processed_item`` tasks and return immediately. A ``chord``
            # callback finalizes the parent run when every child finishes — unlike
            # ``group().get()`` inside this task, that does not pin a worker slot while children
            # are waiting to start (avoids deadlock at concurrency=1).
            logger.info(
                "execute_s3_batch_setup: queueing %d execute_processed_item task(s) for run %s",
                counters.valid,
                run_id,
            )
            ordered_ids = order_batch_item_ids_by_text_length(legacy_pending)
            # Sliding window via ``queue_execute_processed_item_chord`` (initial
            # ``S3_BATCH_MAX_INFLIGHT``, then dispatch-on-complete). Falls back to a
            # single chord when uncapped or when the batch fits in one window.
            queue_execute_processed_item_chord(run_id, ordered_ids)
        except Exception as e:
            logger.exception("S3 batch setup failed for run %s", run_id)
            # Unpooled Session: the enclosing `with Session(engine)` above is still
            # held here, and the worker runs pool_size=1 / max_overflow=0, so asking
            # the pool for a second connection blocks until it times out and this
            # handler never marks the run failed. Same rule as
            # _fail_stylebook_bundle_job below.
            with null_pool_session() as session3:
                run_fail = session3.exec(
                    select(AgateRun)
                    .where(AgateRun.id == run_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).first()
                if run_fail is None or run_fail.status != "running":
                    session3.rollback()
                    return
                previous_status = run_fail.status
                run_fail.status = "failed"
                run_fail.error_message = str(e)
                run_fail.updated_at = datetime.now(UTC)
                session3.add(run_fail)
                record_run_terminal_event(session3, run_fail)
                session3.commit()
                emit_run_terminal(
                    previous_status=previous_status,
                    new_status="failed",
                    identity=worker_identity(),
                    correlation={"run_id": run_id},
                )
                kick_webhook_dispatch(session3)


@celery_app.task(name="worker.tasks.finalize_s3_parent_run")
def finalize_s3_parent_run(header_results: list[Any], run_id: str) -> None:
    """Chord body: aggregate parent ``agate_run`` after all ``execute_processed_item`` tasks."""
    del header_results  # each child returns None; status lives on ``agate_processed_item`` rows
    engine = get_engine()
    with Session(engine) as session:
        finalize_s3_parent_run_in_session(session, run_id)


def _s3_output_public_read_by_bucket(spec: GraphSpec) -> dict[str, bool]:
    """``public_read`` per S3Output bucket from graph node params (first node wins)."""
    out: dict[str, bool] = {}
    for node in spec.nodes:
        if node.type != "S3Output":
            continue
        bucket = normalize_s3_output_bucket(str(node.params.get("bucket") or ""))
        if bucket and bucket not in out:
            out[bucket] = bool(node.params.get("public_read"))
    return out


def _stamp_s3_sync_state(
    docs: list[dict[str, Any] | None],
    payload_keys: list[str],
    *,
    synced_at: str,
    error: str | None,
) -> None:
    """Record sync success/failure on each S3Output payload in run + reviewed JSON."""
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        for key in payload_keys:
            target = doc.get(key)
            if not isinstance(target, dict):
                continue
            if error is None:
                target["s3_synced_at"] = synced_at
                target.pop("s3_sync_error", None)
            else:
                target["s3_sync_error"] = error


@celery_app.task(name="worker.tasks.sync_processed_item_s3_output")
def sync_processed_item_s3_output(item_id: int) -> None:
    """Overwrite the S3Output file(s) for one item with its current (reviewed) JSON.

    Uses ``reviewed_output_json`` when review edits exist, otherwise the original
    ``result_json``. The upload targets the same ``s3_bucket``/``s3_key`` recorded
    by the S3Output node at run time, and sync state is stamped back onto the
    item so the review UI can surface it.
    """
    engine = get_engine()
    with Session(engine) as session:
        item = session.get(AgateProcessedItem, item_id)
        if not item or not item.result_json:
            return
        run = session.get(AgateRun, item.run_id)
        if not run:
            return
        graph = session.get(AgateGraph, run.graph_id)
        if not graph:
            return

        try:
            output = json.loads(item.result_json)
        except json.JSONDecodeError:
            return
        if not isinstance(output, dict):
            return
        reviewed: dict[str, Any] | None = None
        if item.reviewed_output_json:
            try:
                parsed = json.loads(item.reviewed_output_json)
                reviewed = parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                reviewed = None

        source = reviewed if reviewed is not None else output
        payloads = s3_output_payloads_in_run_output(source)
        if not payloads:
            logger.info("S3 sync skipped for item %s: no S3 Output upload recorded", item_id)
            return

        spec = GraphSpec.model_validate_json(
            resolve_run_graph_spec_json(
                run_result_json=run.result_json,
                graph_spec_json=graph.spec_json,
            )
        )
        public_read_by_bucket = _s3_output_public_read_by_bucket(spec)
        overlay = merge_project_and_org_llm_api_keys(session, graph.project_id)

        error: str | None = None
        try:
            with env_overlay(overlay):
                s3_client = _s3_client_from_env()
                for payload in payloads.values():
                    bucket = str(payload["s3_bucket"])
                    key = str(payload["s3_key"])
                    logger.info("S3 sync uploading item %s to s3://%s/%s", item_id, bucket, key)
                    upload_s3_output_body(
                        s3_client,
                        bucket=bucket,
                        key=key,
                        body=payload["consolidated"],
                        public_read=public_read_by_bucket.get(bucket, False),
                    )
        except Exception as e:
            logger.exception("S3 sync failed for item %s", item_id)
            error = str(e)

        _stamp_s3_sync_state(
            [output, reviewed],
            list(payloads.keys()),
            synced_at=datetime.now(UTC).isoformat(),
            error=error,
        )
        item.result_json = json.dumps(output)
        item.substrate_article_id = resolve_substrate_article_id_for_processed_item(outputs=output)
        if reviewed is not None:
            item.reviewed_output_json = json.dumps(reviewed)
        item.updated_at = datetime.now(UTC)
        session.add(item)
        session.commit()
