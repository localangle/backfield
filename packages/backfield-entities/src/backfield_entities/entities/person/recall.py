"""Person canonical recall for ingest policy and LLM adjudication payloads."""

from __future__ import annotations

from backfield_db import StylebookPersonAlias, StylebookPersonCanonical, SubstratePerson
from sqlmodel import Session, col, select

from backfield_entities.entities.person.name_match import score_person_name_overlap
from backfield_entities.entities.person.types import (
    normalize_person_text,
    person_alias_lookup_keys,
    person_match_key,
    person_names_match,
)
from backfield_entities.matching.contract import MatchEntry, MatchShortlist, merge_channel
from backfield_entities.matching.fuzzy import fuzzy_canonical_ids
from backfield_entities.matching.semantic import (
    SEMANTIC_PROMOTE_SIMILARITY,
    semantic_similarity_by_canonical,
)
from backfield_entities.text.other_names import other_names_from_details

# Recall-biased floor: include weak name overlap for LLM adjudication (cap applied after sort).
PERSON_RECALL_MIN_SCORE = 20
PERSON_RECALL_DEFAULT_LIMIT = 24
# Fuzzy pool scored before the floor/limit apply (wider than the shortlist on purpose).
PERSON_FUZZY_POOL = 60
# Shortlist score for a canonical found only through an article-stated other name.
PERSON_OTHER_NAME_SCORE = 90.0


def canonical_ids_from_person_name_keys(
    session: Session,
    *,
    stylebook_id: int,
    name_or_norm: str,
    trusted_alias_only: bool = False,
) -> list[str]:
    """Canonical ids whose alias ``normalized_alias`` matches accent-insensitively.

    When ``trusted_alias_only`` is True, exclude ``substrate_ingest`` provenance so
    machine-written aliases cannot exact-match without editorial confirmation.
    """
    keys = person_alias_lookup_keys(name_or_norm)
    match_key = person_match_key(name_or_norm)
    if not keys and not match_key:
        return []
    lookup_keys = set(keys)
    if match_key:
        lookup_keys.add(match_key)
    filters = [
        StylebookPersonCanonical.stylebook_id == stylebook_id,
        StylebookPersonCanonical.status == "active",
        StylebookPersonAlias.normalized_alias.in_(lookup_keys),
        StylebookPersonAlias.suppressed.is_(False),
    ]
    if trusted_alias_only:
        filters.append(StylebookPersonAlias.provenance != "substrate_ingest")
    stmt = (
        select(StylebookPersonCanonical.id, StylebookPersonAlias.normalized_alias)
        .join(
            StylebookPersonAlias,
            StylebookPersonAlias.person_canonical_id == StylebookPersonCanonical.id,
        )
        .where(*filters)
    )
    out: list[str] = []
    seen: set[str] = set()
    for row in session.exec(stmt).all():
        cid, norm_alias = row[0], row[1]
        if cid is None:
            continue
        if match_key and person_match_key(str(norm_alias or "")) != match_key:
            continue
        cid_str = str(cid)
        if cid_str not in seen:
            seen.add(cid_str)
            out.append(cid_str)
    if out or not match_key:
        return out

    tokens = match_key.split()
    if not tokens:
        return []
    search_tok = tokens[0] if len(tokens[0]) >= 2 else tokens[-1]
    if len(search_tok) < 2:
        return []
    esc = search_tok.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pat = f"%{esc}%"
    scan_filters = [
        StylebookPersonCanonical.stylebook_id == stylebook_id,
        StylebookPersonCanonical.status == "active",
        StylebookPersonAlias.suppressed.is_(False),
        col(StylebookPersonAlias.normalized_alias).like(pat, escape="\\"),
    ]
    if trusted_alias_only:
        scan_filters.append(StylebookPersonAlias.provenance != "substrate_ingest")
    scan_stmt = (
        select(StylebookPersonCanonical.id, StylebookPersonAlias.normalized_alias)
        .join(
            StylebookPersonAlias,
            StylebookPersonAlias.person_canonical_id == StylebookPersonCanonical.id,
        )
        .where(*scan_filters)
        .limit(120)
    )
    for cid, norm_alias in session.exec(scan_stmt).all():
        if cid is None:
            continue
        if person_match_key(str(norm_alias or "")) != match_key:
            continue
        cid_str = str(cid)
        if cid_str not in seen:
            seen.add(cid_str)
            out.append(cid_str)
    return out


def _person_display_name(person: SubstratePerson) -> str:
    return str(person.name or person.normalized_name or "").strip()


def _person_name_norm(person: SubstratePerson) -> str:
    return normalize_person_text(person.normalized_name or person.name)


