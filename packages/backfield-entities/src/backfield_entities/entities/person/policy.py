"""Person canonical persist policy: tier-1 identity, recall defer, materialize."""

from __future__ import annotations

from typing import Any

from backfield_db import StylebookPersonCanonical, SubstratePerson
from sqlmodel import Session, col, select

from backfield_entities.canonical.plan_types import (
    CanonicalPersistDecision,
    CanonicalPersistPlan,
    other_name_defer_plan,
)
from backfield_entities.entities.person.recall import (
    PERSON_RECALL_DEFAULT_LIMIT,
    canonical_ids_from_person_name_keys,
    person_canonical_ids_for_other_names,
    person_match_shortlist,
    person_other_names,
    retrieve_person_canonical_candidates,
)
from backfield_entities.entities.person.review import (
    REASON_NOT_A_PERSON,
    REASON_PSEUDONYM,
    REVIEW_HANDLING_AUTO_DEFER,
    default_review_message,
    looks_like_non_person_entity,
    person_name_is_descriptive_pseudonym,
    person_review_blocks_auto_materialize,
    person_review_reason_code_from_source,
    person_review_recommends_defer_only,
    person_source_details,
    review_context_from_source_details,
    review_reason_dict,
)
from backfield_entities.entities.person.types import (
    normalize_person_text,
    person_match_key,
    person_names_match,
)

AMBIGUOUS_PERSON_CANONICAL_MATCH = "ambiguous_person_canonical_match"


def find_existing_person_canonical_id_by_alias(
    session: Session,
    *,
    stylebook_id: int,
    normalized_name: str,
) -> str | None:
    """Return canonical id when a non-suppressed alias matches ``normalized_name``."""
    if not str(normalized_name).strip():
        return None
    matches = canonical_ids_from_person_name_keys(
        session,
        stylebook_id=stylebook_id,
        name_or_norm=normalized_name,
        trusted_alias_only=True,
    )
    if not matches:
        return None
    return matches[0]


def person_name_matches_canonical(
    person: SubstratePerson,
    canon: StylebookPersonCanonical,
) -> bool:
    person_name = str(person.normalized_name or person.name or "")
    if not person_match_key(person_name):
        return False
    return person_names_match(person_name, str(canon.label))


def person_affiliation_matches_canonical(
    person: SubstratePerson,
    canon: StylebookPersonCanonical,
) -> bool:
    return normalize_person_text(canon.affiliation) == normalize_person_text(person.affiliation)


def person_strong_identity_matches_canonical(
    person: SubstratePerson,
    canon: StylebookPersonCanonical,
) -> bool:
    """Tier-1 auto-link: exact normalized name (or label) + affiliation (title ignored)."""
    return person_name_matches_canonical(person, canon) and person_affiliation_matches_canonical(
        person, canon
    )


def person_title_affiliation_match(
    person: SubstratePerson,
    canon: StylebookPersonCanonical,
) -> bool:
    return normalize_person_text(canon.title) == normalize_person_text(
        person.title
    ) and normalize_person_text(canon.affiliation) == normalize_person_text(person.affiliation)


def person_identity_matches_canonical(
    person: SubstratePerson,
    canon: StylebookPersonCanonical,
) -> bool:
    """Full identity including title (used where stricter matching is required)."""
    if not person_name_matches_canonical(person, canon):
        return False
    return person_title_affiliation_match(person, canon)


def find_existing_person_canonical_id_by_strong_identity(
    session: Session,
    *,
    stylebook_id: int,
    person: SubstratePerson,
) -> str | None:
    """Single canonical match on name + affiliation within a Stylebook."""
    matches = strong_identity_person_canonical_ids(
        session, stylebook_id=stylebook_id, person=person
    )
    if len(matches) == 1:
        return matches[0]
    return None


def strong_identity_person_canonical_ids(
    session: Session,
    *,
    stylebook_id: int,
    person: SubstratePerson,
) -> list[str]:
    """Active canonical ids that match name (or a trusted alias) and affiliation."""
    return _strong_identity_canonical_ids(session, stylebook_id=stylebook_id, person=person)


