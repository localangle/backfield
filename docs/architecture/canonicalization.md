# Entity canonicalization

Backfield separates ingested evidence from editorial identity:

- `substrate_*` rows are project-scoped observations created from processed content.
- `stylebook_*_canonical` rows are organization catalog identities.
- aliases provide normalized lookup names for a canonical.
- the nullable canonical foreign key on a substrate row records the accepted link.

Locations, people, and organizations use the same broad shape: entity, article mention, mention
occurrence, canonical, alias, and metadata. Type-specific policy remains in
`backfield_entities.entities.<type>`.

## Ingest and decision flow

Backfield Output first upserts the article and extracted substrate rows. For each supported entity
domain it then:

1. Computes or reuses the project-scoped substrate identity.
2. Resolves the explicit same-organization Stylebook or the organization's default.
3. Applies type policy to produce `link_existing`, `materialize_new`, or `defer`.
4. Optionally asks the configured AI model to adjudicate a closed recall set.
5. Applies the decision or records it as a review suggestion.
6. Persists the decision trace in `canonical_review_reasons_json`.

The candidate queue shows a pending decision as a recommendation with source `ingest`. Ingest does
not fingerprint its shortlist, so these read as `needs_review` until a Stylebook review re-asks
them. When `auto_apply_canonicalization` is false, link and create decisions remain
pending suggestions.
Deferred private residences may be marked waived when auto-apply is enabled so they do not remain
in the open candidate queue. Other unresolved rows remain pending for Stylebook review.

Manual Stylebook creation can create a canonical and primary alias without a substrate row.
Materializing from ingest creates the canonical and link together and copies type-specific catalog
fields from the originating substrate once. Linking to an existing canonical does not overwrite
the canonical's editorial fields with substrate values.

## Shared matcher

Ingest, the Stylebook review, the link dialog's suggestions and search ranking, and cleanup API
evidence all draw candidates from one matcher in `backfield_entities.matching`. It returns a
best-first `MatchShortlist` of entries with `canonical_id`, `label`, `score`, `strong`, `reasons`,
and `channels`. Retrieval channels:

- exact normalized label and alias lookups (`alias_exact`);
- fuzzy text (`fuzzy_text`): `pg_trgm` similarity over aliases and labels with per-type floors,
  top 25 (a token fallback runs on SQLite);
- semantic (`semantic`): when mention embeddings exist, compares them with a bounded pool of
  candidates (usually the fuzzy pool) and promotes close ones. There is no whole-catalog vector
  search, so Stylebooks without semantic indexing still match;
- proximity (`proximity`, locations only): point canonicals within 50 m of a point location.
  Polygons and containment never count, and proximity alone is never `strong`;
- article alias (`article_alias`, people and organizations): exact and fuzzy lookups on up to
  three other names the article gives for the mention (`also_known_as`). Organization names of two
  characters or fewer match exactly only. These entries are never `strong`.

`strong` means rules alone treat the entry as the same entity. The per-type rules below still
decide; the matcher only replaces how candidates are found, so recall no longer scans the whole
catalog. A create is recommended only when nothing plausible survives, or when the model declined
every entry. The shortlist fingerprint (candidate ids plus matcher version) identifies "the same
question" for recommendations and the review's verdict cache.

## Location policy

Location policy treats exact active labels and non-suppressed aliases as candidate sets, then uses
ranked fuzzy recall. An exact value links only when one active, type-compatible,
jurisdiction-compatible, self-consistent candidate survives; multiple survivors defer.
Automatic links pass the shared type matrix and content sanity checks. Strict gates are enabled by
default and add jurisdiction, district identity, container-versus-fine-place, geometry, formatted
address, and name-anchor checks. The same final commit gate protects rules, cache, AI, and linked-row
refresh paths. `BACKFIELD_STRICT_CANONICAL_GATES=0` disables the additional recall gates, but not
base compatibility or final link validation.

Canonical identity matching is independent of geocode quality. A missing or rejected map result is
unknown evidence rather than an identity conflict: exact and fuzzy canonical recall still run, and
linking to an existing canonical does not copy substrate geography into the canonical. Geocode
quality remains visible as a review warning alongside the link, create, or defer recommendation.

