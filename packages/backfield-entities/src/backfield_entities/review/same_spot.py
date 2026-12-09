""" "Same spot, different names" pairs added to duplicate-locations by the review run."""

from __future__ import annotations

from backfield_db import StylebookLocationCanonical
from sqlmodel import Session, col, select

from backfield_entities.canonical.link_matrix import link_pair_allowed
from backfield_entities.matching.spatial import PROXIMITY_RADIUS_METERS, isolated_point_pairs
from backfield_entities.quality.check_runs import CleanupCheckItem
from backfield_entities.quality.dismissals import load_dismissed_keys, pair_key_for_ids

SAME_SPOT_CHECK_ID = "duplicate-locations"


def _pairs_already_clustered(items: list[CleanupCheckItem]) -> set[str]:
    return {pair_key for item in items for pair_key in item.pair_keys}


def same_spot_location_items(
    session: Session,
    *,
    stylebook_id: int,
    existing_items: list[CleanupCheckItem],
) -> list[CleanupCheckItem]:
    """Lone point pairs within the proximity radius that the name finder did not group."""
    pairs = isolated_point_pairs(session, stylebook_id=stylebook_id)
    if not pairs:
        return []
    skip = _pairs_already_clustered(existing_items) | load_dismissed_keys(
        session, stylebook_id=stylebook_id, check_id=SAME_SPOT_CHECK_ID
    )
    candidate_ids = sorted({cid for left, right, _m in pairs for cid in (left, right)})
    rows = session.exec(
        select(
            StylebookLocationCanonical.id,
            StylebookLocationCanonical.label,
            StylebookLocationCanonical.location_type,
        ).where(col(StylebookLocationCanonical.id).in_(candidate_ids))
    ).all()
    by_id = {str(cid): (str(label), location_type) for cid, label, location_type in rows}
    items: list[CleanupCheckItem] = []
    for left_id, right_id, meters in pairs:
        pair_key = pair_key_for_ids(left_id, right_id)
        if pair_key in skip or left_id not in by_id or right_id not in by_id:
            continue
        (left_label, left_type), (right_label, right_type) = by_id[left_id], by_id[right_id]
        if not (
            link_pair_allowed(left_type, right_type) and link_pair_allowed(right_type, left_type)
        ):
            continue
        label = f"{left_label} / {right_label}"
        items.append(
            CleanupCheckItem(
                item_kind="cluster",
                item_key=f"same-spot:{pair_key}",
                label=label,
                canonical_ids=sorted([left_id, right_id]),
                pair_keys=[pair_key],
                payload={
                    "same_spot": True,
                    "distance_meters": round(meters, 1),
                    "proximity_radius_meters": PROXIMITY_RADIUS_METERS,
                },
                searchable_text=f"{left_label} {right_label}".lower(),
            )
        )
    return items