def _strong_identity_canonical_ids(
    session: Session,
    *,
    stylebook_id: int,
    person: SubstratePerson,
) -> list[str]:
    norm = normalize_person_text(person.normalized_name or person.name)
    if not norm:
        return []
    matches: list[str] = []
    seen: set[str] = set()

    # Trusted exact-alias hits already prove name identity (docs: name or alias).
    # Only affiliation must still match; label equality is not required.
    for cid in canonical_ids_from_person_name_keys(
        session,
        stylebook_id=stylebook_id,
        name_or_norm=str(person.normalized_name or person.name),
        trusted_alias_only=True,
    ):
        canon = session.get(StylebookPersonCanonical, cid)
        if canon is None or canon.id is None or canon.status != "active":
            continue
        if person_affiliation_matches_canonical(person, canon):
            if cid not in seen:
                seen.add(cid)
                matches.append(cid)

    # Same rule as ``person_strong_identity_matches_canonical`` (name + affiliation), with
    # name candidates drawn from the shared matcher instead of scanning every canonical.
    person_name = str(person.normalized_name or person.name or "")
    if not person_match_key(person_name):
        return matches
    shortlist = person_match_shortlist(
        session,
        stylebook_id=stylebook_id,
        person=person,
        limit=PERSON_RECALL_DEFAULT_LIMIT,
    )
    strong_ids = [entry.canonical_id for entry in shortlist.entries if entry.strong]
    if not strong_ids:
        return matches
    rows = session.exec(
        select(StylebookPersonCanonical).where(col(StylebookPersonCanonical.id).in_(strong_ids))
    ).all()
    by_id = {str(row.id): row for row in rows if row.id is not None}
    for cid in strong_ids:
        canon = by_id.get(cid)
        if canon is None or cid in seen:
            continue
        if person_strong_identity_matches_canonical(person, canon):
            seen.add(cid)
            matches.append(cid)
    return matches


def rank_person_canonical_recall_matches(
    session: Session,
    *,
    stylebook_id: int,
    person: SubstratePerson,
    limit: int = PERSON_RECALL_DEFAULT_LIMIT,
) -> list[tuple[str, str]]:
    """Ranked ``(canonical_id, label)`` for UI suggestions (delegates to recall module)."""
    return retrieve_person_canonical_candidates(
        session,
        stylebook_id=stylebook_id,
        person=person,
        limit=limit,
    )


def _pick_link_canonical_id(
    session: Session,
    *,
    stylebook_id: int,
    person: SubstratePerson,
    candidate_ids: list[str] | None = None,
) -> str | None:
    """Best ranked canonical id for a link suggestion, optionally limited to candidates."""
    allowed = set(candidate_ids) if candidate_ids else None
    ranked = rank_person_canonical_recall_matches(
        session,
        stylebook_id=stylebook_id,
        person=person,
        limit=PERSON_RECALL_DEFAULT_LIMIT,
    )
    for cid, _label in ranked:
        if allowed is not None and cid not in allowed:
            continue
        return cid
    if allowed and candidate_ids:
        return candidate_ids[0]
    return None


def _defer_review_reason_for_person(
    person: SubstratePerson,
    *,
    code: str | None,
    message: str | None,
) -> tuple[str | None, str | None]:
    name = str(person.name or person.normalized_name or "").strip()
    if name and person_name_is_descriptive_pseudonym(
        person_name=name,
        reason_code=code,
        source_details=person_source_details(person),
    ):
        return REASON_PSEUDONYM, message or default_review_message(REASON_PSEUDONYM)
    return code, message


