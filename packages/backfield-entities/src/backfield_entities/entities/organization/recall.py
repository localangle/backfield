"""Organization canonical recall for ingest policy and LLM adjudication payloads."""

from __future__ import annotations

from backfield_db import (
    StylebookOrganizationAlias,
    StylebookOrganizationCanonical,
    SubstrateOrganization,
)
from sqlmodel import Session, col, func, select

from backfield_entities.entities.organization.types import (
    GENERATED_ACRONYM_PROVENANCE,
    multiword_organization_names_share_ambiguous_acronym,
    normalize_organization_text,
    normalize_organization_type,
    organization_acronym_from_name,
    organization_match_key,
    organization_names_match_via_acronym,
    organization_substrate_alias_lookup_keys,
)
from backfield_entities.matching.contract import MatchEntry, MatchShortlist, merge_channel
from backfield_entities.matching.fuzzy import fuzzy_canonical_ids
from backfield_entities.matching.semantic import (
    SEMANTIC_PROMOTE_SIMILARITY,
    semantic_similarity_by_canonical,
)
from backfield_entities.text.match_normalize import escape_ilike_metacharacters
from backfield_entities.text.other_names import other_names_from_details

ORGANIZATION_RECALL_MIN_SCORE = 40
ORGANIZATION_RECALL_DEFAULT_LIMIT = 24
# Exact label (100) or acronym expansion (90) is rules-level evidence of the same organization.
ORGANIZATION_STRONG_NAME_SCORE = 90
# Shortlist score for a canonical found only through an article-stated other name.
ORGANIZATION_OTHER_NAME_SCORE = 90.0
ORGANIZATION_FUZZY_POOL = 60


def canonical_ids_from_organization_name_keys(
    session: Session,
    *,
    stylebook_id: int,
    name_or_norm: str,
    trusted_alias_only: bool = False,
) -> list[str]:
    """Canonical ids whose alias ``normalized_alias`` matches accent-insensitively.

    When ``trusted_alias_only`` is True, exclude machine-ingest and generated-acronym
    provenance so neither can independently drive exact linking.
    """
    lookup_keys = set(organization_substrate_alias_lookup_keys(name_or_norm))
    match_key = organization_match_key(name_or_norm)
    if not lookup_keys and not match_key:
        return []
    all_keys = set(lookup_keys)
    if match_key:
        all_keys.add(match_key)
    filters = [
        StylebookOrganizationCanonical.stylebook_id == stylebook_id,
        StylebookOrganizationCanonical.status == "active",
        col(StylebookOrganizationAlias.normalized_alias).in_(all_keys),
        StylebookOrganizationAlias.suppressed.is_(False),
    ]
    if trusted_alias_only:
        filters.extend(
            (
                StylebookOrganizationAlias.provenance != "substrate_ingest",
                StylebookOrganizationAlias.provenance != GENERATED_ACRONYM_PROVENANCE,
            )
        )
    stmt = (
        select(StylebookOrganizationCanonical.id, StylebookOrganizationAlias.normalized_alias)
        .join(
            StylebookOrganizationAlias,
            StylebookOrganizationAlias.organization_canonical_id
            == StylebookOrganizationCanonical.id,
        )
        .where(*filters)
    )
    out: list[str] = []
    seen: set[str] = set()
    for cid, norm_alias in session.exec(stmt).all():
        if cid is None:
            continue
        if match_key and organization_match_key(str(norm_alias or "")) != match_key:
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
    search_tok = max((t for t in tokens if len(t) >= 2), key=len, default="")
    if len(search_tok) < 2:
        return []
    esc = escape_ilike_metacharacters(search_tok)
    pat = f"%{esc}%"
    scan_filters = [
        StylebookOrganizationCanonical.stylebook_id == stylebook_id,
        StylebookOrganizationCanonical.status == "active",
        StylebookOrganizationAlias.suppressed.is_(False),
        col(StylebookOrganizationAlias.normalized_alias).like(pat, escape="\\"),
    ]
    if trusted_alias_only:
        scan_filters.extend(
            (
                StylebookOrganizationAlias.provenance != "substrate_ingest",
                StylebookOrganizationAlias.provenance != GENERATED_ACRONYM_PROVENANCE,
            )
        )
    scan_stmt = (
        select(StylebookOrganizationCanonical.id, StylebookOrganizationAlias.normalized_alias)
        .join(
            StylebookOrganizationAlias,
            StylebookOrganizationAlias.organization_canonical_id
            == StylebookOrganizationCanonical.id,
        )
        .where(*scan_filters)
        .limit(120)
    )
    for cid, norm_alias in session.exec(scan_stmt).all():
        if cid is None:
            continue
        if organization_match_key(str(norm_alias or "")) != match_key:
            continue
        cid_str = str(cid)
        if cid_str not in seen:
            seen.add(cid_str)
            out.append(cid_str)
    return out