When a location would otherwise create a canonical but a type-compatible point canonical sits within
50 m, it defers with a `proximity_only` reason instead, so an editor decides whether it is the same
place under another name. Likewise, when an active canonical in a compatible jurisdiction has the
same leading name but matching never offered it (an incompatible type, such as `Broadway` the
street versus a `Broadway` city region, or a canonical that fails its own consistency check), the
create defers with a `same_name_unmatched` reason and suggests that canonical.

A named place, point, or natural canonical fails its self-consistency check only when its
`formatted_address` names another place. A trailing parenthetical note such as
`(LLM natural estimate)` is ignored, and the address may repeat the name (allowing accents,
punctuation, `St.`/`Saint`, and a shorter or longer form such as `Juilliard School`), name a
container from the label (`Houston, TX` for `Colt Stadium, Houston, TX`), or be a street line
(a house number, cross streets, or a street name).

Locations without a safe match may recommend a geography-free canonical. Automatic ingest keeps
that recommendation pending when geography is missing or review-required, and keeps address-like
creation recommendations editorial even when a map result exists. These categories retain
additional policy restrictions:

- private residences;
- roadway spans;
- road and highway intersections;

Intersections and spans never auto-materialize, although they may link to an existing compatible
canonical. Exact and fuzzy candidates for addresses, intersections, and named places must preserve
the street or venue identity rather than resolving only to a containing city or neighborhood.
Political districts use structured district identity when available.

Every extracted location has one terminal disposition: an accepted location or a reason-coded
review row. Explicit structured country, subdivision, postal code, and address precision constrain
resolver results. Rejected, imprecise, and mail-only results do not retain provider identity,
geometry, H3, or cache eligibility; they can still link by identity or produce an editorial create
recommendation.
Recognized country identity comes from its ISO code and does not require resolver geometry.
Unknown country labels remain unclassified rather than inheriting a default country. Address
display values retain their house number and street identity, and point reconciliation does not
merge an address extraction with a named-place extraction.

## Person policy

Person tier-one matching requires an exact normalized name or trusted alias plus affiliation;
title is used by stricter comparison and recall but not by that automatic-link identity. Name
matching strips a multi-token ``Given Family, Title…`` suffix so CSV labels like
``Christine Hines, County Clerk`` still exact-match the bare name ``Christine Hines``. Trusted
alias hits do not also require label equality. Affiliation- or title-only scores cannot alone
clear recall so unrelated peers who share an employer do not drown exact-name candidates. When
recall returns no candidates, policy creates a canonical unless extraction review signals block
materialization. Ambiguous recall, descriptive pseudonyms, first-name-only identities, children,
animals, and non-person extractions defer according to their review metadata.

A match found only through another name the article gives (`Blaxican`, whose real name is `Eric
Jaglicic`) never links on its own. Policy defers with a `matched_other_name` reason that suggests
the entry, and when the AI review picks such a candidate the plan still defers with that
suggestion. Children, animals, and non-person extractions skip this lookup. Once an editor accepts,
the mention's own name becomes an alias on the entry, so later mentions match exactly.

AI-assisted person adjudication can select only from recalled canonicals and must meet the shared
0.9 link-confidence threshold. If it declines every recalled candidate, a new canonical is allowed
only when the extraction review policy permits it. Recall and final link validation exclude inactive
canonicals. Reruns revalidate an existing person link before refreshing machine-written aliases.

## Organization policy

Organization tier-one matching combines normalized name identity with `organization_type`.
Compatible type variants may link; incompatible alias/type matches defer. When recall returns no
candidates, policy creates a canonical; ambiguous recall is offered for review or AI adjudication.
Generated acronyms are recall-only evidence and use separate provenance; they cannot independently
drive exact linking, and collisions defer. Literal acronym labels and editor-accepted aliases remain
trusted identity evidence.

Other names the article gives for an organization (an acronym beside its full name, a former name)
follow the person rule: a match found only through one of them defers with a `matched_other_name`
suggestion, including when the AI review picks that candidate.