def _defer_plan_for_non_person_entity(person: SubstratePerson) -> CanonicalPersistPlan | None:
    """Catch mis-tagged institutions/laws/media already in the queue without review flags."""
    person_name = str(person.name or person.normalized_name or "").strip()
    if not person_name or not looks_like_non_person_entity(
        person_name,
        title=person.title,
        affiliation=person.affiliation,
    ):
        return None
    return CanonicalPersistPlan(
        decision=CanonicalPersistDecision.DEFER,
        resolution_reasons=(
            review_reason_dict(
                code=REASON_NOT_A_PERSON,
                message=default_review_message(REASON_NOT_A_PERSON),
            ),
        ),
    )


def _defer_plan_for_review_only_cases(person: SubstratePerson) -> CanonicalPersistPlan | None:
    """Defer without recall/adjudication (pseudonym, first-name-only, child, animal)."""
    details = person_source_details(person)
    handling, code, message = review_context_from_source_details(details)
    person_name = str(person.name or person.normalized_name or "")
    if handling not in (REVIEW_HANDLING_AUTO_DEFER,) and not person_review_recommends_defer_only(
        reason_code=code,
        source_details=details,
        person_name=person_name,
    ):
        return None
    code, message = _defer_review_reason_for_person(person, code=code, message=message)
    if not code:
        return None
    msg = message or default_review_message(code)
    return CanonicalPersistPlan(
        decision=CanonicalPersistDecision.DEFER,
        resolution_reasons=(review_reason_dict(code=code, message=msg),),
    )


def _defer_plan_blocking_auto_materialize(
    person: SubstratePerson,
    *,
    extra_reasons: tuple[dict[str, Any], ...] = (),
) -> CanonicalPersistPlan:
    """Pending queue row that must not auto-materialize but may suggest create."""
    details = person_source_details(person)
    _handling, code, message = review_context_from_source_details(details)
    reasons: list[dict[str, Any]] = list(extra_reasons)
    if code:
        reasons.append(
            review_reason_dict(code=code, message=message or default_review_message(code))
        )
    reasons.append(
        {
            "code": "canonical_suggestion",
            "source": "rules_plan",
            "suggested_action": "materialize_new",
        }
    )
    return CanonicalPersistPlan(
        decision=CanonicalPersistDecision.DEFER,
        resolution_reasons=tuple(reasons),
    )


def _ambiguous_person_defer_plan(
    *,
    recall: list[tuple[str, str]],
    best_canonical_id: str | None = None,
) -> CanonicalPersistPlan:
    recall_ids = [cid for cid, _ in recall[:PERSON_RECALL_DEFAULT_LIMIT]]
    reason: dict[str, Any] = {
        "code": AMBIGUOUS_PERSON_CANONICAL_MATCH,
        "recall_canonical_ids": recall_ids,
    }
    if best_canonical_id is not None:
        reason["best_canonical_id"] = str(best_canonical_id)
    return CanonicalPersistPlan(
        decision=CanonicalPersistDecision.DEFER,
        resolution_reasons=(reason,),
    )


def plan_has_ambiguous_person_canonical_match(plan: CanonicalPersistPlan) -> bool:
    for r in plan.resolution_reasons:
        if isinstance(r, dict) and str(r.get("code") or "") == AMBIGUOUS_PERSON_CANONICAL_MATCH:
            return True
    return False


def plan_requires_llm_person_canonical_adjudication(
    plan: CanonicalPersistPlan,
    person: SubstratePerson,
) -> bool:
    _ = person
    return plan_has_ambiguous_person_canonical_match(plan)


def person_may_materialize_canonical_after_recall(person: SubstratePerson) -> bool:
    """True when ``MATERIALIZE_NEW`` is allowed after LLM declines linking recalled canonicals.

    Blocked for PersonExtract review routes that require human confirmation before creating
    a canonical (stage names, inferred surnames, first-name-only, child, animal, not-a-person).
    """
    details = person_source_details(person)
    code = person_review_reason_code_from_source(details)
    person_name = str(person.name or person.normalized_name or "")
    if looks_like_non_person_entity(
        person_name,
        title=person.title,
        affiliation=person.affiliation,
    ):
        return False
    if person_review_blocks_auto_materialize(
        reason_code=code,
        source_details=details,
        person_name=person_name,
    ):
        return False
    if not normalize_person_text(person.normalized_name or person.name):
        return False
    return True


