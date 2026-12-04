# Ingestion and canonicalization issues: Q4 2023 batch

Status: findings and proposals. Nothing here is implemented. Counts come from the dev database
after one full-quarter run and will drift as cleanup runs.

This report lists the ingestion and canonicalization defects found in one quarter of new data. For
each defect it gives the evidence and a short proposal for fixing it at ingest, so cleanup does not
have to keep paying for it. It extends the "prevention" table in
[`stylebook-cleanup-toolkit.md`](stylebook-cleanup-toolkit.md) (stream 1); the last section maps
each finding to that table.

## Scope and method

- **Batch:** 6,041 articles published 2023-10-01 to 2023-12-31, ingested in one run into a Stylebook
  that already held earlier quarters.
- **"New"** means a canonical created during that run: 7,022 people, 3,814 organizations, 2,205
  locations. "Orphan" means a canonical with no substrate row linked to it (no mentions at all).
- **Method:** SQL over `substrate_*` and `stylebook_*_canonical`, the `canonical_review_reasons_json`
  audit trail, the worker log, and re-running `sync_link_commit_blocked` against live links. Duplicate
  analyses used exact-label, normalized-label, and geometry-distance comparisons.
- **Not covered:** extraction recall and precision (no ground truth), geocoder accuracy beyond
  structural checks, and relations.

## Summary

| # | Issue | Size in this batch | Fix at |
|---|---|---|---|
| 1 | Empty twin canonicals: a substrate row is linked again, orphaning its previous canonical | 405 orphans (161 people, 86 organizations, 158 locations); 97 / 212 / 160 exact-label duplicate groups made only of new canonicals | Persist step |
| 2 | The ingest link gate rejects links to canonicals it just created, so every later article mints another | 109 of 7,473 linked locations (1.5%) fail the gate against their own canonical; explains at least 82 of the 158 location orphans | Gate |
| 3 | Label normalization misses punctuation, `The`, and suffix variants | 136 organization pairs and 16 people pairs equal after folding | Match key |
| 4 | Neighborhood qualifiers in place names split one place into many | 139 same-place pairs (about 120 canonicals) differing only in qualifier | Extraction and match key |
| 5 | Sub-city places are named by the city only | 15 new canonicals labelled just "Chicago, IL" that are really neighborhoods, transit lines, and estimated regions | Extraction and identity |
| 6 | Junk entities | About 70 single-token people (handles, stage names), about 27 collective-noun organizations | Extraction filter |
| 7 | Duplicate and empty articles | 50 duplicate story pairs; 746 newscast stubs and 278 other very short articles | Article intake |
| 8 | Large review queues with structured causes | 936 pending links; 1,631 waived address rows under a misleading reason | Policy |

Issues 1 and 2 are the most valuable to fix first. They are bugs, not judgment calls, and together
they produce most of the exact-label duplicates.

## 1. Empty twin canonicals (lost update on relink)

**Evidence**

- 405 new canonicals have no linked substrate row: 161 people (2.3% of new), 86 organizations
  (2.3%), 158 locations (7.2%).
- Of the 158 location orphans, 134 have a live canonical with the same label.
- The worst cases are one substrate row linked again and again within one run. Substrate row
  9071 ("Music Box Theatre, North Side, Chicago, IL") has 11 canonicals created between 18:58 and
  20:35; the first 10 are empty and only the last is linked. "Ascension Cemetery, Libertyville, IL"
  has 9 (8 empty). Each canonical carries the same label twice as aliases.
- Exact-label duplicate groups made only of new canonicals: 97 location groups, 212 people groups,
  160 organization groups.
- People exact-label pairs (at least one new, 602 pairs) split into 316 with different context, 167
  with context on one side only, 78 with the same affiliation, and 41 with the same title. Most of
  the same-affiliation pairs involve an empty orphan, so they are race losers, not ambiguous
  people.

**Cause.** Two paths re-run canonicalization on a substrate row that is already linked, and both end
in `materialize_new_canonical_and_link`, which overwrites the link without checking it.

