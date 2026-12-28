"""Location canonical + alias persistence gated by canonical policy."""

from __future__ import annotations

from typing import Any

from backfield_db import (
    StylebookLocationAlias,
    StylebookLocationCanonical,
    StylebookLocationMeta,
    SubstrateLocation,
    SubstrateLocationMention,
)
from backfield_events import (
    record_canonical_created,
    record_canonical_deleted,
    record_canonical_evidence_changed,
)
from sqlmodel import Session, col, func, select

from backfield_entities.activity import (
    EVENT_CANONICAL_CREATED,
    EVENT_SUBSTRATE_LINKED,
    log_stylebook_activity_safe,
)
from backfield_entities.canonical.candidate_review import merge_review_recommendation_reasons
from backfield_entities.canonical.jurisdiction import (
    place_extract_components_from_entry,
    stylebook_district_fields_from_components,
    stylebook_jurisdiction_fields_from_components,
)
from backfield_entities.canonical.link import (
    CANONICAL_LINK_LINKED,
    CANONICAL_LINK_PENDING,
    CANONICAL_LINK_WAIVED,
)
from backfield_entities.canonical.link_commit_gate import log_plan_skipped_for_linked_row
from backfield_entities.canonical.plan_types import (
    CanonicalPersistDecision,
    CanonicalPersistPlan,
    unconfirmed_link_canonical_id,
)
from backfield_entities.canonical.slug import (
    allocate_unique_canonical_slug,
    flush_new_canonical_with_slug_retry,
)
from backfield_entities.connections.lifecycle import close_open_connections_for_canonical
from backfield_entities.entities.location.catalog_provenance import (
    is_location_alias_trusted_for_link_checks,
    is_location_catalog_editorial_provenance,
)
from backfield_entities.entities.location.linked_locks import lock_places_linked_to_canonicals
from backfield_entities.entities.location.policy import plan_has_ambiguous_canonical_match
from backfield_entities.entities.location.recall import location_alias_lookup_keys
from backfield_entities.entities.location.types import is_address_like_location_type
from backfield_entities.geo.boundary_lock import hold_linked_outline
from backfield_entities.geo.geometry_bind import assign_geojson_geometry
from backfield_entities.geo.h3_index import apply_h3_fields
from backfield_entities.geo.place_shape import place_shape, row_has_shape
from backfield_entities.text.match_normalize import normalize_match_text


def assert_canonical_link_invariant(location: SubstrateLocation) -> None:
    """Debug invariant: ``linked`` iff FK set; other statuses require null FK."""
    if location.canonical_link_status == CANONICAL_LINK_LINKED:
        if location.stylebook_location_canonical_id is None:
            raise AssertionError(
                "canonical_link_status=linked requires stylebook_location_canonical_id"
            )
    else:
        if location.stylebook_location_canonical_id is not None:
            raise AssertionError(
                f"canonical_link_status={location.canonical_link_status!r} requires null "
                "stylebook_location_canonical_id"
            )


def _normalize_alias_text(text: str) -> str:
    return normalize_match_text(text)


def normalized_alias_variants(normalized_alias: str) -> tuple[str, ...]:
    """Stable variants for recall/exact matching (accent, apostrophe, loose key)."""
    return location_alias_lookup_keys(normalized_alias)


def seed_aliases_for_canonical_label(
    session: Session,
    *,
    canon_id: str,
    label: str,
    provenance: str,
) -> None:
    """Upsert normalized alias variants from a canonical label (import / manual create)."""
    clean = label.strip()
    if not clean:
        return
    for norm in normalized_alias_variants(_normalize_alias_text(clean)):
        upsert_alias_for_canonical_text(
            session,
            canon_id=canon_id,
            alias_text=clean,
            normalized_alias=norm,
            provenance=provenance,
        )


def upsert_alias_for_canonical_text(
    session: Session,
    *,
    canon_id: str,
    alias_text: str,
    normalized_alias: str,
    provenance: str,
) -> None:
    norm = str(normalized_alias)
    existing = session.exec(
        select(StylebookLocationAlias).where(
            StylebookLocationAlias.location_canonical_id == canon_id,
            StylebookLocationAlias.normalized_alias == norm,
        )
    ).first()
    if existing is None:
        session.add(
            StylebookLocationAlias(
                location_canonical_id=canon_id,
                alias_text=str(alias_text),
                normalized_alias=norm,
                provenance=provenance,
                suppressed=False,
            )
        )
    else:
        existing.alias_text = str(alias_text)
        existing_rank = _location_alias_provenance_rank(str(existing.provenance))
        incoming_rank = _location_alias_provenance_rank(provenance)
        if incoming_rank > existing_rank:
            existing.provenance = provenance
        existing.suppressed = False
        session.add(existing)


