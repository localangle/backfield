# Entity model

Backfield separates story content from entities that can be curated in a
Stylebook.

- `content/` contains story carriers and run-scoped ingest context. An article is
  content, not an entity type.
- `entities/<type>/` contains canonical identity rules, project-scoped substrate
  rows, mentions, and editorial review behavior.

Runtime and package boundaries are described in
[`../../architecture/overview.md`](../../architecture/overview.md).

## Entity registry

The Python registry is
`packages/backfield-entities/src/backfield_entities/registry/entity_types.py`.
Stylebook UI mirrors the same slugs in `src/lib/entityTypes.ts`.

| Type | Slug | Consolidated key | Current support |
|---|---|---|---|
| Location | `location` | `places` | Extract, geocode, ingest, canonical curation, import/transfer, Agate review |
| Person | `person` | `people` | Extract, ingest, canonical curation, import/transfer, Agate review |
| Organization | `organization` | `organizations` | Extract, ingest, canonical curation, import/transfer, Agate review |
| Work | `work` | `works` | Reserved registry entry and UI stubs; no functional API, ingest, canonical, or editorial surface |

Python folders use singular slugs. Pipeline JSON retains product and compatibility
keys such as `places` and `people`. Canonical IDs are UUID strings.

## Substrate and canonicals

A substrate row is a project-scoped instance evidenced by a story. A canonical is
the Stylebook-wide editorial identity to which one or more substrate rows may link.

```text
pipeline output
  → Backfield Output
  → project-scoped substrate row + mentions
  → canonical policy
      → link an existing canonical
      → create and link a canonical
      → leave the row for editorial review
```

Candidate queues contain substrate rows that are not linked to a canonical.
Linking, moving, or unlinking changes that relationship without changing the
canonical's Stylebook-wide metadata and connections.

Canonical policy uses the shared `CanonicalPersistPlan` contract:

- `LINK_EXISTING` links a strong identity match and refreshes aliases.
- `MATERIALIZE_NEW` creates a canonical when policy allows it.
- `DEFER` records review reasons and leaves the substrate row in the queue.