- **Stale plan after the model call.** The handlers plan from an unlinked row, release the database
  lock for the model call, then relock and apply. After relocking, the location handler checks that
  the row's identity is unchanged, but none of the three handlers check whether another worker has
  linked it in the meantime. See `apps/worker/src/worker/substrate/entities/location/handler.py`
  (the loop after `relock_in_id_order`), and the equivalent loops in the person and organization
  handlers. This is the "pending-with-link lost updates" row in the toolkit table.
- **Gate clear and re-plan.** Covered by issue 2.

**Proposal**

1. After relocking and before applying a plan, return early if the row already has a link. Keep the
   link, record the mention, and drop the plan. Apply it in all three handlers.
2. Make the persist function itself refuse to overwrite an existing link (`materialize_new_...`
   and `link_to_existing_...` raise or no-op when the row is already linked to a different active
   canonical). This is the backstop for any path the first change misses.
3. Serialize minting per (Stylebook, type, normalized label) with an advisory lock and a re-check
   inside it, so two rows with the same label cannot both mint.
4. Add a post-run integrity check: orphan canonicals created by ingest should be zero. Cleanup can
   delete the existing 405 safely because they have no mentions.

## 2. The link gate rejects links the pipeline just made

**Evidence**

- Re-running the ingest gate against the current links of 7,473 locations touched in the run, 109
  fail against their own canonical: 64 `content_sanity_blocked` and 45 `canonical_self_inconsistent`.
- In the worker log, warnings "Linked location id=… fails commit gate; clearing FK and re-planning"
  show the same row ids repeatedly (for example row 9071 and row 49903).
- 82 of the 158 location orphans share a label with a canonical that now fails the gate. This is a
  lower bound because the check ran without the article's geocoding entry.
- 48 pending locations carry `sync_link_commit_veto`.
- Of the 109, 64 fail only because the article gave a street number ("3219-21 S. Morgan St.")
  while the venue canonical's label and geocoder address ("Co-Prosperity Sphere, Near South Side,
  Chicago, IL, USA") have no house number. The names are identical. Other examples: "Bottom
  Lounge", "The Brown Elephant", "Ragstock", "Stella's Diner". The other 45 are
  `canonical_self_inconsistent`: the canonical's own label and non-numeric address head disagree
  ("Village Hall, Tinley Park" against "Tinley Park Village Hall"; "Garfield station" against
  "Garfield Red Line station"), or the geocoder resolved a business to a street intersection
  ("Spaceshift", "Lula"). These are examples; I did not classify all 45.

**Cause.** `sync_link_commit_blocked` runs on every already-linked row each time an article mentions
it. When it rejects, the handler clears the link and re-plans, which mints a new canonical (issue
1), which will fail the same check next time. The gate was designed to veto bad new links, not to
re-judge links the pipeline made itself.

**Proposal**

1. Do not run the gate on a row whose link was made by ingest and has not changed. Run it when a
   link is created or when the row's geocode changes.
2. When the gate rejects an existing link whose substrate name matches the canonical label, keep the
   link and record the veto (`link_gate_veto_retained`). Do not clear it and mint a replacement. A
   row cannot be pending while linked, so this does not add to the pending queue. Links to a
   missing or inactive canonical, or whose names differ, are still cleared and re-planned.
3. Do not require the article's street number on a venue canonical when re-checking an existing
   link with an identical name. New links keep the requirement so same-name branches stay apart.
4. Keep `canonical_self_inconsistent` as a check on new canonicals before they are created, so a
   canonical that would fail its own gate is routed to review instead of materialized.

## 3. Label normalization misses common variants

**Evidence** (exact match fails, a loose key matches)

- Organizations: 136 pairs, 128 with mentions on both sides. Examples: "The Goodman Theatre" and
  "Goodman Theatre"; curly and straight apostrophes in "O’Hare Noise Compatibility Commission";
  a serial comma ("Zoning, Landmarks and Building" versus "Zoning, Landmarks, and Building");
  "Illinois Bell Telephone Co." and "… Company"; "OverTheCap" and "Over The Cap";
  "#StopShotSpotter Campaign" and "Stop ShotSpotter Campaign".
- People: 16 pairs. Examples: "AJ Thomas" and "A.J. Thomas"; "Anthony Johnson Jr" and "Jr.";
  "Katonja Webb-Walker" and "Webb Walker"; "Brian DePalma" and "Brian De Palma"; curly and straight
  apostrophes ("Mike O’Connell").