def _location_alias_provenance_rank(provenance: str | None) -> int:
    """Keep routine ingest refreshes from erasing a reviewed alias decision."""
    if is_location_catalog_editorial_provenance(provenance):
        return 3
    if is_location_alias_trusted_for_link_checks(provenance):
        return 2
    return 1


def _upsert_alias_for_canonical(
    session: Session,
    *,
    canon_id: str,
    location: SubstrateLocation,
    provenance: str,
) -> None:
    for norm in normalized_alias_variants(str(location.normalized_name)):
        upsert_alias_for_canonical_text(
            session,
            canon_id=canon_id,
            alias_text=str(location.name),
            normalized_alias=norm,
            provenance=provenance,
        )


def refresh_aliases_for_linked_location(
    session: Session,
    *,
    stylebook_id: int,
    location: SubstrateLocation,
    provenance: str = "substrate_ingest",
) -> None:
    """Upsert alias for a substrate row that already has ``stylebook_location_canonical_id``."""
    if location.id is None or location.stylebook_location_canonical_id is None:
        return
    canon_id = str(location.stylebook_location_canonical_id)
    canon = session.get(StylebookLocationCanonical, canon_id)
    if canon is None or int(canon.stylebook_id) != int(stylebook_id):
        return
    if provenance == "substrate_ingest":
        # Linked rows can outlive the decision that set their FK; revalidate before
        # refreshing machine aliases so stale links cannot poison future exact recall.
        from backfield_entities.canonical.link_commit_gate import sync_link_commit_blocked

        veto = sync_link_commit_blocked(
            session,
            entity_type="location",
            substrate_row=location,
            canonical_id=canon_id,
            stylebook_id=stylebook_id,
        )
        if veto is not None:
            return
    _upsert_alias_for_canonical(
        session,
        canon_id=canon_id,
        location=location,
        provenance=provenance,
    )


