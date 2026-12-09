"""Fuzzy text retrieval channel: pg_trgm over alias and label indexes, SQLite token fallback."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from backfield_db import (
    StylebookLocationAlias,
    StylebookLocationCanonical,
    StylebookOrganizationAlias,
    StylebookOrganizationCanonical,
    StylebookPersonAlias,
    StylebookPersonCanonical,
)
from sqlalchemy import func, or_, text
from sqlmodel import Session, col, select

from backfield_entities.matching.contract import MatchEntityType
from backfield_entities.text.match_normalize import escape_ilike_metacharacters

FUZZY_DEFAULT_LIMIT = 25

# Similarity floors per type for whole-string queries. Shared geographic suffixes
# (", Chicago, IL") make lower location floors match most of the catalog; location
# callers pass the name before the first comma as a word query to keep partial recall.
FUZZY_SIMILARITY_THRESHOLDS: dict[MatchEntityType, float] = {
    "person": 0.3,
    "organization": 0.3,
    "location": 0.45,
}
# Floor for ``word_queries``: the short name must appear nearly whole inside the label.
WORD_SIMILARITY_THRESHOLD = 0.6


@dataclass(frozen=True)
class _FuzzyTables:
    alias_table: str
    alias_fk: str
    canonical_table: str
    alias_model: type
    alias_fk_column: object
    canonical_model: type


_TABLES: dict[MatchEntityType, _FuzzyTables] = {
    "person": _FuzzyTables(
        alias_table="stylebook_person_alias",
        alias_fk="person_canonical_id",
        canonical_table="stylebook_person_canonical",
        alias_model=StylebookPersonAlias,
        alias_fk_column=StylebookPersonAlias.person_canonical_id,
        canonical_model=StylebookPersonCanonical,
    ),
    "organization": _FuzzyTables(
        alias_table="stylebook_organization_alias",
        alias_fk="organization_canonical_id",
        canonical_table="stylebook_organization_canonical",
        alias_model=StylebookOrganizationAlias,
        alias_fk_column=StylebookOrganizationAlias.organization_canonical_id,
        canonical_model=StylebookOrganizationCanonical,
    ),
    "location": _FuzzyTables(
        alias_table="stylebook_location_alias",
        alias_fk="location_canonical_id",
        canonical_table="stylebook_location_canonical",
        alias_model=StylebookLocationAlias,
        alias_fk_column=StylebookLocationAlias.location_canonical_id,
        canonical_model=StylebookLocationCanonical,
    ),
}


def _distinct_queries(queries: Sequence[str | None]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in queries:
        value = " ".join(str(raw or "").lower().split())
        if len(value) >= 2 and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _postgres_fuzzy(
    session: Session,
    *,
    tables: _FuzzyTables,
    stylebook_id: int,
    query: str,
    threshold: float,
    limit: int,
    word_mode: bool,
) -> list[tuple[str, float]]:
    # ``%`` and ``<%`` use the GIN trigram indexes; ``set_config(..., true)`` scopes the
    # floors to this transaction so other sessions on a pooled connection are unaffected.
    session.execute(
        text(
            "SELECT set_config('pg_trgm.similarity_threshold', :th, true), "
            "set_config('pg_trgm.word_similarity_threshold', :wth, true)"
        ),
        {"th": str(threshold), "wth": str(WORD_SIMILARITY_THRESHOLD)},
    )
    if word_mode:
        alias_match = ":q <% a.normalized_alias"
        label_match = ":q <% lower(c2.label)"
        alias_sim = (
            "(word_similarity(:q, a.normalized_alias) + similarity(a.normalized_alias, :q)) / 2"
        )
        label_sim = "(word_similarity(:q, lower(c2.label)) + similarity(lower(c2.label), :q)) / 2"
    else:
        alias_match = "a.normalized_alias % :q"
        label_match = "lower(c2.label) % :q"
        alias_sim = "similarity(a.normalized_alias, :q)"
        label_sim = "similarity(lower(c2.label), :q)"
    stmt = text(
        f"""
        SELECT c.id, MAX(m.sim) AS sim
        FROM (
            SELECT a.{tables.alias_fk} AS cid, {alias_sim} AS sim
            FROM {tables.alias_table} AS a
            WHERE {alias_match} AND a.suppressed IS FALSE
            UNION ALL
            SELECT c2.id AS cid, {label_sim} AS sim
            FROM {tables.canonical_table} AS c2
            WHERE {label_match} AND c2.stylebook_id = :sid
        ) AS m
        JOIN {tables.canonical_table} AS c ON c.id = m.cid
        WHERE c.stylebook_id = :sid AND c.status = 'active'
        GROUP BY c.id
        ORDER BY sim DESC, c.id
        LIMIT :lim
        """  # noqa: S608 - table names come from the fixed _TABLES map
    )
    rows = session.execute(stmt, {"q": query, "sid": stylebook_id, "lim": limit}).all()
    return [(str(row[0]), float(row[1] or 0.0)) for row in rows]


def _sqlite_fuzzy(
    session: Session,
    *,
    tables: _FuzzyTables,
    stylebook_id: int,
    query: str,
    limit: int,
) -> list[tuple[str, None]]:
    words = {tok for tok in query.replace(",", " ").split() if len(tok) >= 3}
    # Three-letter prefixes stand in for trigram tolerance (accents, suffix variants).
    tokens = sorted(words | {tok[:3] for tok in words}, key=len, reverse=True)[:8]
    canonical = tables.canonical_model
    alias = tables.alias_model
    alias_conditions = [col(alias.normalized_alias) == query]  # type: ignore[attr-defined]
    label_conditions = [func.lower(col(canonical.label)) == query]  # type: ignore[attr-defined]
    for token in tokens:
        pattern = f"%{escape_ilike_metacharacters(token)}%"
        alias_conditions.append(col(alias.normalized_alias).like(pattern, escape="\\"))  # type: ignore[attr-defined]
        label_conditions.append(func.lower(col(canonical.label)).like(pattern, escape="\\"))  # type: ignore[attr-defined]
    base_filters = (
        canonical.stylebook_id == stylebook_id,  # type: ignore[attr-defined]
        canonical.status == "active",  # type: ignore[attr-defined]
    )
    alias_ids = session.exec(
        select(canonical.id)  # type: ignore[attr-defined]
        .join(alias, tables.alias_fk_column == canonical.id)  # type: ignore[attr-defined]
        .where(*base_filters, alias.suppressed == False, or_(*alias_conditions))  # type: ignore[attr-defined]  # noqa: E712
        .distinct()
        .limit(limit)
    ).all()
    label_ids = session.exec(
        select(canonical.id)  # type: ignore[attr-defined]
        .where(*base_filters, or_(*label_conditions))
        .limit(limit)
    ).all()
    out: list[tuple[str, None]] = []
    seen: set[str] = set()
    for cid in [*alias_ids, *label_ids]:
        key = str(cid)
        if key not in seen:
            seen.add(key)
            out.append((key, None))
    return out[:limit]


def fuzzy_canonical_ids(
    session: Session,
    *,
    entity_type: MatchEntityType,
    stylebook_id: int,
    queries: Sequence[str | None],
    limit: int = FUZZY_DEFAULT_LIMIT,
    threshold: float | None = None,
    word_queries: Sequence[str | None] = (),
) -> list[tuple[str, float | None]]:
    """Best-first ``(canonical_id, similarity)`` across query variants.

    ``word_queries`` are short distinctive names (for example the text before the first
    comma) matched as a word inside longer labels, so ``Loop`` finds ``The Loop, Chicago``.

    On Postgres the similarity is the best pg_trgm score over aliases and labels. On
    SQLite (tests) it is ``None`` and order follows token containment.
    """
    variants = _distinct_queries(queries)
    heads = _distinct_queries(word_queries)
    if not variants and not heads:
        return []
    tables = _TABLES[entity_type]
    floor = FUZZY_SIMILARITY_THRESHOLDS[entity_type] if threshold is None else threshold
    if session.get_bind().dialect.name != "postgresql":
        merged: list[tuple[str, float | None]] = []
        seen: set[str] = set()
        for variant in _distinct_queries([*variants, *heads]):
            for cid, hint in _sqlite_fuzzy(
                session, tables=tables, stylebook_id=stylebook_id, query=variant, limit=limit
            ):
                if cid not in seen:
                    seen.add(cid)
                    merged.append((cid, hint))
        return merged[:limit]

    best: dict[str, float] = {}
    searches = [(variant, False) for variant in variants]
    searches += [(head, True) for head in heads]
    for query, word_mode in searches:
        for cid, sim in _postgres_fuzzy(
            session,
            tables=tables,
            stylebook_id=stylebook_id,
            query=query,
            threshold=floor,
            limit=limit,
            word_mode=word_mode,
        ):
            if sim > best.get(cid, -1.0):
                best[cid] = sim
    ranked = sorted(best.items(), key=lambda item: (-item[1], item[0]))[:limit]
    return [(cid, sim) for cid, sim in ranked]