- Nicknames: 18 new people have a quoted nickname in the label ("Earvin “Magic” Johnson"); 7 of them
  already have a plain "First Last" twin.

**Proposal.** Define one match key per type and use it for exact recall, the uniqueness check in
issue 1, and alias lookup:

- Fold curly to straight quotes, remove punctuation, collapse whitespace, strip a leading `The`, and
  strip a leading `#`.
- Organizations: drop trailing legal suffixes (Co, Company, Inc, LLC, Corp) and ignore a serial
  comma. Treat joined and split camel-case words as equal only through the key, not by rewriting
  labels.
- People: remove quoted nicknames from the key, drop `Jr`, `Sr`, `II`, `III` only when the other
  side has no conflicting suffix, and ignore dots in initials.

Keep the original text as an alias so searches still find it.

## 4. Neighborhood qualifiers split one place into many

**Evidence**

- 139 pairs of place canonicals (about 120 canonicals) share the same name and city, sit within 250 m
  of each other, and differ only in the qualifier: "Music Box Theatre, Chicago" and "…, Lake View",
  "…, North Side", "…, Near North Side", "…, Wrigleyville", plus a street-address variant. "Whole
  Foods, Englewood" and "Whole Foods, Near South Side". "Standard Club, The Loop" and "Standard Club,
  Downtown".
- The extraction model's neighborhood often disagrees with the geocoder's community area
  ("Andersonville" against "North Side"; "Bridgeport" against "Near South Side"), so one place gets
  several labels across articles.
- Same-label location pairs more than 1 km apart (137) are mostly legitimate chains (Starbucks, Pet
  Supplies Plus) and need an address to identify, not a name.

**Proposal**

1. Treat the qualifier between the name and the city as a hint, not part of identity. For recall, key
   place candidates on (normalized name head, city) and break ties with geometry (within about
   250 m) before asking the model.
2. When two candidates share a head and city and are within the distance threshold, link instead of
   minting. Keep the model's qualifier as an alias.
3. For chains, require a street address or a close geometry match; never merge on name alone.
4. Longer term, ask the extraction step for the venue name and the address separately instead of
   free-form "Name, Neighborhood, City, ST".

## 5. Sub-city places named by the city only

**Evidence**

- 15 new canonicals have the label "Chicago, IL" but their address says otherwise: 11 `region_city`
  ("Blue Line", "Orange Line", "Green Line", "Black Belt", "Near West Side", "Near North Side",
  "Stockyards", "Museum Campus", "The Loop (region estimate)", and others), 3 `neighborhood` (Irving
  Park, Jefferson Park, Washington Heights), and 1 `political_district`.
- They exist because the substrate name is "Chicago, IL" with a sub-city type, so the identity is the
  city name, while the geocode result is the real descriptor. The canonical then has the city's
  label and a neighborhood-sized shape.
- Related: 88 new canonicals are "region estimates" (62 `region_city`, 19 `region_state`, 4
  `region_national`, 3 `political_district`), and many natural features are model-estimated polygons
  ("Lake Erie, US (LLM natural estimate)"). These are not wrong, but they sit beside real records for
  the same places.

**Proposal**

1. Build the substrate identity from the descriptor as well as the city, so "Blue Line, Chicago, IL"
   and "Chicago, IL" are different rows.
2. Block materialization when a sub-city type would get a label identical to a city canonical's
   label; route to review or relabel from the geocode result.
3. Mark estimate-based canonicals (`region_estimate`, `natural_estimate`) with a flag and exclude
   them from automatic linking to real records.

## 6. Junk entities

**Evidence**

- People: 71 single-token labels. Some are mononyms (Stormzy, Awkwafina) and should stay. Others are
  social handles (`cubanrican71`, `mjmolinare`, `gailog`, `TashaK`, `PLamRecruiting`) or first names
  only. Another 471 people substrate rows have a one-word name.
- Organizations: about 27 collective or generic nouns became canonicals ("churches", "newspapers",
  "labor unions", "restaurants", "mosques", "federal regulators", "local police departments",
  "mainstream media", and "September"). 25 of the 3,814 new organizations start with a lowercase
  letter.

**Proposal**