def link_to_existing_canonical(
    session: Session,
    *,
    stylebook_id: int,
    location: SubstrateLocation,
    canonical_id: str,
    provenance: str = "substrate_ingest",
    audit_reasons: list[dict[str, Any]] | None = None,
) -> None:
    """Attach substrate row to an existing canonical and upsert alias."""
    if location.id is None:
        return
    canon = session.get(StylebookLocationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(stylebook_id):
        return
    if provenance == "substrate_ingest":
        # This is the final write boundary; callers may arrive from rules, cache, or LLM.
        from backfield_entities.canonical.link_commit_gate import sync_link_commit_blocked

        veto = sync_link_commit_blocked(
            session,
            entity_type="location",
            substrate_row=location,
            canonical_id=str(canonical_id),
            stylebook_id=stylebook_id,
        )
        if veto is not None:
            return
    location.stylebook_location_canonical_id = str(canon.id)
    location.canonical_link_status = CANONICAL_LINK_LINKED
    location.canonical_review_reasons_json = (
        [dict(r) for r in audit_reasons] if audit_reasons is not None else None
    )
    session.add(location)
    session.flush()
    cid = str(canon.id)
    _upsert_alias_for_canonical(
        session,
        canon_id=cid,
        location=location,
        provenance=provenance,
    )
    record_canonical_evidence_changed(
        session,
        stylebook_id=stylebook_id,
        entity_type="location",
        canonical_id=cid,
        label=str(canon.label),
        change="substrate_linked",
    )


def create_standalone_canonical(
    session: Session,
    *,
    stylebook_id: int,
    label: str,
    location_type: str | None = None,
    formatted_address: str | None = None,
    geometry_json: dict[str, Any] | None = None,
    provenance: str = "stylebook_ui_manual",
) -> StylebookLocationCanonical:
    """Create a Stylebook canonical + primary alias without a ``SubstrateLocation`` row."""
    clean = label.strip()
    if not clean:
        raise ValueError("label is required")
    gj = dict(geometry_json) if isinstance(geometry_json, dict) else None
    lt = (location_type or "").strip().lower() or None
    fa = (formatted_address or "").strip() or None
    def _build_row(slug: str) -> StylebookLocationCanonical:
        row = StylebookLocationCanonical(
            stylebook_id=stylebook_id,
            label=clean,
            slug=slug,
            location_type=lt,
            formatted_address=fa,
            primary_substrate_location_id=None,
            status="active",
            geometry_json=None,
            geometry_type=None,
            geometry=None,
            h3_cell=None,
            h3_resolution=None,
        )
        # Write GeoJSON + PostGIS + H3 together (geo-search/bbox require ``geometry``).
        assign_geojson_geometry(session, row, gj)
        return row

    canon = flush_new_canonical_with_slug_retry(
        session,
        stylebook_id=stylebook_id,
        label=clean,
        allocate_slug=lambda sess, sb_id, lbl: allocate_unique_canonical_slug(
            sess, stylebook_id=sb_id, label=lbl
        ),
        build_row=_build_row,
    )
    cid = str(canon.id)
    seed_aliases_for_canonical_label(
        session, canon_id=cid, label=clean, provenance=provenance
    )
    session.flush()
    record_canonical_created(
        session,
        stylebook_id=stylebook_id,
        entity_type="location",
        canonical_id=cid,
        label=clean,
    )
    return canon


def materialize_new_canonical_and_link(
    session: Session,
    *,
    stylebook_id: int,
    location: SubstrateLocation,
    provenance: str = "substrate_ingest",
    audit_reasons: list[dict[str, Any]] | None = None,
) -> None:
    """Create a new canonical, set FK + ``linked``, upsert alias."""
    if location.id is None:
        return
    source_details = (
        location.source_details_json if isinstance(location.source_details_json, dict) else {}
    )
    if str(location.status or "").strip().lower() in {"failed", "needs_review"} or str(
        source_details.get("places_bucket") or ""
    ).strip().lower() == "needs_review":
        raise ValueError("rejected or review-required geocode cannot materialize a canonical")
    hold_linked_outline(session, location)
    # A linked place gives the record its link. Any other place gives a copy of its own shape.
    linked = location.boundary_id is not None
    gj = None if linked else location.geometry_json
    lt = (location.location_type or "").strip().lower() or None
    fa = (location.formatted_address or "").strip() or None
    comps = place_extract_components_from_entry(location, None)
    jur = stylebook_jurisdiction_fields_from_components(comps)
    dfields = stylebook_district_fields_from_components(comps)
    label = str(location.name)
    # From the shape, not from the saved place: its cell may be older than the current rule.
    h3_cell, h3_resolution = apply_h3_fields(geometry_json=place_shape(session, location))

    def _build_row(slug: str) -> StylebookLocationCanonical:
        return StylebookLocationCanonical(
            stylebook_id=stylebook_id,
            label=label,
            slug=slug,
            location_type=lt,
            formatted_address=fa,
            primary_substrate_location_id=None,
            status="active",
            geometry_json=dict(gj) if isinstance(gj, dict) else gj,
            geometry_type=location.geometry_type,
            geometry=None if linked else location.geometry,
            geometry_kind=location.geometry_kind,
            boundary_id=location.boundary_id,
            country_code=jur["country_code"],
            subdivision_code=jur["subdivision_code"],
            city_name=jur["city_name"],
            district_kind=dfields["district_kind"],
            district_number=dfields["district_number"],
            district_key=dfields["district_key"],
            h3_cell=h3_cell,
            h3_resolution=h3_resolution,
        )

    canon = flush_new_canonical_with_slug_retry(
        session,
        stylebook_id=stylebook_id,
        label=label,
        allocate_slug=lambda sess, sb_id, lbl: allocate_unique_canonical_slug(
            sess, stylebook_id=sb_id, label=lbl
        ),
        build_row=_build_row,
    )
    cid = str(canon.id)
    location.stylebook_location_canonical_id = cid
    location.canonical_link_status = CANONICAL_LINK_LINKED
    location.canonical_review_reasons_json = (
        [dict(r) for r in audit_reasons] if audit_reasons is not None else None
    )
    session.add(location)
    session.flush()
    _upsert_alias_for_canonical(
        session,
        canon_id=cid,
        location=location,
        provenance=provenance,
    )
    record_canonical_created(
        session,
        stylebook_id=stylebook_id,
        entity_type="location",
        canonical_id=cid,
        label=label,
    )


def _resolution_includes_private_place_or_residence(plan: CanonicalPersistPlan) -> bool:
    for r in plan.resolution_reasons:
        if isinstance(r, dict) and str(r.get("code") or "") == "private_place_or_residence":
            return True
    return False


def _adjudication_item_from_plan(plan: CanonicalPersistPlan) -> dict[str, Any] | None:
    for r in plan.resolution_reasons:
        if isinstance(r, dict) and str(r.get("code") or "") == "canonical_adjudication":
            return dict(r)
    return None


def _canonical_suggestion_from_adjudication(
    adj: dict[str, Any],
    *,
    source: str = "canonical_adjudication",
) -> dict[str, Any] | None:
    outcome = str(adj.get("outcome") or "").strip()
    src = str(adj.get("source") or source)
    if outcome == "link_existing":
        cid = adj.get("canonical_id")
        if cid is not None and str(cid).strip():
            return {
                "code": "canonical_suggestion",
                "source": src,
                "suggested_action": "link_existing",
                "stylebook_location_canonical_id": str(cid).strip(),
            }
    if outcome == "no_high_confidence_link":
        return {
            "code": "canonical_suggestion",
            "source": src,
            "suggested_action": "materialize_new",
        }
    return None


def _canonical_suggestion_from_rules_plan(plan: CanonicalPersistPlan) -> dict[str, Any] | None:
    """Structured hint for Stylebook review UI when auto-apply is off."""
    unconfirmed_id = unconfirmed_link_canonical_id(plan)
    if unconfirmed_id is not None:
        return {
            "code": "canonical_suggestion",
            "source": "rules_plan",
            "suggested_action": "link_existing",
            "stylebook_location_canonical_id": unconfirmed_id,
        }
    adj = _adjudication_item_from_plan(plan)
    if adj is not None:
        from_adj = _canonical_suggestion_from_adjudication(adj)
        # The model's answer only becomes the suggestion when the final plan followed it.
        if from_adj is not None and from_adj["suggested_action"] == str(plan.decision):
            return from_adj
    if plan.decision == CanonicalPersistDecision.DEFER and (
        plan_has_ambiguous_canonical_match(plan) and adj is None
    ):
        return None
    if (
        plan.decision == CanonicalPersistDecision.LINK_EXISTING
        and plan.existing_canonical_id is not None
    ):
        return {
            "code": "canonical_suggestion",
            "source": "rules_plan",
            "suggested_action": "link_existing",
            "stylebook_location_canonical_id": str(plan.existing_canonical_id),
        }
    if plan.decision == CanonicalPersistDecision.MATERIALIZE_NEW:
        return {
            "code": "canonical_suggestion",
            "source": "rules_plan",
            "suggested_action": "materialize_new",
        }
    if plan.decision == CanonicalPersistDecision.DEFER:
        return {
            "code": "canonical_suggestion",
            "source": "rules_plan",
            "suggested_action": "defer",
        }
    return None


def apply_canonical_persist_plan_review_only(
    session: Session,
    *,
    stylebook_id: int,
    location: SubstrateLocation,
    plan: CanonicalPersistPlan,
    places_bucket: str,
) -> None:
    """Queue for review: pending, no Stylebook FK, with reasons and optional suggestion."""
    existing_canonical_id = location.stylebook_location_canonical_id
    if existing_canonical_id is not None:
        # Another worker or an earlier entry already linked this row; never overwrite it.
        log_plan_skipped_for_linked_row(
            entity_type="location", row_id=location.id, canonical_id=str(existing_canonical_id)
        )
        return
    _ = places_bucket
    _ = stylebook_id
    reasons: list[dict[str, Any]] = [dict(r) for r in plan.resolution_reasons]
    extra = _canonical_suggestion_from_rules_plan(plan)
    if extra is not None:
        reasons.append(extra)
    location.stylebook_location_canonical_id = None
    location.canonical_link_status = CANONICAL_LINK_PENDING
    location.canonical_review_reasons_json = reasons
    session.add(location)


CANDIDATE_REVIEW_SOURCE = "review_run"


def apply_candidate_review_recommendation(
    session: Session,
    *,
    location: SubstrateLocation,
    plan: CanonicalPersistPlan,
    recommendation_fields: dict[str, Any] | None = None,
) -> bool:
    """Write link/create/defer recommendation onto a pending queue row without linking.

    ``recommendation_fields`` (tier, fingerprint, review run) are added to the suggestion.
    """
    if str(location.canonical_link_status) != CANONICAL_LINK_PENDING:
        return False
    if location.stylebook_location_canonical_id is not None:
        return False
    extra = _canonical_suggestion_from_rules_plan(plan)
    suggestion: dict[str, Any] | None = None
    if extra is not None:
        suggestion = {**dict(extra), "source": CANDIDATE_REVIEW_SOURCE}
        if recommendation_fields:
            suggestion.update(recommendation_fields)
    location.canonical_review_reasons_json = merge_review_recommendation_reasons(
        location.canonical_review_reasons_json,
        plan_reasons=plan.resolution_reasons,
        suggestion=suggestion,
        also_replace_codes=frozenset({"deferred_policy", "geocode_quality_warning"}),
    )
    session.add(location)
    return suggestion is not None or any(
        isinstance(r, dict) and str(r.get("code") or "") == "canonical_suggestion"
        for r in plan.resolution_reasons
    )


def materialization_requires_editorial_review(
    location: SubstrateLocation,
    *,
    places_bucket: str,
) -> bool:
    """True when a create recommendation must not be auto-applied."""
    status = str(location.status or "").strip().lower()
    return (
        places_bucket == "needs_review"
        or status in {"needs_review", "failed"}
        or is_address_like_location_type(location.location_type)
        or not row_has_shape(location)
    )


def apply_canonical_persist_plan(
    session: Session,
    *,
    stylebook_id: int,
    location: SubstrateLocation,
    plan: CanonicalPersistPlan,
    places_bucket: str,
    provenance: str = "substrate_ingest",
    auto_apply_canonicalization: bool = False,
) -> None:
    """Apply policy outcome: defer (pending, no Stylebook rows), link, or materialize."""
    existing_canonical_id = location.stylebook_location_canonical_id
    if existing_canonical_id is not None:
        # Another worker or an earlier entry already linked this row; never overwrite it.
        log_plan_skipped_for_linked_row(
            entity_type="location", row_id=location.id, canonical_id=str(existing_canonical_id)
        )
        return
    reasons = [dict(r) for r in plan.resolution_reasons]
    has_suggestion = any(
        isinstance(r, dict) and str(r.get("code") or "") == "canonical_suggestion" for r in reasons
    )
    extra = _canonical_suggestion_from_rules_plan(plan)
    if extra is not None and not has_suggestion:
        reasons.append(extra)
    if (
        plan.decision == CanonicalPersistDecision.MATERIALIZE_NEW
        and auto_apply_canonicalization
        and materialization_requires_editorial_review(location, places_bucket=places_bucket)
    ):
        apply_canonical_persist_plan_review_only(
            session,
            stylebook_id=stylebook_id,
            location=location,
            plan=plan,
            places_bucket=places_bucket,
        )
        return
    if plan.decision == CanonicalPersistDecision.DEFER:
        if auto_apply_canonicalization and _resolution_includes_private_place_or_residence(plan):
            location.canonical_link_status = CANONICAL_LINK_WAIVED
        else:
            location.canonical_link_status = CANONICAL_LINK_PENDING
        location.canonical_review_reasons_json = reasons
        session.add(location)
        return
    if plan.decision == CanonicalPersistDecision.LINK_EXISTING:
        if plan.existing_canonical_id is None:
            return
        if provenance == "substrate_ingest":
            from backfield_entities.canonical.link_commit_gate import gate_or_coerce_link_plan

            gated = gate_or_coerce_link_plan(
                session,
                plan,
                entity_type="location",
                substrate_row=location,
                stylebook_id=stylebook_id,
            )
            if gated.decision != CanonicalPersistDecision.LINK_EXISTING:
                apply_canonical_persist_plan(
                    session,
                    stylebook_id=stylebook_id,
                    location=location,
                    plan=gated,
                    places_bucket=places_bucket,
                    provenance=provenance,
                    auto_apply_canonicalization=auto_apply_canonicalization,
                )
                return
        link_to_existing_canonical(
            session,
            stylebook_id=stylebook_id,
            location=location,
            canonical_id=str(plan.existing_canonical_id),
            provenance=provenance,
            audit_reasons=reasons,
        )
        log_stylebook_activity_safe(
            session,
            stylebook_id=stylebook_id,
            project_id=int(location.project_id),
            actor_type="system",
            source="ingest_pipeline",
            event_type=EVENT_SUBSTRATE_LINKED,
            entity_type="location",
            entity_id=str(location.id) if location.id is not None else None,
            entity_label=str(location.name),
            related_entity_type="location",
            related_entity_id=str(plan.existing_canonical_id),
            payload_json={"provenance": provenance},
        )
        return
    materialize_new_canonical_and_link(
        session,
        stylebook_id=stylebook_id,
        location=location,
        provenance=provenance,
        audit_reasons=reasons,
    )
    log_stylebook_activity_safe(
        session,
        stylebook_id=stylebook_id,
        project_id=int(location.project_id),
        actor_type="system",
        source="ingest_pipeline",
        event_type=EVENT_CANONICAL_CREATED,
        entity_type="location",
        entity_id=str(location.stylebook_location_canonical_id)
        if location.stylebook_location_canonical_id is not None
        else None,
        entity_label=str(location.name),
        related_entity_type="location",
        related_entity_id=str(location.id) if location.id is not None else None,
        payload_json={"provenance": provenance, "materialized_from_substrate": True},
    )


def _linked_substrate_count_for_location_canonical(
    session: Session,
    *,
    canonical_id: str,
) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(SubstrateLocation)
            .where(col(SubstrateLocation.stylebook_location_canonical_id) == str(canonical_id))
        )
        or 0
    )