def _organization_name_norm(organization: SubstrateOrganization) -> str:
    return normalize_organization_text(organization.normalized_name or organization.name)


def _organization_type_norm(organization: SubstrateOrganization) -> str | None:
    return normalize_organization_type(organization.organization_type)


def _organization_lookup_norms(
    organization: SubstrateOrganization,
    *,
    extra_lookup_names: tuple[str, ...] = (),
) -> tuple[str, ...]:
    norms: list[str] = []
    seen: set[str] = set()
    sources = [organization.normalized_name or organization.name, *extra_lookup_names]
    for source in sources:
        for key in organization_substrate_alias_lookup_keys(source):
            if key not in seen:
                seen.add(key)
                norms.append(key)
        acronym = organization_acronym_from_name(source)
        if acronym and acronym not in seen:
            seen.add(acronym)
            norms.append(acronym)
    return tuple(norms)


def _score_canonical_for_organization(
    *,
    norm: str,
    type_norm: str | None,
    canon: StylebookOrganizationCanonical,
) -> tuple[int, int]:
    """Return ``(total_score, name_score)``; the type bonus never counts as name evidence."""
    label_norm = normalize_organization_text(canon.label)
    name_score = 0
    if norm and label_norm == norm:
        name_score = 100
    elif (
        norm
        and label_norm
        and not multiword_organization_names_share_ambiguous_acronym(norm, label_norm)
        and organization_names_match_via_acronym(norm, label_norm)
    ):
        name_score = 90
    elif norm and label_norm and (norm in label_norm or label_norm in norm):
        name_score = 60
    score = name_score
    canon_type = normalize_organization_type(canon.organization_type)
    if type_norm and canon_type and type_norm == canon_type:
        score += 25
    return score, name_score


def _label_token_canonicals(
    session: Session,
    *,
    stylebook_id: int,
    lookup_norm: str,
    limit: int,
) -> list[StylebookOrganizationCanonical]:
    """Labels containing the mention's most distinctive token, closest length first."""
    tokens = [token for token in lookup_norm.split() if len(token) >= 2]
    search_token = max(tokens, key=len, default="")
    if not search_token:
        return []
    escaped = escape_ilike_metacharacters(search_token)
    return list(
        session.exec(
            select(StylebookOrganizationCanonical)
            .where(
                StylebookOrganizationCanonical.stylebook_id == stylebook_id,
                StylebookOrganizationCanonical.status == "active",
                func.lower(col(StylebookOrganizationCanonical.label)).like(
                    f"%{escaped.lower()}%",
                    escape="\\",
                ),
            )
            .order_by(
                func.abs(func.length(col(StylebookOrganizationCanonical.label)) - len(lookup_norm)),
                col(StylebookOrganizationCanonical.label).asc(),
            )
            .limit(limit)
        ).all()
    )