1. Add an ingest filter for organizations: a plural common noun, or a label that starts in lowercase
   without a known brand pattern, is recorded as a mention but not materialized.
2. For people, reject handles (digits mixed with letters, no space, no capital pattern) unless
   extraction marked a stage name. Keep first-name-only rows pending (already done: 246
   `first_name_only`).
3. Add a short instruction to the extraction prompt to exclude generic groups and months.

## 7. Duplicate and empty articles

**Evidence**

- 50 pairs of articles share a headline and publication date with different external ids and URLs;
  texts differ slightly. Each pair double-counts mentions.
- 746 articles are 80-character audio newscast stubs ("WBEZ Newscast for …"), and 278 others are
  under 500 characters. In total 1,024 articles (17%) are under 500 characters. 37 stubs produced a
  "Chicago, IL" location mention from the boilerplate.
- 1,292 articles have no people, 1,661 have no locations, and 19 have no entities of any type.

**Proposal**

1. At article intake, skip or flag articles with fewer than a minimum number of characters (start
   with 200) so they do not reach the extraction model. Make the threshold a project setting.
2. Detect likely duplicates by (normalized headline, publication date) and flag instead of
   silently ingesting twice; let the project choose to skip or merge.

## 8. Review queues and waived rows

**Evidence**

- 936 substrate rows are pending: 578 locations, 290 people, 68 organizations. Top reasons:
  `ambiguous_canonical_match` (510 locations), `geocode_quality_warning` (392), `first_name_only`
  (246 people), `borderline_organization_boundary` (68), `ambiguous_organization_canonical_match`
  (41), `sync_link_commit_veto` (48).
- 1,631 location rows are `waived` with the reason `private_place_or_residence`, but the types are
  address (1,145), intersection (261), street (190), span (28), and highway intersection (7). These
  include businesses and public intersections, so the reason code is misleading.

**Proposal**

1. Rename or split the waive reason: `address_not_canonicalized` for address-like types, keeping
   `private_place_or_residence` only for actual residences.
2. After issues 1 to 4 are fixed, re-measure `ambiguous_canonical_match`. Many of those rows are
   probably caused by the duplicate canonicals that make a match ambiguous.
3. Leave the remaining pending rows to the cleanup toolkit; ingest already records structured
   reasons it can read.

## Mapping to the toolkit prevention table

| Finding | Toolkit stream 1 entry |
|---|---|
| 1. Empty twins | Parallel ingest minting duplicates; pending-with-link lost updates (confirmed, with a measured size and a second mechanism, issue 2) |
| 2. Gate loop | Gate false positives (confirmed; new detail: it re-judges its own links and mints on rejection) |
| 3. Normalization | Normalization differences (confirmed; apostrophes, suffixes, serial commas, `The`) |
| 4. Qualifiers | New: neighborhood qualifier fragmentation |
| 5. City-only names | Region estimates beside real records (related); the city-only identity is new |
| 6. Junk entities | Junk candidates (confirmed for organizations; handles for people are new) |
| 7. Articles | New: article intake, not an entity issue |
| 8. Queues | Ambiguous exact match deferring (re-measure after fixes) |

Not examined here: invented state suffixes and district keys. New canonicals had no JSON-only
geometry (the older 1,099 remain for cleanup).

## Suggested order

1. Issue 1 steps 1 and 2 and issue 2 steps 1 and 2. They are small, they remove most orphans, and
   they stop the gate from minting.
2. Issue 3 and the minting lock from issue 1: one shared match key.
3. Issue 4 and 5: identity and recall changes for places; these need a test set from the pairs listed
   here.
4. Issues 6 and 7: filters and intake checks.
5. Re-run a quarter on a copy and compare orphan counts, duplicate groups, and pending rows against
   this report.

## Reproducing the counts

The queries were ad hoc and are not kept in the repository. The main definitions are:

- New canonical: `created_at` at or after the run start.
- Orphan: no `substrate_<type>` row with `stylebook_<type>_canonical_id` equal to the canonical id.
- Gate failures: call `sync_link_commit_blocked(..., entry=None)` for each `linked` substrate
  location updated during the run, against its current canonical.
- Normalization pairs: compare labels after lowercasing, removing a leading `the`, stripping legal
  suffixes, and removing non-alphanumeric characters.
