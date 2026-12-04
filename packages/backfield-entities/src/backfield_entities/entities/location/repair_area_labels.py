"""Repair neighborhood and region locations that were saved with a city-level name.

An older display-label step sometimes shortened ``South Chicago, Chicago, IL`` to ``Chicago, IL``
for ``neighborhood`` and ``region_city`` rows. The row name then decided which canonical the row
joined, so many different areas piled onto one ``Chicago, IL`` canonical. This module renames
those rows and moves each to the canonical that matches its real name.

Row identity (``external_id`` and ``identity_fingerprint``) is left as it was: it is only used to
find the row again on a later ingest, and changing it here would have to mirror worker logic.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from backfield_db import StylebookLocationCanonical, SubstrateLocation
from sqlmodel import Session, col, func, select

from backfield_entities.canonical.jurisdiction import place_extract_components_from_entry
from backfield_entities.canonical.link import CANONICAL_LINK_LINKED
from backfield_entities.entities.location.persist import (
    link_to_existing_canonical,
    materialize_new_canonical_and_link,
    maybe_prune_ingest_orphan_location_canonical,
)
from backfield_entities.text.match_normalize import match_fold_key

AREA_LOCATION_TYPES: tuple[str, ...] = ("neighborhood", "region_city")
REPAIR_PROVENANCE = "area_label_repair"

RepairAction = Literal[
    "rename_only",
    "move_to_stylebook_match",
    "move_to_matching_label",
    "create_canonical",
    "skip_missing_canonical",
    "skip_needs_review",
]


@dataclass(frozen=True)
class AreaLabelRepair:
    """One mislabeled row and what the repair does (or did) with it."""

    location_id: int
    old_name: str
    new_name: str
    action: RepairAction
    old_canonical_id: str | None
    new_canonical_id: str | None = None


@dataclass
class AreaLabelRepairResult:
    repairs: list[AreaLabelRepair] = field(default_factory=list)
    pruned_canonical_count: int = 0

    def action_counts(self) -> dict[str, int]:
        return dict(Counter(repair.action for repair in self.repairs))


def area_label_from_components(
    location: SubstrateLocation,
    *,
    components: dict[str, object],
) -> str | None:
    """Return ``Area, City, ST`` when ``location`` is a city-level name for a named area."""
    area = str(components.get("neighborhood") or "").strip()
    city = str(components.get("city") or "").strip()
    state = components.get("state")
    abbr = str(state.get("abbr") or "").strip() if isinstance(state, dict) else ""
    if not (area and city and abbr):
        return None
    name_head = str(location.name or "").split(",")[0].strip()
    # Only rows whose name stopped at the city are mislabeled.
    if match_fold_key(name_head) != match_fold_key(city):
        return None
    if match_fold_key(area) == match_fold_key(city):
        return None
    return f"{area}, {city}, {abbr.upper()}"


def _stylebook_resolved_canonical(
    session: Session, location: SubstrateLocation, *, stylebook_id: int, new_name: str
) -> StylebookLocationCanonical | None:
    """The canonical the geocoder already matched this area to, when it is the same area."""
    external_id = str(location.external_id or "")
    if not external_id.startswith("stylebook:"):
        return None
    canonical = session.get(StylebookLocationCanonical, external_id.split(":")[1])
    if canonical is None or canonical.status != "active":
        return None
    if int(canonical.stylebook_id) != stylebook_id:
        return None
    area_head = new_name.split(",")[0]
    if match_fold_key(str(canonical.label).split(",")[0]) != match_fold_key(area_head):
        return None
    return canonical


def _canonicals_with_label(
    session: Session, *, stylebook_id: int, label: str
) -> list[StylebookLocationCanonical]:
    return list(
        session.exec(
            select(StylebookLocationCanonical).where(
                col(StylebookLocationCanonical.stylebook_id) == stylebook_id,
                col(StylebookLocationCanonical.status) == "active",
                func.lower(col(StylebookLocationCanonical.label)) == label.lower(),
            )
        ).all()
    )


def _busiest_canonical(
    session: Session, candidates: list[StylebookLocationCanonical]
) -> StylebookLocationCanonical | None:
    """Pick the canonical with the most rows (oldest on a tie) when duplicates share a label.

    Duplicates are for the duplicate-locations cleanup to merge; moving a row to any of them is
    better than leaving it on the city canonical.
    """
    if not candidates:
        return None

    def sort_key(canonical: StylebookLocationCanonical) -> tuple[int, str]:
        row_count = session.scalar(
            select(func.count())
            .select_from(SubstrateLocation)
            .where(col(SubstrateLocation.stylebook_location_canonical_id) == str(canonical.id))
        )
        return (-int(row_count or 0), str(canonical.created_at))

    return min(candidates, key=sort_key)


def _rename_row(location: SubstrateLocation, new_name: str) -> None:
    location.name = new_name
    location.normalized_name = new_name.strip().lower()


def _is_review_required(location: SubstrateLocation) -> bool:
    details = location.source_details_json if isinstance(location.source_details_json, dict) else {}
    bucket = str(details.get("places_bucket") or "").strip().lower()
    return str(location.status or "").strip().lower() in {"failed", "needs_review"} or (
        bucket == "needs_review"
    )


def _repair_one_row(
    session: Session,
    location: SubstrateLocation,
    new_name: str,
    *,
    trust_stylebook_match: bool = True,
) -> AreaLabelRepair:
    old_name = str(location.name)
    old_canonical_id = location.stylebook_location_canonical_id
    base = {
        "location_id": int(location.id or 0),
        "old_name": old_name,
        "old_canonical_id": old_canonical_id,
    }
    if location.canonical_link_status != CANONICAL_LINK_LINKED or old_canonical_id is None:
        _rename_row(location, new_name)
        session.add(location)
        return AreaLabelRepair(new_name=new_name, action="rename_only", **base)

    old_canonical = session.get(StylebookLocationCanonical, old_canonical_id)
    if old_canonical is None:
        return AreaLabelRepair(new_name=new_name, action="skip_missing_canonical", **base)
    stylebook_id = int(old_canonical.stylebook_id)

    target = (
        _stylebook_resolved_canonical(
            session, location, stylebook_id=stylebook_id, new_name=new_name
        )
        if trust_stylebook_match
        else None
    )
    action: RepairAction = "move_to_stylebook_match"
    if target is None:
        same_label = _canonicals_with_label(session, stylebook_id=stylebook_id, label=new_name)
        target = _busiest_canonical(session, same_label)
        action = "move_to_matching_label"

    if target is not None:
        _rename_row(location, str(target.label))
        link_to_existing_canonical(
            session,
            stylebook_id=stylebook_id,
            location=location,
            canonical_id=str(target.id),
            provenance=REPAIR_PROVENANCE,
        )
        new_canonical_id = str(target.id)
    else:
        if _is_review_required(location):
            # A new canonical cannot be made from a rejected geocode; leave it for a person.
            return AreaLabelRepair(new_name=new_name, action="skip_needs_review", **base)
        _rename_row(location, new_name)
        materialize_new_canonical_and_link(
            session,
            stylebook_id=stylebook_id,
            location=location,
            provenance=REPAIR_PROVENANCE,
        )
        action = "create_canonical"
        new_canonical_id = location.stylebook_location_canonical_id
    return AreaLabelRepair(
        new_name=str(location.name),
        action=action,
        new_canonical_id=new_canonical_id,
        **base,
    )


def _mislabeled_area_rows(
    session: Session, *, project_id: int | None
) -> list[tuple[SubstrateLocation, str]]:
    query = select(SubstrateLocation).where(
        col(SubstrateLocation.location_type).in_(AREA_LOCATION_TYPES)
    )
    if project_id is not None:
        query = query.where(col(SubstrateLocation.project_id) == project_id)
    rows: list[tuple[SubstrateLocation, str]] = []
    for location in session.exec(query.order_by(col(SubstrateLocation.id))).all():
        components = place_extract_components_from_entry(location, None)
        new_name = area_label_from_components(location, components=components)
        if new_name is not None:
            rows.append((location, new_name))
    return rows


def _unused_city_level_area_canonicals(
    session: Session, city_level_labels: set[tuple[int, str]]
) -> set[tuple[int, str]]:
    """Area canonicals with a city-level label that no row uses any more (earlier leftovers)."""
    found: set[tuple[int, str]] = set()
    for stylebook_id, label in city_level_labels:
        for canonical in session.exec(
            select(StylebookLocationCanonical).where(
                col(StylebookLocationCanonical.stylebook_id) == stylebook_id,
                col(StylebookLocationCanonical.label) == label,
                col(StylebookLocationCanonical.location_type).in_(AREA_LOCATION_TYPES),
            )
        ).all():
            found.add((stylebook_id, str(canonical.id)))
    return found


def apply_row_renames(
    session: Session,
    renames: list[tuple[SubstrateLocation, str]],
    *,
    dry_run: bool,
    trust_stylebook_match: bool = True,
    sweep_city_level_area_canonicals: bool = False,
) -> AreaLabelRepairResult:
    """Rename each row and move it to the canonical for its new name.

    Dry runs make the same decisions and then roll the changes back, so the report matches what
    an applied run does. The caller commits an applied run.
    """
    result = AreaLabelRepairResult()
    emptied_canonicals: set[tuple[int, str]] = set()
    city_level_labels: set[tuple[int, str]] = set()
    savepoint = session.begin_nested()
    try:
        for location, new_name in renames:
            repair = _repair_one_row(
                session, location, new_name, trust_stylebook_match=trust_stylebook_match
            )
            result.repairs.append(repair)
            if repair.old_canonical_id and repair.new_canonical_id != repair.old_canonical_id:
                old = session.get(StylebookLocationCanonical, repair.old_canonical_id)
                if old is not None and repair.action in {
                    "move_to_stylebook_match",
                    "move_to_matching_label",
                    "create_canonical",
                }:
                    emptied_canonicals.add((int(old.stylebook_id), repair.old_canonical_id))
                    city_level_labels.add((int(old.stylebook_id), str(old.label)))
        session.flush()
        if sweep_city_level_area_canonicals:
            emptied_canonicals |= _unused_city_level_area_canonicals(session, city_level_labels)
        for stylebook_id, canonical_id in sorted(emptied_canonicals):
            if maybe_prune_ingest_orphan_location_canonical(
                session, stylebook_id=stylebook_id, canonical_id=canonical_id
            ):
                result.pruned_canonical_count += 1
    except Exception:
        savepoint.rollback()
        raise
    if dry_run:
        savepoint.rollback()
    else:
        savepoint.commit()
    return result


def repair_area_location_labels(
    session: Session,
    *,
    project_id: int | None = None,
    dry_run: bool = True,
) -> AreaLabelRepairResult:
    """Rename mislabeled area rows and move them to the canonical for their real name."""
    return apply_row_renames(
        session,
        _mislabeled_area_rows(session, project_id=project_id),
        dry_run=dry_run,
        sweep_city_level_area_canonicals=True,
    )