def _active_organization_canonicals(
    session: Session, *, stylebook_id: int, canonical_ids: set[str]
) -> list[StylebookOrganizationCanonical]:
    if not canonical_ids:
        return []
    return list(
        session.exec(
            select(StylebookOrganizationCanonical).where(
                StylebookOrganizationCanonical.stylebook_id == stylebook_id,
                StylebookOrganizationCanonical.status == "active",
                col(StylebookOrganizationCanonical.id).in_(sorted(canonical_ids)),
            )
        ).all()
    )


# Acronyms this short (``UN``) match only exactly; fuzzy lookups on them pull in loose candidates.
_EXACT_ONLY_OTHER_NAME_MAX_LENGTH = 2


def organization_other_names(organization: SubstrateOrganization) -> list[str]:
    """Other names the article gives for this organization (``also_known_as``)."""
    return other_names_from_details(
        organization.source_details_json,
        primary_name=str(organization.name or organization.normalized_name or ""),
    )


def _other_name_canonicals(
    session: Session, *, stylebook_id: int, organization: SubstrateOrganization
) -> list[StylebookOrganizationCanonical]:
    """Active canonicals whose label or alias names an article-stated other name."""
    found: dict[str, StylebookOrganizationCanonical] = {}
    for other_name in organization_other_names(organization):
        norm = normalize_organization_text(other_name)
        if not norm:
            continue
        exact_ids = set(
            canonical_ids_from_organization_name_keys(
                session, stylebook_id=stylebook_id, name_or_norm=norm
            )
        )
        fuzzy_ids: set[str] = set()
        if len(norm.replace(" ", "")) > _EXACT_ONLY_OTHER_NAME_MAX_LENGTH:
            fuzzy_ids = {
                cid
                for cid, _sim in fuzzy_canonical_ids(
                    session,
                    entity_type="organization",
                    stylebook_id=stylebook_id,
                    queries=[norm],
                    limit=ORGANIZATION_FUZZY_POOL,
                )
            }
        for canon in _active_organization_canonicals(
            session, stylebook_id=stylebook_id, canonical_ids=exact_ids | fuzzy_ids
        ):
            cid = str(canon.id)
            _total, name_score = _score_canonical_for_organization(
                norm=norm, type_norm=None, canon=canon
            )
            if cid in exact_ids or name_score >= ORGANIZATION_STRONG_NAME_SCORE:
                found.setdefault(cid, canon)
    return sorted(found.values(), key=lambda canon: (str(canon.label).lower(), str(canon.id)))


def organization_canonical_ids_only_via_other_names(
    session: Session, *, stylebook_id: int, organization: SubstrateOrganization
) -> set[str]:
    """Shortlisted canonicals that no lookup on the organization's own name surfaced."""
    if not organization_other_names(organization):
        return set()
    shortlist = organization_match_shortlist(
        session, stylebook_id=stylebook_id, organization=organization
    )
    return {
        entry.canonical_id for entry in shortlist.entries if entry.channels == ["article_alias"]
    }


def _add_other_name_entries(
    session: Session,
    *,
    stylebook_id: int,
    organization: SubstrateOrganization,
    entries: list[MatchEntry],
) -> None:
    by_id = {entry.canonical_id: entry for entry in entries}
    for canon in _other_name_canonicals(
        session, stylebook_id=stylebook_id, organization=organization
    ):
        cid = str(canon.id)
        entry = by_id.get(cid)
        if entry is None:
            entry = MatchEntry(canonical_id=cid, label=str(canon.label), score=0.0)
            entries.append(entry)
            by_id[cid] = entry
        entry.score = max(entry.score, ORGANIZATION_OTHER_NAME_SCORE)
        merge_channel(entry, "article_alias", "article_other_name")


