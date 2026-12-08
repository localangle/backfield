"""Semantic retrieval channel: compare a mention's embeddings with those of candidate canonicals.

The semantic document tables have no vector index, so this channel does not search the
whole catalog. It scores a bounded pool (usually the widened fuzzy pool) and promotes
candidates whose mention contexts read like the same entity.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from backfield_db import (
    SubstrateLocation,
    SubstrateLocationSemanticDocument,
    SubstrateOrganization,
    SubstrateOrganizationSemanticDocument,
    SubstratePerson,
    SubstratePersonSemanticDocument,
)
from backfield_db.semantic_indexing import SEMANTIC_EMBEDDING_STATUS_READY
from sqlalchemy import func
from sqlmodel import Session, col, select

from backfield_entities.ingest.semantic_indexing.search import (
    _coerce_embedding_vector,
    cosine_similarity,
)
from backfield_entities.matching.contract import MatchEntityType

SEMANTIC_PROMOTE_SIMILARITY = 0.82
_DOCS_PER_ENTITY = 3


@dataclass(frozen=True)
class _SemanticTables:
    doc_model: type
    doc_entity_column: object
    substrate_model: type
    substrate_canonical_column: object


_TABLES: dict[MatchEntityType, _SemanticTables] = {
    "person": _SemanticTables(
        doc_model=SubstratePersonSemanticDocument,
        doc_entity_column=SubstratePersonSemanticDocument.person_id,
        substrate_model=SubstratePerson,
        substrate_canonical_column=SubstratePerson.stylebook_person_canonical_id,
    ),
    "organization": _SemanticTables(
        doc_model=SubstrateOrganizationSemanticDocument,
        doc_entity_column=SubstrateOrganizationSemanticDocument.organization_id,
        substrate_model=SubstrateOrganization,
        substrate_canonical_column=SubstrateOrganization.stylebook_organization_canonical_id,
    ),
    "location": _SemanticTables(
        doc_model=SubstrateLocationSemanticDocument,
        doc_entity_column=SubstrateLocationSemanticDocument.location_id,
        substrate_model=SubstrateLocation,
        substrate_canonical_column=SubstrateLocation.stylebook_location_canonical_id,
    ),
}


def _ready_filters(doc_model: type) -> tuple[object, ...]:
    return (
        doc_model.embedding_status == SEMANTIC_EMBEDDING_STATUS_READY,  # type: ignore[attr-defined]
        col(doc_model.embedding).isnot(None),  # type: ignore[attr-defined]
        doc_model.active.is_(True),  # type: ignore[attr-defined]
    )


def _probe_vectors(
    session: Session, *, tables: _SemanticTables, substrate_id: int
) -> list[list[float]]:
    doc = tables.doc_model
    rows = session.exec(
        select(doc.embedding)  # type: ignore[attr-defined]
        .where(tables.doc_entity_column == substrate_id, *_ready_filters(doc))
        .order_by(col(doc.id).desc())  # type: ignore[attr-defined]
        .limit(_DOCS_PER_ENTITY)
    ).all()
    vectors = [_coerce_embedding_vector(raw) for raw in rows]
    return [vector for vector in vectors if vector]


def _canonical_vectors(
    session: Session,
    *,
    tables: _SemanticTables,
    canonical_ids: Sequence[str],
    exclude_substrate_id: int,
) -> dict[str, list[list[float]]]:
    doc = tables.doc_model
    substrate = tables.substrate_model
    ranked = (
        select(
            tables.substrate_canonical_column.label("canonical_id"),  # type: ignore[attr-defined]
            doc.embedding.label("embedding"),  # type: ignore[attr-defined]
            func.row_number()
            .over(
                partition_by=tables.substrate_canonical_column,
                order_by=col(doc.id).desc(),  # type: ignore[attr-defined]
            )
            .label("rn"),
        )
        .join(substrate, substrate.id == tables.doc_entity_column)  # type: ignore[attr-defined]
        .where(
            col(tables.substrate_canonical_column).in_(list(canonical_ids)),
            substrate.id != exclude_substrate_id,  # type: ignore[attr-defined]
            *_ready_filters(doc),
        )
        .subquery()
    )
    rows = session.exec(
        select(ranked.c.canonical_id, ranked.c.embedding).where(ranked.c.rn <= _DOCS_PER_ENTITY)
    ).all()
    out: dict[str, list[list[float]]] = {}
    for canonical_id, raw in rows:
        vector = _coerce_embedding_vector(raw)
        if canonical_id is not None and vector:
            out.setdefault(str(canonical_id), []).append(vector)
    return out


def semantic_similarity_by_canonical(
    session: Session,
    *,
    entity_type: MatchEntityType,
    substrate_id: int,
    canonical_ids: Sequence[str],
) -> dict[str, float]:
    """Best cosine similarity between the mention's documents and each canonical's documents.

    Returns an empty map when the mention has no ready embeddings.
    """
    if not canonical_ids:
        return {}
    tables = _TABLES[entity_type]
    probes = _probe_vectors(session, tables=tables, substrate_id=substrate_id)
    if not probes:
        return {}
    by_canonical = _canonical_vectors(
        session,
        tables=tables,
        canonical_ids=canonical_ids,
        exclude_substrate_id=substrate_id,
    )
    scores: dict[str, float] = {}
    for canonical_id, vectors in by_canonical.items():
        scores[canonical_id] = max(
            cosine_similarity(probe, vector) for probe in probes for vector in vectors
        )
    return scores
