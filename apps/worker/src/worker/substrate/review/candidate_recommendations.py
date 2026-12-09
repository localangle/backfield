"""Candidate recommendations for the Stylebook review run (re-plan plus model adjudication).

Work is split into ``prepare`` (re-plan, build the model question) and ``apply`` (resolve the
answer, write the recommendation) so the run can batch model questions between the two.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal

from backfield_db import (
    SubstrateArticle,
    SubstrateLocation,
    SubstrateOrganization,
    SubstratePerson,
    SubstratePersonMention,
    SubstratePersonMentionOccurrence,
)
from backfield_entities.canonical.link import CANONICAL_LINK_PENDING
from backfield_entities.canonical.plan_types import (
    CanonicalPersistDecision,
    CanonicalPersistPlan,
    unconfirmed_link_canonical_id,
)
from backfield_entities.entities.location.persist import (
    apply_candidate_review_recommendation as apply_location_candidate_review,
)
from backfield_entities.entities.location.policy import (
    decide_location_canonical_persist_plan,
    plan_requires_llm_canonical_adjudication,
)
from backfield_entities.entities.organization.persist import (
    apply_candidate_review_recommendation as apply_organization_candidate_review,
)
from backfield_entities.entities.organization.policy import (
    decide_organization_canonical_persist_plan,
    plan_requires_llm_organization_canonical_adjudication,
)
from backfield_entities.entities.organization.review import (
    organization_review_recommends_defer_only,
    parse_organization_boundary_from_review_reasons,
    plan_with_boundary_defer_override,
)
from backfield_entities.entities.person.persist import (
    apply_candidate_review_recommendation as apply_person_candidate_review,
)
from backfield_entities.entities.person.policy import (
    decide_person_canonical_persist_plan,
    plan_requires_llm_person_canonical_adjudication,
)
from backfield_entities.review.recommendation import (
    Recommendation,
    RecommendationTier,
    assign_tier,
    candidate_recommendation_from_reasons,
)
from sqlalchemy import false
from sqlmodel import Session, col, select

from worker.substrate.canonical.adjudication import (
    prepare_location_adjudication,
    resolve_location_adjudication_plan,
)
from worker.substrate.canonical.parallel_llm import commit_session_before_session_free_llm
from worker.substrate.entities.organization.adjudication import (
    prepare_organization_adjudication,
    resolve_organization_adjudication_plan,
)
from worker.substrate.entities.person.adjudication import (
    prepare_person_adjudication,
    resolve_person_adjudication_plan,
)
from worker.substrate.review.batched_adjudication import AdjudicationPrepared

CandidateEntityType = Literal["person", "organization", "location"]
CandidateRow = SubstratePerson | SubstrateOrganization | SubstrateLocation

CANDIDATE_QUESTION_VERSION = "candidate-question-v9"

_ROW_MODELS: dict[CandidateEntityType, type[CandidateRow]] = {
    "person": SubstratePerson,
    "organization": SubstrateOrganization,
    "location": SubstrateLocation,
}


@dataclass(frozen=True)
class CandidateReviewPrepared:
    entity_type: CandidateEntityType
    candidate_id: int
    plan: CanonicalPersistPlan
    adjudication: AdjudicationPrepared | None
    fingerprint: str
    """Same value means the same question: name, type, rules outcome, and candidate ids."""
    question_canonical_ids: tuple[str, ...]
    prior: Recommendation | None


def _linked_canonical_id(row: CandidateRow) -> str | None:
    if isinstance(row, SubstratePerson):
        return row.stylebook_person_canonical_id
    if isinstance(row, SubstrateOrganization):
        return row.stylebook_organization_canonical_id
    return row.stylebook_location_canonical_id


def _row_type(row: CandidateRow) -> str | None:
    if isinstance(row, SubstratePerson):
        return row.person_type
    if isinstance(row, SubstrateOrganization):
        return row.organization_type
    return row.location_type


def _pending_open(row: CandidateRow | None) -> bool:
    return (
        row is not None
        and _linked_canonical_id(row) is None
        and str(row.canonical_link_status) == CANONICAL_LINK_PENDING
    )


def candidate_question_fingerprint(
    *,
    entity_type: CandidateEntityType,
    normalized_name: str,
    candidate_type: str | None,
    plan: CanonicalPersistPlan,
    question_canonical_ids: tuple[str, ...],
) -> str:
    """Stable key for one candidate question; identical pendings share it (and one answer)."""
    payload = json.dumps(
        {
            "version": CANDIDATE_QUESTION_VERSION,
            "entity_type": entity_type,
            "name": normalized_name.strip().casefold(),
            "type": (candidate_type or "").strip().casefold(),
            "decision": str(plan.decision),
            "target": plan.existing_canonical_id,
            "suggested": unconfirmed_link_canonical_id(plan),
            "candidates": sorted(set(question_canonical_ids)),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _article_context_for_person(
    session: Session,
    *,
    person_id: int,
    project_id: int,
) -> tuple[str | None, list[str]]:
    pair = session.exec(
        select(SubstratePersonMention, SubstrateArticle)
        .join(SubstrateArticle, SubstrateArticle.id == SubstratePersonMention.article_id)
        .where(
            SubstratePersonMention.person_id == person_id,
            SubstratePersonMention.deleted == false(),
            SubstrateArticle.project_id == project_id,
            SubstrateArticle.deleted == false(),
        )
        .order_by(col(SubstratePersonMention.updated_at).desc())
        .limit(1)
    ).first()
    if pair is None:
        return None, []
    mention, article = pair
    article_text = (article.text or "").strip() or None
    mention_texts: list[str] = []
    if mention.id is not None:
        occ = session.exec(
            select(SubstratePersonMentionOccurrence)
            .where(SubstratePersonMentionOccurrence.person_mention_id == int(mention.id))
            .order_by(col(SubstratePersonMentionOccurrence.id))
            .limit(1)
        ).first()
        if occ is not None:
            txt = (occ.quote_text or occ.mention_text or "").strip()
            if txt:
                mention_texts.append(txt)
    if not mention_texts:
        person = session.get(SubstratePerson, person_id)
        if person is not None and person.name:
            mention_texts.append(str(person.name).strip())
    return article_text, mention_texts


def _plan_person(
    session: Session,
    *,
    stylebook_id: int,
    person: SubstratePerson,
    model: str,
    model_config_id: str | None,
) -> tuple[CanonicalPersistPlan, AdjudicationPrepared | None]:
    plan = decide_person_canonical_persist_plan(session, stylebook_id=stylebook_id, person=person)
    if not plan_requires_llm_person_canonical_adjudication(plan, person):
        return plan, None
    article_text, mention_texts = _article_context_for_person(
        session, person_id=int(person.id or 0), project_id=int(person.project_id)
    )
    return plan, prepare_person_adjudication(
        session,
        plan=plan,
        person=person,
        stylebook_id=stylebook_id,
        model=model,
        model_config_id=model_config_id,
        article_text=article_text,
        mention_texts=mention_texts,
    )


def _plan_organization(
    session: Session,
    *,
    stylebook_id: int,
    organization: SubstrateOrganization,
    model: str,
    model_config_id: str | None,
) -> tuple[CanonicalPersistPlan, AdjudicationPrepared | None]:
    plan = decide_organization_canonical_persist_plan(
        session, stylebook_id=stylebook_id, organization=organization
    )
    raw_reasons = organization.canonical_review_reasons_json
    review_reasons: list[Any] = list(raw_reasons) if isinstance(raw_reasons, list) else []
    if organization_review_recommends_defer_only(review_reasons):
        boundary = parse_organization_boundary_from_review_reasons(review_reasons)
        plan = plan_with_boundary_defer_override(plan, boundary=boundary or "")
    if not plan_requires_llm_organization_canonical_adjudication(plan, organization):
        return plan, None
    return plan, prepare_organization_adjudication(
        session,
        plan=plan,
        organization=organization,
        stylebook_id=stylebook_id,
        model=model,
        model_config_id=model_config_id,
    )


def _plan_location(
    session: Session,
    *,
    stylebook_id: int,
    location: SubstrateLocation,
    model: str,
    model_config_id: str | None,
) -> tuple[CanonicalPersistPlan, AdjudicationPrepared | None]:
    plan = decide_location_canonical_persist_plan(
        session,
        stylebook_id=stylebook_id,
        places_bucket="ready",
        location=location,
        entry={
            "name": location.name,
            "location_type": location.location_type,
            "formatted_address": location.formatted_address,
        },
    )
    if not plan_requires_llm_canonical_adjudication(plan, location):
        return plan, None
    return plan, prepare_location_adjudication(
        session,
        plan=plan,
        location=location,
        stylebook_id=stylebook_id,
        model=model,
        model_config_id=model_config_id,
    )


def _plan_candidate(
    session: Session,
    *,
    stylebook_id: int,
    row: CandidateRow,
    model: str,
    model_config_id: str | None,
) -> tuple[CanonicalPersistPlan, AdjudicationPrepared | None]:
    if isinstance(row, SubstratePerson):
        return _plan_person(
            session,
            stylebook_id=stylebook_id,
            person=row,
            model=model,
            model_config_id=model_config_id,
        )
    if isinstance(row, SubstrateOrganization):
        return _plan_organization(
            session,
            stylebook_id=stylebook_id,
            organization=row,
            model=model,
            model_config_id=model_config_id,
        )
    return _plan_location(
        session,
        stylebook_id=stylebook_id,
        location=row,
        model=model,
        model_config_id=model_config_id,
    )


def prepare_candidate_review(
    engine: Any,
    *,
    entity_type: CandidateEntityType,
    stylebook_id: int,
    candidate_id: int,
    model: str,
    model_config_id: str | None,
) -> CandidateReviewPrepared | None:
    """Re-plan one pending candidate; ``None`` when it is no longer pending."""
    with Session(engine) as session:
        row = session.get(_ROW_MODELS[entity_type], candidate_id)
        if row is None or not _pending_open(row):
            return None
        plan, adjudication = _plan_candidate(
            session,
            stylebook_id=stylebook_id,
            row=row,
            model=model,
            model_config_id=model_config_id,
        )
        question_ids = (
            tuple(str(candidate[0]) for candidate in adjudication.candidates)
            if adjudication is not None
            else ()
        )
        fingerprint = candidate_question_fingerprint(
            entity_type=entity_type,
            normalized_name=str(row.normalized_name or row.name or ""),
            candidate_type=_row_type(row),
            plan=plan,
            question_canonical_ids=question_ids,
        )
        prior = candidate_recommendation_from_reasons(row.canonical_review_reasons_json)
        commit_session_before_session_free_llm(session)
    return CandidateReviewPrepared(
        entity_type=entity_type,
        candidate_id=candidate_id,
        plan=plan,
        adjudication=adjudication,
        fingerprint=fingerprint,
        question_canonical_ids=question_ids,
        prior=prior,
    )


def _resolve_plan(
    session: Session,
    *,
    stylebook_id: int,
    row: CandidateRow,
    prepared: CandidateReviewPrepared,
    llm_data: dict[str, Any] | None,
) -> CanonicalPersistPlan:
    adjudication = prepared.adjudication
    if adjudication is None:
        return prepared.plan
    if isinstance(row, SubstratePerson):
        return resolve_person_adjudication_plan(
            prepared.plan,
            prepared=replace(adjudication, person=row),  # type: ignore[type-var]
            llm_data=llm_data,
            session=session,
            stylebook_id=stylebook_id,
        )
    if isinstance(row, SubstrateOrganization):
        return resolve_organization_adjudication_plan(
            prepared.plan,
            prepared=replace(adjudication, organization=row),  # type: ignore[type-var]
            llm_data=llm_data,
            session=session,
            stylebook_id=stylebook_id,
        )
    return resolve_location_adjudication_plan(
        prepared.plan,
        prepared=replace(adjudication, location=row),  # type: ignore[type-var]
        llm_data=llm_data,
        session=session,
        stylebook_id=stylebook_id,
    )


def _write_recommendation(
    session: Session,
    *,
    row: CandidateRow,
    plan: CanonicalPersistPlan,
    recommendation_fields: dict[str, Any],
) -> bool:
    if isinstance(row, SubstratePerson):
        return apply_person_candidate_review(
            session, person=row, plan=plan, recommendation_fields=recommendation_fields
        )
    if isinstance(row, SubstrateOrganization):
        return apply_organization_candidate_review(
            session, organization=row, plan=plan, recommendation_fields=recommendation_fields
        )
    return apply_location_candidate_review(
        session, location=row, plan=plan, recommendation_fields=recommendation_fields
    )


def _plan_is_proximity_only(plan: CanonicalPersistPlan) -> bool:
    return any(
        isinstance(reason, dict) and bool(reason.get("proximity_only"))
        for reason in plan.resolution_reasons
    )


def _model_confidence(llm_data: dict[str, Any] | None) -> float | None:
    value = llm_data.get("confidence") if isinstance(llm_data, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _plan_follows_model_answer(plan: CanonicalPersistPlan, llm_data: dict[str, Any] | None) -> bool:
    """True when the final plan is what the model answered, so its confidence describes it."""
    if not isinstance(llm_data, dict):
        return False
    decision = str(llm_data.get("decision") or "")
    if decision == "link_existing":
        return plan.decision == CanonicalPersistDecision.LINK_EXISTING and str(
            plan.existing_canonical_id or ""
        ) == str(llm_data.get("canonical_id") or "")
    if decision == "no_match":
        return plan.decision == CanonicalPersistDecision.MATERIALIZE_NEW
    return False


def review_recommendation_fields(
    *,
    prepared: CandidateReviewPrepared,
    resolved_plan: CanonicalPersistPlan,
    llm_data: dict[str, Any] | None,
    review_run_id: str,
    model: str,
) -> dict[str, Any]:
    """Tier, fingerprint, and provenance stamped onto the candidate's suggestion."""
    asked_model = prepared.adjudication is not None
    confidence = _model_confidence(llm_data) if asked_model else None
    overridden = asked_model and not _plan_follows_model_answer(resolved_plan, llm_data)
    if resolved_plan.decision == CanonicalPersistDecision.DEFER or overridden:
        tier: RecommendationTier = "needs_review"
    else:
        tier = assign_tier(
            rules_decisive=not asked_model,
            model_confidence=confidence,
            proximity_only=_plan_is_proximity_only(resolved_plan),
        )
    fields: dict[str, Any] = {
        "tier": tier,
        "fingerprint": prepared.fingerprint,
        "review_run_id": review_run_id,
        "reviewed_at": datetime.now(UTC).isoformat(),
    }
    if asked_model:
        fields["model"] = model
        fields["model_confidence"] = confidence
    return fields


