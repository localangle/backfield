"""Shared matcher contract: one shortlist shape for every entity type and caller."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, Field

MatchEntityType = Literal["person", "organization", "location"]
MatchChannel = Literal["alias_exact", "fuzzy_text", "semantic", "proximity", "article_alias"]

MATCHER_ALGORITHM_VERSION = "matcher-v1"


class MatchEntry(BaseModel):
    """One ranked canonical candidate for a mention or canonical."""

    canonical_id: str
    label: str
    score: float
    strong: bool = Field(
        default=False,
        description="True when rules alone treat this as the same entity (exact name/alias tier).",
    )
    reasons: list[str] = Field(default_factory=list)
    channels: list[MatchChannel] = Field(default_factory=list)


class MatchShortlist(BaseModel):
    """Best-first canonical candidates; empty means no plausible existing canonical."""

    entity_type: MatchEntityType
    entries: list[MatchEntry] = Field(default_factory=list)
    algorithm_version: str = MATCHER_ALGORITHM_VERSION

    @property
    def fingerprint(self) -> str:
        return shortlist_fingerprint(self.entries, self.algorithm_version)

    @property
    def strong_entries(self) -> list[MatchEntry]:
        return [entry for entry in self.entries if entry.strong]

    def as_pairs(self) -> list[tuple[str, str]]:
        return [(entry.canonical_id, entry.label) for entry in self.entries]


def shortlist_fingerprint(entries: Iterable[MatchEntry], algorithm_version: str) -> str:
    """Stable key for "the same question": candidate ids plus matcher version, order-free."""
    ids = sorted({entry.canonical_id for entry in entries})
    payload = algorithm_version + "|" + ",".join(ids)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def merge_channel(entry: MatchEntry, channel: MatchChannel, reason: str | None = None) -> None:
    if channel not in entry.channels:
        entry.channels.append(channel)
    if reason and reason not in entry.reasons:
        entry.reasons.append(reason)