AI-assisted organization adjudication is closed-list. The normal link threshold is 0.9; the
explicit compatible-type path uses its separate 0.75 threshold. Name-variant recall may run for
acronyms and multiword names before creating a new canonical. Recall and final link validation
exclude inactive canonicals. Reruns revalidate an existing organization link before refreshing
machine-written aliases.

## Stylebook review

A Stylebook review re-asks open candidates and runs every cleanup check over the whole Stylebook in
one worker job (`worker.substrate.review.run`), in order: candidates, questionable records,
duplicates, mismatches, and geography. Rules settle what they can; the model chosen when the review
started (by default, the previous review's model) answers the rest, batched about ten questions per prompt, and the closed-list and confidence rules
above still apply to its answers. Later reviews skip candidates whose canonicals have not changed
(including an entry suggested through another name the article gives, which is part of the
question) and questions whose shortlist fingerprint already has a cached verdict. Duplicate locations also
include point canonicals at the same spot under different names.

Every recommendation carries an action, a tier, and a source (`review_run`, `ingest`, or
`cleanup_tool`). Tiers are assigned on the server: `confident` at model confidence 0.9 or when rules
decide, `likely` at 0.7, otherwise `needs_review`. Model confidence only backs the tier when the
recommended action is the model's answer; when a check overrides it (for example, a refused link),
the recommendation is `needs_review`. When in doubt, defer: a model answer only creates a new
canonical when it is a confident (0.9) `no_match`. An `uncertain` answer, a link below the link
threshold, or a link a check refuses defers instead. The model also reports `specific_entity`; a mention that
describes a kind of thing ("kosher supermarket", "home") defers instead of creating, and so does a
location row with no location type. A suggestion only repeats the model's answer when the final
plan followed it. Proximity-only matches and recommendations without a
fingerprint are always `needs_review`. Items whose records changed after the review are
flagged `changed_since_review` when read, counted as needing review, and left out of bulk accepts.
Nothing changes until an editor or an outside cleanup tool accepts a recommendation; accepts go
through the same cleanup apply path and action ledger as other cleanup changes.

## Reconciliation and provenance

Canonicalization and article reconciliation are separate controls. Backfield Output's `add_only`,
`smart_merge`, and `replace` policies decide how newly produced domains affect prior
machine-generated mentions. `replace` is authoritative for every emitted domain, including an empty
array: omitted machine associations and their system-extraction occurrences are retired while
editor-added, editor-modified, and non-extraction associations remain. For places, machine geography
is cleared before upsert; for people and organizations, machine associations are pre-cleared the
same way so a partial prior persist can be recovered without wedging the article. Shared substrate
identities remain available to other articles; true orphans are unlinked and removed. When the last
linked substrate for an ingest-only location, person, or organization canonical is disposed or
unlinked, that empty catalog shell is pruned (manual, CSV, bundle, and review-queue rows stay).
Stylebook unlink responses report that prune as ``canonical_pruned`` so the catalog UI can leave the
detail page instead of refetching a row that no longer exists. `smart_merge` and `add_only` retain
their non-authoritative behavior.

Occurrence offsets are optional evidence, not best-effort guesses. Ingest stores `start_char` and
`end_char` only when normalized source text can be mapped back to an equivalent exact article
slice; otherwise the occurrence remains available with null offsets. Review saves replace only
active `user_review` occurrences and preserve evidence from extraction and other source kinds.

Every automatic outcome records structured reasons, including exact identity, fuzzy recall,
materialization, ambiguity, deferral, and AI adjudication. Semantic documents point to substrate
occurrence evidence; canonical identity is resolved through the substrate link at query time.

## Catalog selection

The project's direct Stylebook ownership is authoritative. It is set once when the project is
created, either from an explicit same-organization choice or from the workspace default, and is
not reassigned afterward. Temporary explicit-id and slug parameters remain compatible only when
they identify that same Stylebook; conflicting values are rejected. Backfield Output and
GeocodeAgent inherit the project assignment. Graph writes persist that id on those nodes for
rolling worker compatibility, while completed run snapshots remain unchanged.