def _active_mention_count_for_location_canonical(
    session: Session,
    *,
    canonical_id: str,
) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(SubstrateLocationMention)
            .join(
                SubstrateLocation,
                SubstrateLocation.id == SubstrateLocationMention.location_id,
            )
            .where(
                col(SubstrateLocation.stylebook_location_canonical_id) == str(canonical_id),
                col(SubstrateLocationMention.deleted).is_(False),
            )
        )
        or 0
    )


def location_canonical_has_editorial_catalog_provenance(
    session: Session,
    *,
    canonical_id: str,
) -> bool:
    """True when aliases or meta indicate manual/import catalog intent."""
    alias_rows = session.exec(
        select(StylebookLocationAlias.provenance).where(
            StylebookLocationAlias.location_canonical_id == str(canonical_id),
        )
    ).all()
    if any(is_location_catalog_editorial_provenance(str(p)) for p in alias_rows if p is not None):
        return True
    meta_count = int(
        session.scalar(
            select(func.count())
            .select_from(StylebookLocationMeta)
            .where(
                col(StylebookLocationMeta.stylebook_location_canonical_id) == str(canonical_id)
            )
        )
        or 0
    )
    return meta_count > 0


def maybe_prune_ingest_orphan_location_canonical(
    session: Session,
    *,
    stylebook_id: int,
    canonical_id: str,
    removed_substrate_ingest_alias: bool = False,
) -> bool:
    """Delete ingest-only canonical rows left with no substrates or mentions.

    Manual, CSV, bundle, and review-queue catalog rows are protected via editorial
    alias provenance (``LOCATION_CATALOG_EDITORIAL_PROVENANCES``). Legacy bundle rows
    without aliases are also kept unless an ingest alias was removed in this same
    unlink/dispose step.
    """
    cid = str(canonical_id)
    canon = session.get(StylebookLocationCanonical, cid)
    if canon is None or int(canon.stylebook_id) != int(stylebook_id):
        return False
    if location_canonical_has_editorial_catalog_provenance(session, canonical_id=cid):
        return False
    if _linked_substrate_count_for_location_canonical(session, canonical_id=cid) > 0:
        return False
    if _active_mention_count_for_location_canonical(session, canonical_id=cid) > 0:
        return False

    alias_rows = session.exec(
        select(StylebookLocationAlias).where(StylebookLocationAlias.location_canonical_id == cid)
    ).all()
    if alias_rows:
        if any(
            is_location_catalog_editorial_provenance(str(row.provenance)) for row in alias_rows
        ):
            return False
        _delete_pruned_location_canonical(session, stylebook_id=stylebook_id, canon=canon)
        return True

    if not removed_substrate_ingest_alias:
        return False

    _delete_pruned_location_canonical(session, stylebook_id=stylebook_id, canon=canon)
    return True


def _delete_pruned_location_canonical(
    session: Session,
    *,
    stylebook_id: int,
    canon: StylebookLocationCanonical,
) -> None:
    record_canonical_deleted(
        session,
        stylebook_id=stylebook_id,
        entity_type="location",
        canonical_id=str(canon.id),
        label=str(canon.label),
    )
    close_open_connections_for_canonical(
        session,
        entity_type="location",
        canonical_id=str(canon.id),
    )
    # Lock order: linked saved places first, then the canonical DELETE (see linked_locks).
    lock_places_linked_to_canonicals(session, [str(canon.id)])
    session.delete(canon)