def alias_texts_for_canonical(
    session: Session,
    *,
    canon_id: str,
) -> list[str]:
    """Non-suppressed alias display strings for a canonical person."""
    return _alias_texts_by_canonical(session, canonical_ids=[canon_id]).get(canon_id, [])


def _alias_texts_by_canonical(
    session: Session,
    *,
    canonical_ids: list[str],
) -> dict[str, list[str]]:
    if not canonical_ids:
        return {}
    rows = session.exec(
        select(StylebookPersonAlias.person_canonical_id, StylebookPersonAlias.alias_text)
        .where(
            col(StylebookPersonAlias.person_canonical_id).in_(canonical_ids),
            StylebookPersonAlias.suppressed.is_(False),
        )
        .order_by(col(StylebookPersonAlias.id))
    ).all()
    out: dict[str, list[str]] = {}
    for canonical_id, alias_text in rows:
        if canonical_id is None or alias_text is None or not str(alias_text).strip():
            continue
        out.setdefault(str(canonical_id), []).append(str(alias_text))
    return out


def _score_canonical_for_person(
    *,
    query_display: str,
    norm: str,
    title_norm: str,
    aff_norm: str,
    canon: StylebookPersonCanonical,
    aliases: list[str],
) -> tuple[int, int]:
    """Return ``(total_score, name_score)``.

    Title/affiliation bonuses must not alone clear the recall floor — otherwise
    unrelated peers who share an employer drown out exact-name candidates.
    """
    score = score_person_name_overlap(
        query_display,
        str(canon.label),
        extra_candidate_names=aliases,
    )
    if score == 0:
        if person_names_match(query_display, str(canon.label)):
            score = 100
        elif (
            norm
            and person_match_key(str(canon.label))
            and (
                norm in normalize_person_text(canon.label)
                or normalize_person_text(canon.label) in norm
            )
        ):
            score = 40
    name_score = score
    if name_score > 0:
        if title_norm and normalize_person_text(canon.title) == title_norm:
            score += 20
        if aff_norm and normalize_person_text(canon.affiliation) == aff_norm:
            score += 20
    return score, name_score


def _person_names_match_any(query_display: str, label: str, aliases: list[str]) -> bool:
    return any(person_names_match(query_display, name) for name in (label, *aliases))


def _active_person_canonicals(
    session: Session, *, stylebook_id: int, canonical_ids: set[str]
) -> list[StylebookPersonCanonical]:
    if not canonical_ids:
        return []
    return list(
        session.exec(
            select(StylebookPersonCanonical).where(
                StylebookPersonCanonical.stylebook_id == stylebook_id,
                StylebookPersonCanonical.status == "active",
                col(StylebookPersonCanonical.id).in_(sorted(canonical_ids)),
            )
        ).all()
    )


def person_other_names(person: SubstratePerson) -> list[str]:
    """Other names the article gives for this person (``also_known_as``)."""
    return other_names_from_details(
        person.source_details_json, primary_name=_person_display_name(person)
    )


def _other_name_canonicals(
    session: Session, *, stylebook_id: int, person: SubstratePerson
) -> list[StylebookPersonCanonical]:
    """Active canonicals whose label or alias names the person by an article-stated other name."""
    found: dict[str, StylebookPersonCanonical] = {}
    for other_name in person_other_names(person):
        norm = normalize_person_text(other_name)
        if not norm:
            continue
        exact_ids = set(
            canonical_ids_from_person_name_keys(
                session, stylebook_id=stylebook_id, name_or_norm=norm
            )
        )
        fuzzy = fuzzy_canonical_ids(
            session,
            entity_type="person",
            stylebook_id=stylebook_id,
            queries=[norm, person_match_key(other_name), other_name],
            limit=PERSON_FUZZY_POOL,
        )
        canonicals = _active_person_canonicals(
            session,
            stylebook_id=stylebook_id,
            canonical_ids=exact_ids | {cid for cid, _sim in fuzzy},
        )
        aliases_by_id = _alias_texts_by_canonical(
            session, canonical_ids=[str(c.id) for c in canonicals if c.id is not None]
        )
        for canon in canonicals:
            cid = str(canon.id)
            if cid in exact_ids or _person_names_match_any(
                other_name, str(canon.label), aliases_by_id.get(cid, [])
            ):
                found.setdefault(cid, canon)
    return sorted(found.values(), key=lambda canon: (str(canon.label).lower(), str(canon.id)))


def person_canonical_ids_for_other_names(
    session: Session, *, stylebook_id: int, person: SubstratePerson
) -> list[str]:
    """Canonicals that one of the article's other names for this person matches."""
    return [
        str(canon.id)
        for canon in _other_name_canonicals(session, stylebook_id=stylebook_id, person=person)
    ]


