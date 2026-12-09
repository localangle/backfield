"""Estimated AI cost rollups and geocoder provider health for runs and processed items."""

from __future__ import annotations

from decimal import Decimal

from agate_runtime.run_graph_spec import (
    GRAPH_SPEC_JSON_KEY,
    parse_run_result_payload,
)
from api.runs.schemas import DEFAULT_AI_COST_CURRENCY, GeocoderProviderHealthOut
from backfield_db import (
    BackfieldAiCallRecord,
)
from sqlalchemy import case, func, or_
from sqlmodel import Session, select


def _ai_cost_incomplete_expr():
    return or_(
        BackfieldAiCallRecord.cost_estimate_incomplete.is_(True),
        BackfieldAiCallRecord.estimated_cost.is_(None),
    )


def ai_cost_incomplete_aggregate():
    return func.max(
        case(
            (_ai_cost_incomplete_expr(), 1),
            else_=0,
        )
    )


def rollup_ai_costs_for_run(
    session: Session, run_id: str
) -> tuple[dict[int, tuple[Decimal, bool]], tuple[Decimal, bool], str]:
    """Aggregate LiteLLM-derived costs per ``processed_item_id`` for the run.

    Returns ``(per_item_id -> (total, incomplete_flag), (null_item_total, incomplete), currency)``.
    Rows with ``processed_item_id IS NULL`` belong to the second tuple (whole-graph execution).
    """
    rows = session.exec(
        select(
            BackfieldAiCallRecord.processed_item_id,
            func.sum(func.coalesce(BackfieldAiCallRecord.estimated_cost, 0)),
            ai_cost_incomplete_aggregate(),
            func.max(BackfieldAiCallRecord.currency),
        )
        .where(BackfieldAiCallRecord.run_id == run_id)
        .group_by(BackfieldAiCallRecord.processed_item_id)
    ).all()
    by_item: dict[int, tuple[Decimal, bool]] = {}
    null_total = Decimal("0")
    null_inc = False
    currency = DEFAULT_AI_COST_CURRENCY
    for processed_item_id, total, incomplete_flag, row_currency in rows:
        if row_currency:
            currency = str(row_currency)
        est = Decimal(str(total)) if total is not None else Decimal("0")
        inc = bool(incomplete_flag)
        if processed_item_id is None:
            null_total = est
            null_inc = inc
        else:
            by_item[int(processed_item_id)] = (est, inc)

    return by_item, (null_total, null_inc), currency


def rollup_ai_costs_for_processed_item_ids(
    session: Session,
    *,
    run_id: str,
    item_ids: list[int],
) -> dict[int, tuple[Decimal, bool, str]]:
    if not item_ids:
        return {}
    rows = session.exec(
        select(
            BackfieldAiCallRecord.processed_item_id,
            func.sum(func.coalesce(BackfieldAiCallRecord.estimated_cost, 0)),
            ai_cost_incomplete_aggregate(),
            func.max(BackfieldAiCallRecord.currency),
        )
        .where(
            BackfieldAiCallRecord.run_id == run_id,
            BackfieldAiCallRecord.processed_item_id.in_(item_ids),
        )
        .group_by(BackfieldAiCallRecord.processed_item_id)
    ).all()
    out: dict[int, tuple[Decimal, bool, str]] = {}
    for processed_item_id, total, incomplete_flag, row_currency in rows:
        if processed_item_id is None:
            continue
        currency = str(row_currency) if row_currency else DEFAULT_AI_COST_CURRENCY
        est = Decimal(str(total)) if total is not None else Decimal("0")
        out[int(processed_item_id)] = (est, bool(incomplete_flag), currency)
    return out


def total_ai_cost_from_rollup(
    by_item: dict[int, tuple[Decimal, bool]],
    null_b: tuple[Decimal, bool],
) -> tuple[Decimal, bool]:
    null_cost, null_inc = null_b
    total = null_cost
    incomplete = null_inc
    for _iid, (est, item_inc) in by_item.items():
        total += est
        incomplete = incomplete or item_inc
    return total, incomplete


def rollup_ai_cost_totals_for_run_ids(
    session: Session, run_ids: list[str]
) -> dict[str, tuple[Decimal, bool, str]]:
    """Per-run sum of all ``BackfieldAiCallRecord`` rows (one aggregated DB round-trip)."""
    if not run_ids:
        return {}
    rows = session.exec(
        select(
            BackfieldAiCallRecord.run_id,
            func.sum(func.coalesce(BackfieldAiCallRecord.estimated_cost, 0)),
            ai_cost_incomplete_aggregate(),
            func.max(BackfieldAiCallRecord.currency),
        )
        .where(BackfieldAiCallRecord.run_id.in_(run_ids))
        .group_by(BackfieldAiCallRecord.run_id)
    ).all()
    out: dict[str, tuple[Decimal, bool, str]] = {}
    for run_id, total, incomplete_flag, row_currency in rows:
        if run_id is None:
            continue
        currency = str(row_currency) if row_currency else DEFAULT_AI_COST_CURRENCY
        est = Decimal(str(total)) if total is not None else Decimal("0")
        out[str(run_id)] = (est, bool(incomplete_flag), currency)
    for run_id in run_ids:
        out.setdefault(run_id, (Decimal("0"), False, DEFAULT_AI_COST_CURRENCY))
    return out


def _merge_geocoder_health_maps(
    into: dict[str, dict[str, int]],
    raw: object,
) -> None:
    if not isinstance(raw, dict):
        return
    for provider, counts in raw.items():
        if not isinstance(provider, str) or not isinstance(counts, dict):
            continue
        bucket = into.setdefault(
            provider,
            {"auth_error": 0, "rate_limit": 0, "http_error": 0},
        )
        for key in ("auth_error", "rate_limit", "http_error"):
            try:
                bucket[key] += int(counts.get(key) or 0)
            except (TypeError, ValueError):
                continue


def geocoder_provider_health_for_run(
    result_json: str | None,
) -> tuple[list[GeocoderProviderHealthOut], bool]:
    """Read provider health from the run result only.

    Processed-item results are not scanned here. Those payloads are the full node
    output for every item, and loading them makes the run page wait on run size.
    """
    merged: dict[str, dict[str, int]] = {}
    payload = parse_run_result_payload(result_json)
    _merge_geocoder_health_maps(merged, payload.get("geocoder_provider_health"))
    # Single-item runs store executor output on result_json; scan node contributions.
    for key, value in payload.items():
        if key in ("items", "s3_batch", GRAPH_SPEC_JSON_KEY, "geocoder_provider_health"):
            continue
        if isinstance(value, dict):
            _merge_geocoder_health_maps(merged, value.get("geocoder_provider_health"))

    rows = [
        GeocoderProviderHealthOut(
            provider=provider,
            auth_error=int(counts.get("auth_error") or 0),
            rate_limit=int(counts.get("rate_limit") or 0),
            http_error=int(counts.get("http_error") or 0),
        )
        for provider, counts in sorted(merged.items())
        if any(int(counts.get(k) or 0) > 0 for k in ("auth_error", "rate_limit", "http_error"))
    ]
    degraded = any(row.auth_error > 0 or row.rate_limit > 0 for row in rows)
    return rows, degraded
