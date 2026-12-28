"""Decide whether a run's geocoder dependency failed, and say so on the run.

Context. On 2026-12-04 a 100-article ingest reported 100 succeeded and 0 failed
while every one of its 2270 geocoder calls returned HTTP 401. The counters that
would have shown it were already being recorded per item, and were already
being read by the run page -- but only from the RUN result, which for a batch
run carries no node output at all. So the evidence existed and reached nobody.

This module closes both halves:

* ``collect_item_geocoder_health`` rolls the per-item counters up onto the run
  at finalize time, once, instead of at page-render time.
* ``geocoder_failure_reason`` turns those counters into a verdict, using the
  failed-request ratio per provider rather than the count of empty geometry.
  Empty geometry is the wrong signal: a genuine "no such place" is common and
  would swamp any threshold.

The threshold is per provider, deliberately. A run where Pelias returns 401 for
every call and Nominatim quietly covers for it still produces geometry, so an
overall-coverage test calls it healthy. It is not healthy: the fallback
geometry is a different shape from a different source, and (BBA1-5299) the
geocode cache will keep serving it after the provider comes back.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from typing import Any

from agate_utils.geocoding.provider_health import (
    COUNTER_FIELDS,
    ERROR_FIELDS,
    merge_health_snapshots,
    unhealthy_providers,
)

#: Fraction of a provider's calls that must fail before the run is failed.
#: 0.5 means "most of what we asked this provider for did not come back".
DEFAULT_ERROR_RATIO_THRESHOLD = 0.5

#: Below this many calls a provider is too small a sample to fail a run on.
#: One timeout in a one-call run is not an outage.
DEFAULT_MIN_ATTEMPTS = 5

_RATIO_ENV = "BACKFIELD_GEOCODER_ERROR_RATIO_THRESHOLD"
_MIN_ATTEMPTS_ENV = "BACKFIELD_GEOCODER_MIN_ATTEMPTS"

HEALTH_KEY = "geocoder_provider_health"
COVERAGE_KEY = "geocoder_coverage"

#: Fraction of a run's live location mentions that must carry geometry before
#: the run is called covered.
#:
#: Measured on the restored pilot, 2026-12-14, per run:
#:
#:   fec56aea  2026-09-14  100 articles  310/428   72%   healthy baseline
#:   65aa2997  2026-12-09   13 articles   58/63    92%
#:   7e31d19f  2026-12-09   12 articles   52/56    93%
#:   1ec1ba40  2026-09-14    5 articles   11/14    79%
#:   bf8a867f  2026-09-14    5 articles   11/14    79%
#:   721e0e70  2026-10-14   20 articles   27/80    34%   Pelias dead that day
#:   435314bd  2026-10-14    4 articles    4/19    21%   Pelias dead that day
#:
#: A healthy run sits at 72-93%, NOT near 100%: plenty of extracted places
#: legitimately never geocode. The 2026-12-04 damaged run reached 88 of 821,
#: about 11%. 0.5 sits in the gap, and the only runs above that fail it are
#: the two from inside the outage.
#:
#: Caveat on those numbers: they are today's database attributed to past runs,
#: so they are indicative rather than exact. In production this is measured
#: when the run finalizes, which is the state that run actually produced.
DEFAULT_MIN_COVERAGE_RATIO = 0.5
_COVERAGE_ENV = "BACKFIELD_GEOCODER_MIN_COVERAGE_RATIO"

#: Below this many mentions a run is too small to judge coverage on.
DEFAULT_MIN_COVERAGE_MENTIONS = 20


def error_ratio_threshold() -> float:
    raw = os.environ.get(_RATIO_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_ERROR_RATIO_THRESHOLD
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_ERROR_RATIO_THRESHOLD
    # A threshold outside (0, 1] cannot mean anything. Above 1 nothing ever
    # fires; at or below 0 everything does, including a clean run.
    if value <= 0 or value > 1:
        return DEFAULT_ERROR_RATIO_THRESHOLD
    return value


def min_attempts() -> int:
    raw = os.environ.get(_MIN_ATTEMPTS_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_MIN_ATTEMPTS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MIN_ATTEMPTS
    return max(1, value)


def geocoder_health_from_payload(payload: object) -> dict[str, dict[str, int]]:
    """Collect the DISTINCT ``geocoder_provider_health`` blocks in one item payload.

    The executor namespaces node output by node id, so the block sits one level
    down -- and a downstream node that passes its upstream state through
    carries a verbatim copy of it. Measured on run 65aa2997: every item holds
    the identical block under both ``geocode_agent`` and ``stylebook_output``,
    so summing every occurrence returned exactly twice the truth (448 auth
    errors where there were 224).

    Identical blocks are therefore counted once. The cost is that two separate
    geocode nodes whose counters agreed on all eight fields would be counted
    once instead of twice. With ``attempted``, ``matched`` and ``no_match`` in
    the block that coincidence is remote, and under-counting fails safe where
    double-counting does not.
    """
    merged: dict[str, dict[str, int]] = {}
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            return merged
    if not isinstance(payload, dict):
        return merged

    seen: set[str] = set()

    def _take(block: object) -> None:
        if not isinstance(block, dict) or not block:
            return
        signature = json.dumps(block, sort_keys=True)
        if signature in seen:
            return
        seen.add(signature)
        merge_health_snapshots(merged, block)

    _take(payload.get(HEALTH_KEY))
    for key, value in payload.items():
        if key == HEALTH_KEY:
            continue
        if isinstance(value, dict):
            _take(value.get(HEALTH_KEY))
    return merged


def merge_many(payloads: Iterable[object]) -> dict[str, dict[str, int]]:
    merged: dict[str, dict[str, int]] = {}
    for payload in payloads:
        merge_health_snapshots(merged, geocoder_health_from_payload(payload))
    return merged


def collect_item_geocoder_health(session: Any, run_id: str) -> dict[str, dict[str, int]]:
    """Roll every processed item's geocoder counters up into one map for the run.

    Reads one item payload at a time rather than materializing all of them. This
    runs once, when the run finalizes, and never on a page render -- which is
    the reason the run API declines to scan item results itself.
    """
    from backfield_db import AgateProcessedItem
    from sqlmodel import select

    merged: dict[str, dict[str, int]] = {}
    statement = (
        select(AgateProcessedItem.result_json)
        .where(AgateProcessedItem.run_id == run_id)
        .order_by(AgateProcessedItem.id)
    )
    result = session.execute(statement).yield_per(10)
    for row in result:
        # ``session.execute`` on a single-column select yields SQLAlchemy Row
        # objects, which are tuple-LIKE but not tuple subclasses. Testing with
        # isinstance(row, tuple) silently passed the Row itself to the parser,
        # which then found no dict and returned nothing at all.
        raw = row[0]
        if not raw:
            continue
        merge_health_snapshots(merged, geocoder_health_from_payload(raw))
    return merged


def geocoder_failure_reason(health: dict[str, dict[str, int]]) -> str | None:
    """A one-line reason when a provider failed too much, else ``None``.

    ``None`` means the run is clean as far as the geocoder is concerned. That
    includes a run where every lookup was a genuine no-match, and a run that
    never called a geocoder at all.
    """
    if not health:
        return None
    threshold = error_ratio_threshold()
    floor = min_attempts()
    eligible = {
        provider: counts
        for provider, counts in health.items()
        if isinstance(counts, dict) and int(counts.get("attempted") or 0) >= floor
    }
    ratios = unhealthy_providers(eligible, error_ratio_threshold=threshold)
    if not ratios:
        return None
    parts = []
    for provider in sorted(ratios):
        counts = eligible[provider]
        attempted = int(counts.get("attempted") or 0)
        failed = int(counts.get("failed_call") or 0)
        # The per-request counters say HOW it failed; the failed-call count
        # says how often. They differ whenever a retry succeeded.
        detail = ", ".join(
            f"{name}={int(counts.get(name) or 0)}"
            for name in ERROR_FIELDS
            if int(counts.get(name) or 0)
        )
        suffix = f" ({detail})" if detail else ""
        parts.append(f"{provider}: {failed} of {attempted} calls failed{suffix}")
    return (
        "Geocoder dependency failed; results are incomplete. "
        + "; ".join(parts)
    )


def min_coverage_ratio() -> float:
    raw = os.environ.get(_COVERAGE_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_MIN_COVERAGE_RATIO
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_MIN_COVERAGE_RATIO
    if value < 0 or value > 1:
        return DEFAULT_MIN_COVERAGE_RATIO
    return value


def collect_run_geometry_coverage(session: Any, run_id: str) -> dict[str, int]:
    """How much of what this run wrote actually carries geometry.

    The second signal, and a different question from provider health. Pelias
    can be rejecting every call while Nominatim quietly covers for it: health
    is bad, coverage is fine. Both are worth knowing and neither implies the
    other.

    Measured in the database, from the articles the run touched, rather than
    by parsing the item payload. The database is where geometry actually ends
    up, after the persist has bound it, so it answers the question directly
    and cannot drift from however the payload happens to be shaped.

    (An earlier version of this note claimed the payload carries no geocode
    block at all. That was wrong: it was checking for a ``geocoding`` key,
    while the persist reads ``geocode``. On run 65aa2997, 4 of 7 area entries
    do carry ``geocode``; the 3 that do not are identity-resolved countries.)
    """
    from backfield_db import AgateProcessedItem, SubstrateLocation, SubstrateLocationMention
    from backfield_entities.geo.area_disposition import shapeless_by_decision
    from backfield_entities.geo.place_shape import has_shape
    from sqlalchemy import func
    from sqlmodel import select

    article_ids = [
        int(row[0])
        for row in session.execute(
            select(AgateProcessedItem.substrate_article_id).where(
                AgateProcessedItem.run_id == run_id,
                AgateProcessedItem.substrate_article_id.is_not(None),
            )
        )
        if row[0] is not None
    ]
    if not article_ids:
        return {}

    mentions = int(
        session.scalar(
            select(func.count())
            .select_from(SubstrateLocationMention)
            .where(
                SubstrateLocationMention.article_id.in_(article_ids),
                SubstrateLocationMention.deleted == False,  # noqa: E712
            )
        )
        or 0
    )
    with_geometry = int(
        session.scalar(
            select(func.count())
            .select_from(SubstrateLocationMention)
            .join(
                SubstrateLocation,
                SubstrateLocation.id == SubstrateLocationMention.location_id,
            )
            .where(
                SubstrateLocationMention.article_id.in_(article_ids),
                SubstrateLocationMention.deleted == False,  # noqa: E712
                has_shape(SubstrateLocation),
            )
        )
        or 0
    )
    by_decision = int(
        session.scalar(
            select(func.count())
            .select_from(SubstrateLocationMention)
            .join(
                SubstrateLocation,
                SubstrateLocation.id == SubstrateLocationMention.location_id,
            )
            .where(
                SubstrateLocationMention.article_id.in_(article_ids),
                SubstrateLocationMention.deleted == False,  # noqa: E712
                shapeless_by_decision(),
            )
        )
        or 0
    )
    return {
        "articles": len(article_ids),
        "mentions": mentions,
        "with_geometry": with_geometry,
        "shapeless_by_decision": by_decision,
    }


def coverage_failure_reason(
    coverage: dict[str, int],
    *,
    health: dict[str, dict[str, int]] | None = None,
) -> str | None:
    """A one-line reason when too little of what the run wrote has geometry.

    ``health`` gates the check: when a run called no geocoder at all there is
    nothing to say about geocoder coverage, and judging it on how much geometry
    its articles happen to carry would fail graphs that never geocode.

    An area with no stored boundary has no geometry on purpose. It says nothing about the
    geocoder, so it is not counted.
    """
    if health is not None and not health:
        return None
    mentions = int(coverage.get("mentions") or 0) - int(
        coverage.get("shapeless_by_decision") or 0
    )
    if mentions < DEFAULT_MIN_COVERAGE_MENTIONS:
        return None
    with_geometry = int(coverage.get("with_geometry") or 0)
    ratio = with_geometry / mentions
    floor = min_coverage_ratio()
    if ratio >= floor:
        return None
    return (
        f"Geocoder produced too little geometry: {with_geometry} of {mentions} "
        f"location mention(s) have geometry ({ratio:.0%}, floor is {floor:.0%})."
    )


def health_summary_for_log(health: dict[str, dict[str, int]]) -> str:
    """Compact per-provider line for operator-facing logs."""
    if not health:
        return "no geocoder calls"
    return "; ".join(
        f"{provider} "
        + " ".join(
            f"{name}={int(counts.get(name) or 0)}"
            for name in COUNTER_FIELDS
            if int(counts.get(name) or 0)
        )
        for provider, counts in sorted(health.items())
        if isinstance(counts, dict)
    )


__all__ = [
    "DEFAULT_ERROR_RATIO_THRESHOLD",
    "DEFAULT_MIN_ATTEMPTS",
    "HEALTH_KEY",
    "COVERAGE_KEY",
    "DEFAULT_MIN_COVERAGE_MENTIONS",
    "DEFAULT_MIN_COVERAGE_RATIO",
    "collect_item_geocoder_health",
    "collect_run_geometry_coverage",
    "coverage_failure_reason",
    "error_ratio_threshold",
    "geocoder_failure_reason",
    "geocoder_health_from_payload",
    "health_summary_for_log",
    "merge_many",
    "min_attempts",
    "min_coverage_ratio",
]