Rules are type-specific. Location identity uses names, types, and available
geography and jurisdiction constraints; absent geography is neutral rather than a
conflict. Person identity uses normalized name and affiliation; title is not part
of the substrate identity fingerprint. Organization policy uses its own name and
organization signals. Projects may use rules-only or AI-assisted canonical
adjudication; model-assisted links must still satisfy the shared confidence
threshold. Candidates come from the shared matcher (`backfield_entities.matching`),
which each type exposes as a `*_match_shortlist` helper; a new type adds its own
shortlist and keeps its identity rules in policy. See
[`canonicalization.md`](../../architecture/canonicalization.md#shared-matcher).

PlaceExtract and GeocodeAgent preserve one terminal row for every extracted
location. Explicit country, subdivision, postal, and address components constrain
resolver acceptance. A postal on the extract without a postal on a thin POI or
admin label is unknown evidence (not a conflict); disagreement is only enforced
when the candidate label asserts a different postal. A rejected or review-required
result retains its reason and audit context but not provider identity, geometry,
H3, or cache eligibility. It can still link to an existing canonical, or recommend
a geography-free canonical for editorial acceptance; automatic ingest does not
create that canonical.
Recognized countries use ISO identity without requiring geometry. An area is linked to a stored
boundary or saved with no geometry, and never gets a bounding box (see
[`boundary-containment.md`](../../architecture/boundary-containment.md#linking-a-place)); unknown country
labels never inherit a domestic default. Address displays must preserve the
structured house number and street, and article-level reconciliation keeps
co-located addresses and named places as distinct extraction identities.

### Sync link commit gate (auto-ingest only)

Before auto-ingest commits a `LINK_EXISTING` plan, a deterministic sync gate
(`backfield_entities.canonical.link_commit_gate`) vetoes obviously wrong pairs
using the same high-precision mismatch helpers as Stylebook cleanup, plus
location type/content sanity. A structural veto (type pair, jurisdiction, district, missing or
inactive canonical, obvious person/organization name mismatch) coerces the plan to
`MATERIALIZE_NEW` when policy allows, otherwise `DEFER`. A location name or content veto
(`content_unconfirmed` when the names agree but a street number or postal code is missing from
the canonical label, `content_sanity_blocked` when the names differ) always defers, and the queue
suggests linking to the refused canonical for an editor to confirm: string checks can block an
automatic link but cannot prove a translation or spelling variant is a different place.
Model adjudication splits the same way (`content_unconfirmed_coerced` and
`content_sanity_coerced`). Vetoes record `sync_link_commit_veto` in
`canonical_review_reasons_json`. Manual Stylebook UI accepts and links are not gated—editors
remain the escape hatch. Name heads keep a comma before a generational suffix, so
`Edward Hines, Jr. VA Hospital` and `Edward Hines Jr. VA Hospital` compare as one name.

Ingest also re-checks rows that are already linked. A broken link (missing or inactive
canonical) is cleared and re-planned. For a link whose substrate name and canonical label
are the same identity, a veto is recorded as `link_gate_veto_retained` in
`canonical_review_reasons_json` and the link is kept; clearing it would mint a replacement
canonical and orphan the old one. A link whose names differ is treated as corrupted and
re-planned. The re-check of a location link does not require the article's street number to
appear on a venue canonical whose address came from the geocoder; new links still do.
Persist functions never overwrite an existing link: `apply_canonical_persist_plan` and
`apply_canonical_persist_plan_review_only` skip a row that another worker or an earlier entry
already linked while the model call ran.

Person mismatch helpers treat dotted initials as equal (`CJ` / `C.J.`), allow a
small nickname map where prefix checks fail (`Tom` / `Thomas`), and rescue links
when the substrate name matches a trusted (non-`substrate_ingest`) alias on the
target canonical. Same-given / different-family pairs (for example Adam Fantilli
vs Adam Henrique) are vetoed before generic name-overlap rescue; generational
suffixes and surname particles do not create false conflicts.

Location mismatch helpers compare names after folding accents, apostrophes, and
spelling variants (`Theatre` / `Theater`, `Saint` / `St.`), and rescue a link when
the substrate name matches a trusted alias on the target canonical. Trusted
aliases are catalog-editorial ones plus those written by a cleanup merge
(`stylebook_cleanup_merge`, including accepted review recommendations) or by the
retired AI review (`stylebook_cleanup_ai_review`, still trusted on existing rows); aliases written
by `substrate_ingest` are not trusted. A trusted exact alias can satisfy the named
place-head check during cache resolution, adjudication, and sync commit; it does
not bypass canonical self-consistency, type, or jurisdiction checks. Routine
ingest refreshes never downgrade a trusted alias back to `substrate_ingest`, and
merging locations moves every source alias and the removed canonical label to the
survivor as trusted aliases (aliases the survivor already holds are left as they were),
and moves source metadata (a conflicting value for the same metadata type refuses the
merge). If the survivor has no geometry, the merge also carries over the source's
geometry and missing address/jurisdiction fields; if both have geometry, the survivor
keeps its own unless the caller chooses the source's, and the merge result reports the
source geometry it did not use. Connections move to the survivor before relinking, so
pruning the source cannot close them. A location merge never depends on the recorded
place kind: kinds are often wrong, and the person or agent reviewing the pair decides. The
one refusal is two labels that name different kinds of political district (a judicial
subcircuit and a congressional district), which are different jurisdictions that share a
number. Before an alias exists,
an exact street address or point can corroborate
an expanded name only when its shorter named-place head is the same trailing
three-or-more-word identity (for example, an added person's full name);
co-located child venues and places with unrelated names remain distinct. This trust also
applies to the "Potential mismatched places" list and
does not change which canonicals are protected from pruning. The list additionally
hides plain variants of the same name (words run together, or one name holding
every meaningful word of the other for comparable place types); the sync gate
does not use that looser rule, because `Lincoln Park` is a word subset of
`Lincoln Park Zoo`.

AI-assisted adjudication returns a strict structured payload (`decision`,
`canonical_id`, finite numeric `confidence`, `same_identity`,
`conflicting_identity_evidence`). Rationale is audit-only. A `link_existing`
decision requires `same_identity=true` and `conflicting_identity_evidence=false`;
invalid or contradictory JSON is rejected (one corrective retry) and never
commits from prose alone.

### Alias provenance for exact match

Exact-alias lookups used for tier-1 / exact-identity autolink ignore
`substrate_ingest` aliases (`trusted_alias_only=True`). Editorial provenances
such as `stylebook_ui_accept`, `stylebook_ui_link`, and `stylebook_ui_import_csv`
still count. Organization aliases explicitly approved by the two-reader
maintenance process use `stylebook_agent_organization_maintenance` and also
count; generated acronyms and unreviewed ingest aliases do not. Person name
keys strip a multi-token ``Name, Title`` suffix so title-glued CSV labels still
exact-match bare names. Ingest aliases may still
appear in fuzzy recall for LLM adjudication; autolink-tier fuzzy scores and the
sync commit gate must not treat machine aliases as identity evidence alone.
Affiliation- or title-only bonuses cannot alone clear person recall.

An exact location alias is a candidate set, not a first-row winner. Linking
requires one active, compatible, self-consistent survivor; multiple survivors
defer. Organization acronyms generated from a long name use
`generated_acronym` provenance and are recall-only evidence. Literal canonical
acronym labels and editor-accepted aliases remain trusted.

The `duplicate-locations` v2 finder also creates review edges when one active
canonical's label is a trusted alias of another active canonical. This detects a
record that was recreated after an earlier merge or reviewed link even when its
label differs too much for ordinary duplicate-name similarity. The edge is a
review signal, not an automatic merge: branches, campuses, rooms, child venues,
and institution/building pairs can share addresses or historical aliases and
still require identity adjudication.

Neighborhood and other admin proper-name rows also require a compatible leading
placename head so distinct named areas cannot share identity. Stylebook-derived
substrate `external_id` values for fine-grained and admin location types include
a normalized name suffix so a poisoned candidate UUID cannot collapse distinct
places onto one substrate row. Already-linked ingest paths re-validate before
alias refresh; see the sync link commit gate above for when a failing link is kept or re-planned.

Organization duplicate review compares active canonicals only. Its bounded
label variants include a compact punctuation-and-spacing form for labels of at
least eight characters, so `350 Chicago` and `350Chicago` reach review; that
variant is candidate evidence, not an unattended merge rule. The organization
catalog list likewise defaults to active canonicals. API callers may request
`status=inactive` or `status=all` when auditing retained history.

## Evidence and editorial scope

Mentions and linked substrate rows are project evidence. Canonical details,
aliases, metadata, and connections belong to the Stylebook. This distinction is
reflected in API query parameters and UI filters:

- filtering by project narrows evidence;
- editing canonical metadata or connections affects the Stylebook identity;
- editing a story row from Agate review affects that story's substrate evidence and
  does not silently rewrite the canonical.

Location catalog geography can be copied onto selected linked saved places from Stylebook.
That override stays on the saved-place row (including PostGIS and H3) so article geo-search
follows the catalog shape. The next ingest of the same geocode finds the existing row by
identity fingerprint and keeps the editorial geometry.

A shape that an editor draws on a saved place (`PATCH /v1/locations/{id}/geometry`) is protected in
the same way. The mark is `geometry_editorial_override` in `source_details_json`:

- **The editor saves a new shape.** The place gets the mark. A save of the shape that the place has
  already does not set it.
- **The geocoder rejects the place, or finds no shape.** The place keeps the shape and the mark. The
  status can still change to `needs_review`.
- **The editor clears the shape.** The mark goes away, so a later story that finds the place can
  bring the geocoder's shape. This is also how an editor gives a place back to the geocoder.
- **A boundary load removes the outline of a linked place.** The mark goes away with the shape.

The mark protects a saved place that a story finds again. When a story runs again and it is the only
one with the place, its `replace` policy, or a new result without the place, can delete the saved
place and its shape.

An older version did not set the mark when an editor drew a shape. A later story can still replace
such a shape. To protect one, change its shape and save it. No column records who wrote a shape. But
for a place that has its own shape and no `boundary_id`, `identity_fingerprint` is a hash that
includes the shape of the story that last set the identity of the row. When the hash of the row's own
values is the same, the row has that shape, and no other drawn shape can be lost. When it differs, a
person must look: an edit of the name or the address changes it too, and so does the replacement of
an old street box by a line.

A place that is linked to a stored boundary has a `boundary_id` and no shape on its row. Read the
shape of a place with `backfield_entities.geo.place_shape`, never from `geometry` or `geometry_json`
alone; see [boundary containment](../../architecture/boundary-containment.md#the-shape-of-a-linked-place).

Every stored geometry has a `geometry_kind` on its row: `boundary`, `viewport_box`, `llm_box`,
`caller_box`, or `line`. A point has no kind (NULL). An LLM estimate is always `llm_box`. A
rectangle that an editor draws, on a Stylebook record or on a saved place, is `caller_box`. The kind is set when the row is written.
Rows that existed before the column was added have no kind until the backfill runs. It needs a
database that has the migration `banner_010_cache_boundary`, and stops without a change on an older
one. To run it, set `BACKFIELD_DATABASE_URL_DIRECT` and run `uv run python -m backfield_entities.geo.geometry_kind_backfill`.
It is re-runnable: a second run changes no row. It never overwrites a label that is already set,
and each write is guarded, so a concurrent write wins. Stop stylebook edits only if you need an exact
count; the guard already protects those rows.

Occurrence offsets are written only for a normalization-equivalent article slice.
When whitespace or encoding artifacts cannot be mapped back exactly, the evidence
text remains but its offsets are null.

Backfield Output's `replace` policy is authoritative for machine extraction,
including an emitted empty list: omitted article associations and their
`system_extraction` occurrences are retired. Editor-added, editor-modified, and
non-extraction associations are preserved, as are substrate identities still
used by other articles.

## Canonical connections

Connections are directed Stylebook relationships. Manual connections require a
human-readable description, a normalized nature, or both. Automatic inference is
description-first, includes quote-backed evidence, and only writes sufficiently
confident relationships.

Supported inferred families include person–organization, organization–location,
person–location, person–person, and organization–organization. Open-edge identity
is Stylebook-scoped (endpoints + nature). Merging a canonical rewires open
connections to the survivor; deleting a canonical soft-closes open connections
that reference it. Existing orphans can be repaired with
`backfield repair orphan-connections` (see
[`knowledge-graph.md`](../../architecture/knowledge-graph.md)).

## Creating and transferring canonicals

Canonicals can be created manually, imported, or transferred in an organization
Stylebook bundle:

- locations import from GeoJSON (standalone create writes both `geometry_json` and PostGIS
  `geometry` so bbox / geo-search work);
- people and organizations import from CSV;
- bundle transfer includes location, person, and organization canonicals, aliases,
  project-scoped metadata, and connections whose endpoints are included.

Bundle import assigns new canonical IDs and resolves project-scoped data by project
slug or explicit mappings. It does not transfer substrate rows, candidate state,
geocode cache, semantic embeddings, or activity logs.

For the cross-layer implementation pattern, use
[`implementation.md`](implementation.md).