def _person_review_reasons(person: SubstratePerson) -> tuple[dict[str, Any], ...]:
    _handling, code, message = review_context_from_source_details(person_source_details(person))
    if not code:
        return ()
    return (review_reason_dict(code=code, message=message or default_review_message(code)),)


def _other_name_suggestion(
    person: SubstratePerson,
    canonical_ids: list[str],
    *,
    leading_reasons: tuple[dict[str, Any], ...],
) -> CanonicalPersistPlan:
    return other_name_defer_plan(
        other_names=person_other_names(person),
        canonical_ids=canonical_ids,
        kind="person",
        leading_reasons=leading_reasons,
    )


def decide_person_canonical_persist_plan(
    session: Session,
    *,
    stylebook_id: int,
    person: SubstratePerson,
    people_bucket: str = "ready",
    auto_apply_canonicalization: bool = False,
) -> CanonicalPersistPlan:
    """Decide link, materialize, or defer for a substrate person row.

    Tier-1 auto-link uses exact normalized name + affiliation only (title is soft in recall/LLM).
    Substrate dedupe fingerprints may still include title; tier-1 criteria are narrower.
    """
    _ = people_bucket
    _ = auto_apply_canonicalization
    review_plan = _defer_plan_for_review_only_cases(person)
    if review_plan is not None:
        handling, _code, _message = review_context_from_source_details(
            person_source_details(person)
        )
        if handling == REVIEW_HANDLING_AUTO_DEFER:
            return review_plan
        other_ids = person_canonical_ids_for_other_names(
            session, stylebook_id=stylebook_id, person=person
        )
        if other_ids:
            return _other_name_suggestion(
                person, other_ids, leading_reasons=review_plan.resolution_reasons
            )
        return review_plan
    non_person_plan = _defer_plan_for_non_person_entity(person)
    if non_person_plan is not None:
        return non_person_plan

    details = person_source_details(person)
    review_code = person_review_reason_code_from_source(details)
    person_name = str(person.name or person.normalized_name or "")
    strong_matches = _strong_identity_canonical_ids(
        session, stylebook_id=stylebook_id, person=person
    )
    if len(strong_matches) == 1:
        from backfield_entities.canonical.link_commit_gate import gate_or_coerce_link_plan

        cid = strong_matches[0]
        return gate_or_coerce_link_plan(
            session,
            CanonicalPersistPlan(
                decision=CanonicalPersistDecision.LINK_EXISTING,
                existing_canonical_id=cid,
                resolution_reasons=(
                    {
                        "code": "linked_exact_identity",
                        "canonical_id": cid,
                        "match_basis": "name_and_affiliation",
                    },
                ),
            ),
            entity_type="person",
            substrate_row=person,
            stylebook_id=stylebook_id,
        )
    if len(strong_matches) > 1:
        recall = [(cid, "") for cid in strong_matches]
        return _ambiguous_person_defer_plan(recall=recall, best_canonical_id=strong_matches[0])

    shortlist = person_match_shortlist(
        session,
        stylebook_id=stylebook_id,
        person=person,
        limit=PERSON_RECALL_DEFAULT_LIMIT,
    )
    recall = shortlist.as_pairs()
    if all(entry.channels == ["article_alias"] for entry in shortlist.entries) and recall:
        return _other_name_suggestion(
            person,
            [cid for cid, _label in recall],
            leading_reasons=_person_review_reasons(person),
        )
    if not recall:
        if person_review_blocks_auto_materialize(
            reason_code=review_code,
            source_details=details,
            person_name=person_name,
        ):
            return _defer_plan_blocking_auto_materialize(person)
        return CanonicalPersistPlan(
            decision=CanonicalPersistDecision.MATERIALIZE_NEW,
            resolution_reasons=({"code": "materialized_new_canonical"},),
        )

    return _ambiguous_person_defer_plan(recall=recall, best_canonical_id=recall[0][0])