def person_canonical_ids_only_via_other_names(
    session: Session, *, stylebook_id: int, person: SubstratePerson
) -> set[str]:
    """Shortlisted canonicals that no lookup on the person's own name surfaced."""
    if not person_other_names(person):
        return set()
    shortlist = person_match_shortlist(session, stylebook_id=stylebook_id, person=person)
    return {
        entry.canonical_id for entry in shortlist.entries if entry.channels == ["article_alias"]
    }


def _add_other_name_entries(
    session: Session,
    *,
    stylebook_id: int,
    person: SubstratePerson,
    entries: list[MatchEntry],
) -> None:
    by_id = {entry.canonical_id: entry for entry in entries}
    for canon in _other_name_canonicals(session, stylebook_id=stylebook_id, person=person):
        cid = str(canon.id)
        entry = by_id.get(cid)
        if entry is None:
            entry = MatchEntry(canonical_id=cid, label=str(canon.label), score=0.0)
            entries.append(entry)
            by_id[cid] = entry
        entry.score = max(entry.score, PERSON_OTHER_NAME_SCORE)
        merge_channel(entry, "article_alias", "article_other_name")


def person_match_shortlist(
    session: Session,
    *,
    stylebook_id: int,
    person: SubstratePerson,
    limit: int = PERSON_RECALL_DEFAULT_LIMIT,
    semantic_embedding_model: str | None = None,
) -> MatchShortlist:
    """Shared matcher for a substrate person: exact alias + fuzzy text (+ optional semantic)."""
    shortlist = MatchShortlist(entity_type="person")
    query_display = _person_display_name(person)
    norm = _person_name_norm(person)
    if not norm:
        return shortlist

    exact_alias_ids = set(
        canonical_ids_from_person_name_keys(session, stylebook_id=stylebook_id, name_or_norm=norm)
    )
    fuzzy = fuzzy_canonical_ids(
        session,
        entity_type="person",
        stylebook_id=stylebook_id,
        queries=[norm, person_match_key(query_display), query_display],
        limit=PERSON_FUZZY_POOL,
    )
    pool_ids = exact_alias_ids | {cid for cid, _sim in fuzzy}
    canonicals = _active_person_canonicals(
        session, stylebook_id=stylebook_id, canonical_ids=pool_ids
    )
    aliases_by_id = _alias_texts_by_canonical(
        session, canonical_ids=[str(canon.id) for canon in canonicals if canon.id is not None]
    )
    semantic = (
        semantic_similarity_by_canonical(
            session,
            entity_type="person",
            substrate_id=int(person.id),
            canonical_ids=sorted(pool_ids),
            embedding_model=semantic_embedding_model,
        )
        if semantic_embedding_model and person.id is not None
        else {}
    )

    title_norm = normalize_person_text(person.title)
    aff_norm = normalize_person_text(person.affiliation)
    entries: list[MatchEntry] = []
    for canon in canonicals:
        if canon.id is None:
            continue
        cid = str(canon.id)
        aliases = aliases_by_id.get(cid, [])
        score, name_score = _score_canonical_for_person(
            query_display=query_display,
            norm=norm,
            title_norm=title_norm,
            aff_norm=aff_norm,
            canon=canon,
            aliases=aliases,
        )
        exact_alias = cid in exact_alias_ids
        semantic_hit = semantic.get(cid, 0.0) >= SEMANTIC_PROMOTE_SIMILARITY and name_score > 0
        if not exact_alias and name_score < PERSON_RECALL_MIN_SCORE and not semantic_hit:
            continue
        entry = MatchEntry(
            canonical_id=cid,
            label=str(canon.label),
            score=float(max(score, 100) if exact_alias else score),
            strong=exact_alias or _person_names_match_any(query_display, str(canon.label), aliases),
        )
        if exact_alias:
            merge_channel(entry, "alias_exact", "exact_alias")
        if name_score >= PERSON_RECALL_MIN_SCORE:
            merge_channel(entry, "fuzzy_text", "name_overlap")
        if semantic_hit:
            merge_channel(entry, "semantic", "similar_mention_context")
        entries.append(entry)

    _add_other_name_entries(session, stylebook_id=stylebook_id, person=person, entries=entries)
    entries.sort(key=lambda entry: (-entry.score, entry.label.lower(), entry.canonical_id))
    shortlist.entries = entries[:limit]
    return shortlist


def retrieve_person_canonical_candidates(
    session: Session,
    *,
    stylebook_id: int,
    person: SubstratePerson,
    limit: int = PERSON_RECALL_DEFAULT_LIMIT,
) -> list[tuple[str, str]]:
    """Ranked ``(canonical_id, label)`` for policy defer, LLM adjudication, and link UI."""
    return person_match_shortlist(
        session, stylebook_id=stylebook_id, person=person, limit=limit
    ).as_pairs()
