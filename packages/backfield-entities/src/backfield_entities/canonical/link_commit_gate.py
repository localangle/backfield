"""Sync auto-ingest veto before committing substrate→canonical links.

Blocks high-confidence but obviously wrong links (and alias-poisoned exact matches)
during ingest. Manual Stylebook UI commits are not gated here.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from backfield_db import (
    StylebookLocationCanonical,
    StylebookOrganizationCanonical,
    StylebookPersonCanonical,
    SubstrateLocation,
    SubstrateOrganization,
    SubstratePerson,
)
from sqlmodel import Session

from backfield_entities.canonical.editorial_aliases import (
    load_location_editorial_alias_keys,
    load_organization_editorial_alias_keys,
    load_person_editorial_alias_keys,
    location_has_trusted_alias,
)
from backfield_entities.canonical.jurisdiction import place_extract_components_from_entry
from backfield_entities.canonical.link_matrix import (
    autolink_container_to_fine_denied,
    link_pair_allowed,
)
from backfield_entities.canonical.plan_types import (
    SYNC_LINK_COMMIT_VETO_CODE,
    UNCONFIRMED_SYNC_VETO_CODES,
    CanonicalPersistDecision,
    CanonicalPersistPlan,
)
from backfield_entities.ingest.geocode_cache.sanity import (
    canonical_location_self_consistency_blocked,
    named_location_identity_corroborated,
    named_poi_names_match,
    substrate_canonical_jurisdiction_compatible,
    substrate_canonical_link_blocked_by_content_sanity,
)
from backfield_entities.text.match_normalize import match_fold_key

logger = logging.getLogger(__name__)

EntityType = Literal["person", "organization", "location"]

VETO_OBVIOUS_NAME_MISMATCH = "obvious_name_mismatch"
VETO_CONTENT_SANITY_BLOCKED = "content_sanity_blocked"
# Names agree, but the content check could not confirm the match (e.g. a missing street number).
VETO_CONTENT_UNCONFIRMED = "content_unconfirmed"
VETO_LINK_PAIR_DENIED = "link_pair_denied"
VETO_CANONICAL_MISSING = "canonical_missing"
VETO_CANONICAL_INACTIVE = "canonical_inactive"
VETO_CANONICAL_SELF_INCONSISTENT = "canonical_self_inconsistent"
VETO_JURISDICTION_MISMATCH = "jurisdiction_mismatch"

# An existing link to a missing or inactive canonical is broken and must be re-planned.
_BROKEN_LINK_VETOES: frozenset[str] = frozenset({VETO_CANONICAL_MISSING, VETO_CANONICAL_INACTIVE})
LINK_GATE_VETO_RETAINED_CODE = "link_gate_veto_retained"


def _person_link_blocked(
    session: Session,
    *,
    person: SubstratePerson,
    canonical_id: str,
    stylebook_id: int,
) -> str | None:
    from backfield_entities.entities.person.name_mismatch import person_link_is_obvious_mismatch

    canon = session.get(StylebookPersonCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(stylebook_id):
        return VETO_CANONICAL_MISSING
    if (canon.status or "").strip().lower() != "active":
        return VETO_CANONICAL_INACTIVE
    editorial = load_person_editorial_alias_keys(session, canonical_ids=[canonical_id])
    alias_keys = editorial.get(canonical_id, frozenset())
    substrate_name = str(person.name or person.normalized_name or "")
    if person_link_is_obvious_mismatch(
        substrate_name=substrate_name,
        canonical_label=str(canon.label or ""),
        editorial_alias_keys=alias_keys,
    ):
        return VETO_OBVIOUS_NAME_MISMATCH
    return None


def _organization_link_blocked(
    session: Session,
    *,
    organization: SubstrateOrganization,
    canonical_id: str,
    stylebook_id: int,
) -> str | None:
    from backfield_entities.entities.organization.name_mismatch import (
        organization_link_is_obvious_mismatch,
    )

    canon = session.get(StylebookOrganizationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(stylebook_id):
        return VETO_CANONICAL_MISSING
    if (canon.status or "").strip().lower() != "active":
        return VETO_CANONICAL_INACTIVE
    editorial = load_organization_editorial_alias_keys(session, canonical_ids=[canonical_id])
    alias_keys = editorial.get(canonical_id, frozenset())
    substrate_name = str(organization.name or organization.normalized_name or "")
    if organization_link_is_obvious_mismatch(
        substrate_name=substrate_name,
        canonical_label=str(canon.label or ""),
        editorial_alias_keys=alias_keys,
    ):
        return VETO_OBVIOUS_NAME_MISMATCH
    return None


def _without_street_address(components: dict[str, Any] | None) -> dict[str, Any]:
    return {**(components or {}), "address": ""}


def _location_link_blocked(
    session: Session,
    *,
    location: SubstrateLocation,
    canonical_id: str,
    stylebook_id: int,
    entry: dict[str, Any] | None = None,
    existing_link: bool = False,
) -> str | None:
    from backfield_entities.entities.location.link_identity import location_link_is_obvious_mismatch

    canon = session.get(StylebookLocationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(stylebook_id):
        return VETO_CANONICAL_MISSING
    if (canon.status or "").strip().lower() != "active":
        return VETO_CANONICAL_INACTIVE
    geometry_json = canon.geometry_json if isinstance(canon.geometry_json, dict) else None
    if canonical_location_self_consistency_blocked(
        status=canon.status,
        location_type=canon.location_type,
        label=str(canon.label or ""),
        formatted_address=canon.formatted_address,
        country_code=canon.country_code,
        subdivision_code=canon.subdivision_code,
        geometry_type=canon.geometry_type,
        geometry_json=geometry_json,
    ):
        return VETO_CANONICAL_SELF_INCONSISTENT
    if not link_pair_allowed(location.location_type, canon.location_type):
        return VETO_LINK_PAIR_DENIED
    if autolink_container_to_fine_denied(location.location_type, canon.location_type):
        return VETO_LINK_PAIR_DENIED

    comps = place_extract_components_from_entry(location, entry)
    if not substrate_canonical_jurisdiction_compatible(
        components=comps,
        canonical_country_code=canon.country_code,
        canonical_subdivision_code=canon.subdivision_code,
    ):
        return VETO_JURISDICTION_MISMATCH
    trusted_alias_match = location_has_trusted_alias(
        session,
        canonical_id=canonical_id,
        name_or_normalized_name=str(location.normalized_name or location.name or ""),
    )
    corroborated_identity_match = named_location_identity_corroborated(
        substrate_name=str(location.name or ""),
        canonical_label=str(canon.label or ""),
        substrate_formatted_address=location.formatted_address,
        canonical_formatted_address=canon.formatted_address,
        substrate_geometry_json=(
            location.geometry_json if isinstance(location.geometry_json, dict) else None
        ),
        canonical_geometry_json=geometry_json,
    )
    sanity_components = comps
    names_match = named_poi_names_match(
        substrate_location_type=location.location_type,
        canonical_location_type=canon.location_type,
        substrate_name=str(location.name or ""),
        canonical_label=str(canon.label or ""),
    )
    if existing_link and names_match:
        # The venue name already agrees. The article's street number is not expected to appear
        # on a venue canonical whose address came from the geocoder, so do not require it.
        sanity_components = _without_street_address(comps)
    if substrate_canonical_link_blocked_by_content_sanity(
        substrate_location_type=location.location_type,
        location_text=str(location.name or ""),
        components=sanity_components,
        match_label=str(canon.label or ""),
        match_formatted_address=canon.formatted_address,
        match_location_type=canon.location_type,
        match_geometry_type=canon.geometry_type,
        trusted_alias_match=trusted_alias_match,
        corroborated_identity_match=corroborated_identity_match,
    ):
        return VETO_CONTENT_UNCONFIRMED if names_match else VETO_CONTENT_SANITY_BLOCKED

    editorial = load_location_editorial_alias_keys(session, canonical_ids=[canonical_id])
    alias_keys = editorial.get(canonical_id, frozenset())
    if location_link_is_obvious_mismatch(
        substrate_name=str(location.name or ""),
        substrate_normalized_name=str(location.normalized_name or ""),
        substrate_location_type=location.location_type,
        components=comps,
        formatted_address=location.formatted_address,
        geometry_type=location.geometry_type,
        canonical_label=str(canon.label or ""),
        canonical_location_type=canon.location_type,
        editorial_alias_keys=alias_keys,
        corroborated_identity_match=corroborated_identity_match,
    ):
        return VETO_OBVIOUS_NAME_MISMATCH
    return None


def sync_link_commit_blocked(
    session: Session,
    *,
    entity_type: EntityType,
    substrate_row: SubstratePerson | SubstrateOrganization | SubstrateLocation,
    canonical_id: str,
    stylebook_id: int,
    entry: dict[str, Any] | None = None,
    existing_link: bool = False,
) -> str | None:
    """Return a veto code when auto-ingest must not commit this link, else ``None``.

    ``stylebook_id`` is accepted for call-site uniformity; lookups use the canonical id.
    ``existing_link`` marks a re-check of a link ingest already made; only locations use it.
    """
    cid = str(canonical_id or "").strip()
    if not cid:
        return VETO_CANONICAL_MISSING
    if entity_type == "person":
        assert isinstance(substrate_row, SubstratePerson)
        return _person_link_blocked(
            session,
            person=substrate_row,
            canonical_id=cid,
            stylebook_id=stylebook_id,
        )
    if entity_type == "organization":
        assert isinstance(substrate_row, SubstrateOrganization)
        return _organization_link_blocked(
            session,
            organization=substrate_row,
            canonical_id=cid,
            stylebook_id=stylebook_id,
        )
    assert isinstance(substrate_row, SubstrateLocation)
    return _location_link_blocked(
        session,
        location=substrate_row,
        canonical_id=cid,
        stylebook_id=stylebook_id,
        entry=entry,
        existing_link=existing_link,
    )


def _canonical_label(session: Session, entity_type: EntityType, canonical_id: str) -> str | None:
    model: type[
        StylebookPersonCanonical | StylebookOrganizationCanonical | StylebookLocationCanonical
    ]
    if entity_type == "person":
        model = StylebookPersonCanonical
    elif entity_type == "organization":
        model = StylebookOrganizationCanonical
    else:
        model = StylebookLocationCanonical
    canonical = session.get(model, canonical_id)
    return str(canonical.label) if canonical is not None else None


def retain_link_after_veto(
    session: Session,
    *,
    entity_type: EntityType,
    substrate_row: SubstratePerson | SubstrateOrganization | SubstrateLocation,
    canonical_id: str,
    veto_code: str,
) -> bool:
    """Keep an existing link the gate objects to when it is clearly the row's own canonical.

    Returns ``True`` after recording the veto on the row. Clearing such a link would make
    ingest mint a replacement and orphan the old canonical. Returns ``False`` (changing nothing)
    when the link is broken or the names differ, so the caller re-plans a corrupted link.
    """
    if veto_code in _BROKEN_LINK_VETOES:
        return False
    label = _canonical_label(session, entity_type, canonical_id)
    if label is None or match_fold_key(substrate_row.name) != match_fold_key(label):
        return False
    raw = substrate_row.canonical_review_reasons_json
    reasons: list[dict[str, Any]] = []
    if isinstance(raw, list):
        reasons = [dict(r) for r in raw if isinstance(r, dict)]
    elif isinstance(raw, dict):
        reasons = [dict(raw)]
    already_recorded = any(
        r.get("code") == LINK_GATE_VETO_RETAINED_CODE and r.get("veto_code") == veto_code
        for r in reasons
    )
    if not already_recorded:
        reasons.append({"code": LINK_GATE_VETO_RETAINED_CODE, "veto_code": veto_code})
    substrate_row.canonical_review_reasons_json = reasons
    session.add(substrate_row)
    return True


def log_plan_skipped_for_linked_row(
    *,
    entity_type: EntityType,
    row_id: int | None,
    canonical_id: str,
) -> None:
    """Log that a canonical plan was dropped because the row was already linked."""
    logger.warning(
        "Skipping canonical plan for %s id=%s: already linked to canonical %s",
        entity_type,
        row_id,
        canonical_id,
    )


def coerce_blocked_link_plan(
    plan: CanonicalPersistPlan,
    *,
    entity_type: EntityType,
    substrate_row: SubstratePerson | SubstrateOrganization | SubstrateLocation,
    veto_code: str,
) -> CanonicalPersistPlan:
    """Coerce a blocked ``LINK_EXISTING`` plan to ``materialize_new`` or ``defer``.

    A check that could not confirm the match always defers: a plausible match exists, so
    creating would add a duplicate. Contradicting evidence may create when policy allows.
    """
    extra: dict[str, Any] = {
        "code": SYNC_LINK_COMMIT_VETO_CODE,
        "veto_code": veto_code,
        "outcome": "coerced",
        "blocked_canonical_id": plan.existing_canonical_id,
    }
    merged = tuple(list(plan.resolution_reasons) + [extra])
    if veto_code in UNCONFIRMED_SYNC_VETO_CODES:
        return CanonicalPersistPlan(
            decision=CanonicalPersistDecision.DEFER,
            resolution_reasons=merged,
        )
    # Lazy imports avoid circular deps with entity policy modules that call this gate.
    may_materialize = False
    if entity_type == "person":
        from backfield_entities.entities.person.policy import (
            person_may_materialize_canonical_after_recall,
        )

        assert isinstance(substrate_row, SubstratePerson)
        may_materialize = person_may_materialize_canonical_after_recall(substrate_row)
    elif entity_type == "organization":
        from backfield_entities.entities.organization.policy import (
            organization_may_materialize_canonical_after_recall,
        )

        assert isinstance(substrate_row, SubstrateOrganization)
        may_materialize = organization_may_materialize_canonical_after_recall(substrate_row)
    else:
        from backfield_entities.entities.location.policy import (
            substrate_may_materialize_canonical_after_recall,
        )

        assert isinstance(substrate_row, SubstrateLocation)
        may_materialize = substrate_may_materialize_canonical_after_recall(substrate_row)
    if may_materialize:
        return CanonicalPersistPlan(
            decision=CanonicalPersistDecision.MATERIALIZE_NEW,
            resolution_reasons=merged,
        )
    return CanonicalPersistPlan(
        decision=CanonicalPersistDecision.DEFER,
        resolution_reasons=merged,
    )


def gate_or_coerce_link_plan(
    session: Session,
    plan: CanonicalPersistPlan,
    *,
    entity_type: EntityType,
    substrate_row: SubstratePerson | SubstrateOrganization | SubstrateLocation,
    stylebook_id: int,
    entry: dict[str, Any] | None = None,
) -> CanonicalPersistPlan:
    """If ``plan`` is ``LINK_EXISTING`` and blocked, return the coerced plan; else ``plan``."""
    if plan.decision != CanonicalPersistDecision.LINK_EXISTING:
        return plan
    if plan.existing_canonical_id is None:
        return plan
    veto = sync_link_commit_blocked(
        session,
        entity_type=entity_type,
        substrate_row=substrate_row,
        canonical_id=str(plan.existing_canonical_id),
        stylebook_id=stylebook_id,
        entry=entry,
    )
    if veto is None:
        return plan
    return coerce_blocked_link_plan(
        plan,
        entity_type=entity_type,
        substrate_row=substrate_row,
        veto_code=veto,
    )