def apply_candidate_review(
    engine: Any,
    *,
    stylebook_id: int,
    prepared: CandidateReviewPrepared,
    llm_data: dict[str, Any] | None,
    review_run_id: str,
    model: str,
) -> bool:
    """Resolve the model answer and write the recommendation; True when one was written."""
    with Session(engine) as session:
        row = session.get(_ROW_MODELS[prepared.entity_type], prepared.candidate_id)
        if row is None or not _pending_open(row):
            return False
        plan = _resolve_plan(
            session,
            stylebook_id=stylebook_id,
            row=row,
            prepared=prepared,
            llm_data=llm_data,
        )
        fields = review_recommendation_fields(
            prepared=prepared,
            resolved_plan=plan,
            llm_data=llm_data,
            review_run_id=review_run_id,
            model=model,
        )
        written = _write_recommendation(session, row=row, plan=plan, recommendation_fields=fields)
        session.commit()
        return written


def adjudication_answer_from_prior(prepared: CandidateReviewPrepared) -> dict[str, Any] | None:
    """Reuse an earlier model link when the new question still offers that canonical.

    Only links are reused: a stored "create new" while candidates exist is exactly the
    recommendation the review run must re-ask.
    """
    prior = prepared.prior
    if prior is None or prior.action != "link" or prior.model_confidence is None:
        return None
    if prior.target_canonical_id not in prepared.question_canonical_ids:
        return None
    return {
        "decision": "link_existing",
        "canonical_id": prior.target_canonical_id,
        "confidence": float(prior.model_confidence),
        "same_identity": True,
        "conflicting_identity_evidence": False,
        "rationale": prior.rationale or "",
    }
