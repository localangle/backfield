"""LLM adjudication for ambiguous person canonical matches (DBOutput ingest)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from agate_utils.llm import call_llm
from backfield_db import StylebookPersonCanonical, SubstratePerson
from backfield_entities.canonical.link_commit_gate import gate_or_coerce_link_plan
from backfield_entities.canonical.plan_types import (
    ADJUDICATION_LINK_MIN_CONFIDENCE,
    CanonicalPersistDecision,
    CanonicalPersistPlan,
    other_name_defer_plan,
)
from backfield_entities.entities.person.policy import (
    AMBIGUOUS_PERSON_CANONICAL_MATCH,
    person_may_materialize_canonical_after_recall,
)
from backfield_entities.entities.person.recall import (
    alias_texts_for_canonical,
    person_canonical_ids_only_via_other_names,
    person_other_names,
)
from sqlmodel import Session, select

from worker.substrate.canonical.adjudication_result import (
    ADJUDICATION_CORRECTIVE_SUFFIX,
    ADJUDICATION_JSON_CONTRACT,
    adjudication_allows_create,
    adjudication_allows_link,
    adjudication_audit_fields,
    parse_canonical_adjudication_result,
)
from worker.substrate.canonical.llm_call_policy import (
    ADJUDICATION_LLM_MAX_RETRIES,
    ADJUDICATION_LLM_TIMEOUT_S,
)

_ARTICLE_SNIPPET_MAX_LEN = 480


@dataclass(frozen=True)
class PersonAdjudicationPrepared:
    person: SubstratePerson
    model: str
    model_config_id: str | None
    candidates: tuple[tuple[str, str, str | None, str | None], ...]
    prompt: str


def _recall_context_for_adjudication(plan: CanonicalPersistPlan) -> dict[str, Any] | None:
    for r in plan.resolution_reasons:
        if not isinstance(r, dict):
            continue
        if str(r.get("code") or "") == AMBIGUOUS_PERSON_CANONICAL_MATCH:
            ids = r.get("recall_canonical_ids")
            if isinstance(ids, list) and ids:
                return r
    return None


def _candidate_rows(
    session: Session,
    *,
    stylebook_id: int,
    canonical_ids: list[str],
) -> list[tuple[str, str, str | None, str | None]]:
    if not canonical_ids:
        return []
    rows = session.exec(
        select(StylebookPersonCanonical)
        .where(
            StylebookPersonCanonical.stylebook_id == stylebook_id,
            StylebookPersonCanonical.id.in_(canonical_ids[:24]),
        )
        .order_by(StylebookPersonCanonical.id)  # The same candidates give the same question.
    ).all()
    out: list[tuple[str, str, str | None, str | None]] = []
    for c in rows:
        if c.id is None:
            continue
        out.append(
            (
                str(c.id),
                str(c.label),
                (c.title or "").strip() or None,
                (c.affiliation or "").strip() or None,
            )
        )
    return out


def _format_candidate_lines(
    session: Session,
    candidates: list[tuple[str, str, str | None, str | None]],
) -> str:
    lines: list[str] = []
    for cid, label, title, aff in candidates:
        aliases = alias_texts_for_canonical(session, canon_id=cid)
        alias_part = ""
        if aliases:
            shown = ", ".join(repr(a) for a in aliases[:8])
            if len(aliases) > 8:
                shown += f", ... ({len(aliases)} total)"
            alias_part = f" aliases=[{shown}]"
        lines.append(f"- id={cid} label={label!r} title={title!r} affiliation={aff!r}{alias_part}")
    return "\n".join(lines)


def _article_context_snippet(
    *,
    article_text: str | None,
    mention_texts: list[str] | None,
) -> str | None:
    text = (article_text or "").strip()
    if not text:
        return None
    needles = [t.strip() for t in (mention_texts or []) if isinstance(t, str) and t.strip()]
    if needles:
        for needle in needles:
            idx = text.find(needle)
            if idx >= 0:
                start = max(0, idx - 120)
                end = min(len(text), idx + len(needle) + 120)
                snippet = text[start:end].strip()
                if len(snippet) > _ARTICLE_SNIPPET_MAX_LEN:
                    snippet = snippet[: _ARTICLE_SNIPPET_MAX_LEN - 3].rstrip() + "..."
                return snippet
    snippet = text[:_ARTICLE_SNIPPET_MAX_LEN].strip()
    if len(text) > _ARTICLE_SNIPPET_MAX_LEN:
        snippet = snippet.rstrip() + "..."
    return snippet or None


def _canonical_ids_from_recall(plan: CanonicalPersistPlan) -> list[str]:
    ctx = _recall_context_for_adjudication(plan)
    if ctx is None:
        return []
    raw_ids = ctx.get("recall_canonical_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        return []
    cids: list[str] = []
    for x in raw_ids:
        if x is None:
            continue
        s = str(x).strip()
        if s:
            cids.append(s)
    return cids


def prepare_person_adjudication(
    session: Session,
    *,
    plan: CanonicalPersistPlan,
    person: SubstratePerson,
    stylebook_id: int,
    model: str,
    model_config_id: str | None = None,
    article_text: str | None = None,
    mention_texts: list[str] | None = None,
) -> PersonAdjudicationPrepared | None:
    cids = _canonical_ids_from_recall(plan)
    if not cids:
        return None
    candidates = _candidate_rows(session, stylebook_id=stylebook_id, canonical_ids=cids)
    if not candidates:
        return None

    lines = _format_candidate_lines(session, candidates)
    snippet = _article_context_snippet(
        article_text=article_text,
        mention_texts=mention_texts,
    )
    floor = ADJUDICATION_LINK_MIN_CONFIDENCE
    person_type = (person.person_type or "").strip() or None
    public_figure = bool(person.public_figure)
    context_block = ""
    if snippet:
        context_block = f"\nArticle context (mention neighborhood):\n{snippet!r}\n"
    other_names = person_other_names(person)
    other_names_line = (
        f"Other names the article gives for this person: {other_names!r}\n" if other_names else ""
    )

    prompt = (
        "You decide whether exactly ONE canonical row denotes the SAME real-world person as "
        "the substrate row (editorial identity in a news catalog), not a namesake.\n\n"
        f"Substrate name: {person.name!r}\n"
        f"Normalized name: {person.normalized_name!r}\n"
        f"Title: {(person.title or '')!r}\n"
        f"Affiliation: {(person.affiliation or '')!r}\n"
        f"{other_names_line}"
        f"Person type: {person_type!r}\n"
        f"Public figure: {public_figure}\n"
        f"{context_block}\n"
        "Candidates (at most one id may be chosen):\n"
        f"{lines}\n\n"
        "Rules:\n"
        '- Choose decision="link_existing" only when the candidate is the SAME individual '
        "the substrate row represents (same person despite minor spelling or accent variants).\n"
        "- For recurring public figures and athletes, team (affiliation) and position (title) "
        "change over time — a different team or role does NOT by itself mean a different person. "
        "Use article context (e.g. former, traded, ex-) plus name/alias overlap to decide.\n"
        "- A candidate whose name matches one of the article's other names for this person "
        "(for example a legal name behind a stage name) can be the same person; check the "
        "article context before choosing it.\n"
        "- When the candidate is a true namesake (different individual with a similar name), "
        'or given names match but family names differ, set decision="no_match", '
        "canonical_id=null, same_identity=false, conflicting_identity_evidence=true.\n"
        "- Prefer no_match / uncertain over a stretched link between genuine namesakes.\n"
        f"- Use confidence {floor} or higher only for definitive same-person identity; "
        f"otherwise use confidence below {floor} (the system will not auto-link).\n\n"
        f"{ADJUDICATION_JSON_CONTRACT}"
    )
    return PersonAdjudicationPrepared(
        person=person,
        model=model,
        model_config_id=model_config_id,
        candidates=tuple(candidates),
        prompt=prompt,
    )


def _call_person_adjudication_raw(
    prepared: PersonAdjudicationPrepared, prompt: str
) -> dict[str, Any] | None:
    try:
        raw = call_llm(
            prompt,
            model=prepared.model,
            force_json=True,
            temperature=0.0,
            max_retries=ADJUDICATION_LLM_MAX_RETRIES,
            timeout=ADJUDICATION_LLM_TIMEOUT_S,
            openai_api_key=os.getenv("OPENAI_API_KEY"),
            model_config_id=prepared.model_config_id,
        )
        data = json.loads(raw)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def run_person_adjudication_llm(prepared: PersonAdjudicationPrepared) -> dict[str, Any] | None:
    candidate_ids = {str(c[0]) for c in prepared.candidates}
    data = _call_person_adjudication_raw(prepared, prepared.prompt)
    if parse_canonical_adjudication_result(data, candidate_ids=candidate_ids) is not None:
        return data
    retry_prompt = prepared.prompt + ADJUDICATION_CORRECTIVE_SUFFIX
    retried = _call_person_adjudication_raw(prepared, retry_prompt)
    if parse_canonical_adjudication_result(retried, candidate_ids=candidate_ids) is not None:
        return retried
    return None


def resolve_person_adjudication_plan(
    plan: CanonicalPersistPlan,
    *,
    prepared: PersonAdjudicationPrepared,
    llm_data: dict[str, Any] | None,
    session: Session | None = None,
    stylebook_id: int | None = None,
) -> CanonicalPersistPlan:
    if llm_data is None:
        return plan

    person = prepared.person
    candidates = prepared.candidates
    model = prepared.model
    candidate_ids = {str(c[0]) for c in candidates}
    parsed = parse_canonical_adjudication_result(llm_data, candidate_ids=candidate_ids)
    if parsed is None:
        return plan

    def _reject_link() -> CanonicalPersistPlan:
        extra: dict[str, Any] = {
            "code": "canonical_adjudication",
            "model": model,
            **adjudication_audit_fields(parsed, linked=False),
            "min_confidence_for_link": ADJUDICATION_LINK_MIN_CONFIDENCE,
        }
        merged = tuple(list(plan.resolution_reasons) + [extra])
        if adjudication_allows_create(parsed) and person_may_materialize_canonical_after_recall(
            person
        ):
            return CanonicalPersistPlan(
                decision=CanonicalPersistDecision.MATERIALIZE_NEW,
                resolution_reasons=merged,
            )
        return CanonicalPersistPlan(
            decision=CanonicalPersistDecision.DEFER,
            resolution_reasons=merged,
        )

    if not adjudication_allows_link(parsed, min_confidence=ADJUDICATION_LINK_MIN_CONFIDENCE):
        return _reject_link()

    chosen = str(parsed.canonical_id)
    extra = {
        "code": "canonical_adjudication",
        "model": model,
        **adjudication_audit_fields(parsed, linked=True),
        "min_confidence_for_link": ADJUDICATION_LINK_MIN_CONFIDENCE,
    }
    merged = tuple(list(plan.resolution_reasons) + [extra])
    if (
        session is not None
        and stylebook_id is not None
        and chosen
        in person_canonical_ids_only_via_other_names(
            session, stylebook_id=stylebook_id, person=person
        )
    ):
        return other_name_defer_plan(
            other_names=person_other_names(person),
            canonical_ids=[chosen],
            kind="person",
            leading_reasons=merged,
        )
    linked = CanonicalPersistPlan(
        decision=CanonicalPersistDecision.LINK_EXISTING,
        existing_canonical_id=chosen,
        resolution_reasons=merged,
    )
    if session is not None and stylebook_id is not None:
        return gate_or_coerce_link_plan(
            session,
            linked,
            entity_type="person",
            substrate_row=person,
            stylebook_id=stylebook_id,
        )
    return linked


def adjudicate_ambiguous_person_plan_with_llm(
    session: Session,
    *,
    plan: CanonicalPersistPlan,
    person: SubstratePerson,
    stylebook_id: int,
    model: str,
    model_config_id: str | None = None,
    article_text: str | None = None,
    mention_texts: list[str] | None = None,
) -> CanonicalPersistPlan:
    """LLM pick among recalled person canonicals; declined link may materialize when allowed."""
    prepared = prepare_person_adjudication(
        session,
        plan=plan,
        person=person,
        stylebook_id=stylebook_id,
        model=model,
        model_config_id=model_config_id,
        article_text=article_text,
        mention_texts=mention_texts,
    )
    if prepared is None:
        return plan
    llm_data = run_person_adjudication_llm(prepared)
    return resolve_person_adjudication_plan(
        plan,
        prepared=prepared,
        llm_data=llm_data,
        session=session,
        stylebook_id=stylebook_id,
    )
