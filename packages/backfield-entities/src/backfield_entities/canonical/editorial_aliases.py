"""Load editor-approved canonical aliases for link validation and quality checks."""

from __future__ import annotations

from collections.abc import Callable, Iterator

from backfield_db import (
    StylebookLocationAlias,
    StylebookOrganizationAlias,
    StylebookPersonAlias,
)
from sqlmodel import Session, col, select

# Postgres accepts at most 65,535 bound parameters per statement; a Stylebook can have more
# canonicals than that, so alias lookups go in batches.
_ALIAS_ID_CHUNK_SIZE = 5_000


def _id_chunks(canonical_ids: list[str]) -> Iterator[list[str]]:
    for start in range(0, len(canonical_ids), _ALIAS_ID_CHUNK_SIZE):
        yield canonical_ids[start : start + _ALIAS_ID_CHUNK_SIZE]


def _editorial_alias_keys(
    rows: list[tuple[str | None, str | None, str | None]],
    *,
    is_editorial_provenance: Callable[[str | None], bool],
) -> dict[str, frozenset[str]]:
    out: dict[str, set[str]] = {}
    for canonical_id, normalized_alias, provenance in rows:
        if canonical_id is None or not normalized_alias:
            continue
        if not is_editorial_provenance(provenance):
            continue
        out.setdefault(str(canonical_id), set()).add(str(normalized_alias).strip())
    return {canonical_id: frozenset(keys) for canonical_id, keys in out.items()}


def load_person_editorial_alias_keys(
    session: Session,
    *,
    canonical_ids: list[str],
) -> dict[str, frozenset[str]]:
    # Local imports avoid entity-package initialization cycles with canonical policy.
    from backfield_entities.entities.person.catalog_provenance import (
        is_person_alias_trusted_for_link_checks,
    )

    if not canonical_ids:
        return {}
    rows = [
        row
        for chunk in _id_chunks(canonical_ids)
        for row in session.exec(
            select(
                StylebookPersonAlias.person_canonical_id,
                StylebookPersonAlias.normalized_alias,
                StylebookPersonAlias.provenance,
            ).where(
                col(StylebookPersonAlias.person_canonical_id).in_(chunk),
                StylebookPersonAlias.suppressed.is_(False),
            )
        ).all()
    ]
    return _editorial_alias_keys(
        rows,
        is_editorial_provenance=is_person_alias_trusted_for_link_checks,
    )


def load_location_editorial_alias_keys(
    session: Session,
    *,
    canonical_ids: list[str],
) -> dict[str, frozenset[str]]:
    # Local imports avoid entity-package initialization cycles with canonical policy.
    from backfield_entities.entities.location.catalog_provenance import (
        is_location_alias_trusted_for_link_checks,
    )

    if not canonical_ids:
        return {}
    rows = [
        row
        for chunk in _id_chunks(canonical_ids)
        for row in session.exec(
            select(
                StylebookLocationAlias.location_canonical_id,
                StylebookLocationAlias.normalized_alias,
                StylebookLocationAlias.provenance,
            ).where(
                col(StylebookLocationAlias.location_canonical_id).in_(chunk),
                StylebookLocationAlias.suppressed.is_(False),
            )
        ).all()
    ]
    return _editorial_alias_keys(
        rows,
        is_editorial_provenance=is_location_alias_trusted_for_link_checks,
    )


def location_has_trusted_alias(
    session: Session,
    *,
    canonical_id: str,
    name_or_normalized_name: str,
) -> bool:
    """Return whether a reviewed alias explicitly confirms this location identity."""
    from backfield_entities.entities.location.recall import location_alias_lookup_keys

    alias_keys = load_location_editorial_alias_keys(
        session,
        canonical_ids=[str(canonical_id)],
    ).get(str(canonical_id), frozenset())
    substrate_keys = set(location_alias_lookup_keys(name_or_normalized_name))
    return bool(substrate_keys & set(alias_keys))


def load_organization_editorial_alias_keys(
    session: Session,
    *,
    canonical_ids: list[str],
) -> dict[str, frozenset[str]]:
    # Local imports avoid entity-package initialization cycles with canonical policy.
    from backfield_entities.entities.organization.catalog_provenance import (
        is_organization_catalog_editorial_provenance,
    )

    if not canonical_ids:
        return {}
    rows = [
        row
        for chunk in _id_chunks(canonical_ids)
        for row in session.exec(
            select(
                StylebookOrganizationAlias.organization_canonical_id,
                StylebookOrganizationAlias.normalized_alias,
                StylebookOrganizationAlias.provenance,
            ).where(
                col(StylebookOrganizationAlias.organization_canonical_id).in_(chunk),
                StylebookOrganizationAlias.suppressed.is_(False),
            )
        ).all()
    ]
    return _editorial_alias_keys(
        rows,
        is_editorial_provenance=is_organization_catalog_editorial_provenance,
    )
