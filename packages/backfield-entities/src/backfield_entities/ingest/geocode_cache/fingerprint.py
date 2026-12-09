"""Stable fingerprint for ``substrate_location_cache`` rows (must match ingest)."""

from __future__ import annotations

import hashlib
import json
import re

from backfield_entities.text.match_normalize import normalize_match_text

_WS_RE = re.compile(r"\s+")


def normalize_substrate_cache_query(value: str) -> str:
    """Lowercase single-spaced query key; must stay aligned with worker ingest."""
    return normalize_match_text(value)


def _sha256_hex(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def substrate_location_cache_query_fingerprint(
    *,
    project_id: int,
    normalized_query: str,
    location_type: str | None,
) -> str:
    """SHA256 of JSON payload; identical to historical worker ``_cache_fingerprint``."""
    return _sha256_hex(
        json.dumps(
            {
                "project_id": project_id,
                "normalized_query": normalized_query,
                "location_type": location_type,
            },
            sort_keys=True,
        )
    )