def organization_match_shortlist(
    session: Session,
    *,
    stylebook_id: int,
    organization: SubstrateOrganization,
    limit: int = ORGANIZATION_RECALL_DEFAULT_LIMIT,
    extra_lookup_names: tuple[str, ...] = (),
    include_semantic: bool = False,
) -> MatchShortlist:
    """Shared matcher for a substrate organization: exact alias, label token, fuzzy text."""
    shortlist = MatchShortlist(entity_type="organization")
    lookup_norms = _organization_lookup_norms(
        organization,
        extra_lookup_names=extra_lookup_names,
    )
    if not lookup_norms:
        return shortlist

    exact_alias_ids: set[str] = set()
    for lookup_norm in lookup_norms:
        exact_alias_ids.update(
            canonical_ids_from_organization_name_keys(
                session,
                stylebook_id=stylebook_id,
                name_or_norm=lookup_norm,
            )
        )
    fuzzy = fuzzy_canonical_ids(
        session,
        entity_type="organization",
        stylebook_id=stylebook_id,
        queries=list(lookup_norms),
        limit=ORGANIZATION_FUZZY_POOL,
    )
    fuzzy_ids = {cid for cid, _sim in fuzzy}

    candidate_rows: dict[str, StylebookOrganizationCanonical] = {
        str(canon.id): canon
        for canon in _active_organization_canonicals(
            session, stylebook_id=stylebook_id, canonical_ids=exact_alias_ids | fuzzy_ids
        )
        if canon.id is not None
    }
    per_name_limit = max(limit * 4, 48)
    for lookup_norm in lookup_norms:
        for canon in _label_token_canonicals(
            session, stylebook_id=stylebook_id, lookup_norm=lookup_norm, limit=per_name_limit
        ):
            if canon.id is not None:
                candidate_rows.setdefault(str(canon.id), canon)

    semantic = (
        semantic_similarity_by_canonical(
            session,
            entity_type="organization",
            substrate_id=int(organization.id),
            canonical_ids=sorted(candidate_rows),
        )
        if include_semantic and organization.id is not None
        else {}
    )

    type_norm = _organization_type_norm(organization)
    entries: list[MatchEntry] = []
    for cid, canon in candidate_rows.items():
        score = 0
        name_score = 0
        for lookup_norm in lookup_norms:
            total, name = _score_canonical_for_organization(
                norm=lookup_norm, type_norm=type_norm, canon=canon
            )
            score = max(score, total)
            name_score = max(name_score, name)
        exact_alias = cid in exact_alias_ids
        if exact_alias:
            score = max(score, 100)
        semantic_hit = semantic.get(cid, 0.0) >= SEMANTIC_PROMOTE_SIMILARITY and cid in fuzzy_ids
        if score < ORGANIZATION_RECALL_MIN_SCORE and not semantic_hit:
            continue
        entry = MatchEntry(
            canonical_id=cid,
            label=str(canon.label),
            score=float(score),
            strong=exact_alias or name_score >= ORGANIZATION_STRONG_NAME_SCORE,
        )
        if exact_alias:
            merge_channel(entry, "alias_exact", "exact_alias")
        if name_score > 0 or cid in fuzzy_ids:
            merge_channel(entry, "fuzzy_text", "name_overlap")
        if semantic_hit:
            merge_channel(entry, "semantic", "similar_mention_context")
        entries.append(entry)

    _add_other_name_entries(
        session, stylebook_id=stylebook_id, organization=organization, entries=entries
    )
    entries.sort(key=lambda entry: (-entry.score, entry.label.lower(), entry.canonical_id))
    shortlist.entries = entries[:limit]
    return shortlist


def retrieve_organization_canonical_candidates(
    session: Session,
    *,
    stylebook_id: int,
    organization: SubstrateOrganization,
    limit: int = ORGANIZATION_RECALL_DEFAULT_LIMIT,
    extra_lookup_names: tuple[str, ...] = (),
) -> list[tuple[str, str]]:
    """Ranked ``(canonical_id, label)`` for policy defer, LLM adjudication, and link UI."""
    return organization_match_shortlist(
        session,
        stylebook_id=stylebook_id,
        organization=organization,
        limit=limit,
        extra_lookup_names=extra_lookup_names,
    ).as_pairs()
