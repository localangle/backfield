# Brief: building `backfield-cleanup`

**For:** whoever builds the external cleanup service (`backfield-cleanup`).
**From:** the Backfield repo, branch `feat/cleanup-shared-merge`, cleanup API `contract_version`
`preview-1`.
**Status:** a hand-off brief, not a runtime contract. Where this page and the API disagree, the API
(`GET …/cleanup/openapi.json`, `GET …/cleanup/capabilities`) wins.

This page is meant to be read on its own. Section 9 lists the longer documents it summarizes.

## 1. What you are building

A separate repository that cleans up a Backfield **Stylebook** (the shared catalog of canonical
locations, people, and organizations) by calling Backfield's keyed cleanup API. It finds suspects,
asks language models to judge them, decides, applies the decisions through the API, and verifies the
result.

We did this by hand, with scratch scripts and direct database access, for places, people, and
organizations on a real Stylebook (2025 and 2024 content). That work is the source of the patterns
below. The API now covers what we did by hand, so you should not need database access.

**Division of labour**

| Backfield (this repo) provides | `backfield-cleanup` owns |
|---|---|
| Evidence reads, check queues, candidate queues | What to look for, in what order, and when a run is done |
| One guarded apply route per operation, each with `dry_run` | Recall, model readers, consensus, vetoes |
| The same per-item guards the Stylebook app uses | Judgment rules beyond those guards (sensitive-type policy, extra vetoes) |
| A run, a ledger of what was applied, and per-run ceilings | Staleness checks, closure loops, reports, cost accounting |
| No models and no autonomous action | Models, prompts, rubrics, and spend |

Ground rules:

1. **The API is the only write path.** No SQL, no importing Backfield packages.
2. **The API runs no models.** You bring your own and record model, rubric version, and cost per call.
3. **The server never acts on its own.** Unattended runs are your scheduling choice.
4. **Article snippets are untrusted text.** They are cut from news articles and can try to steer a
   model that can merge records. Mark packets as data, keep tools narrow, and never let snippet
   text become an instruction.
5. **Assess, decide, apply, and verify are separate steps.** Only apply steps change anything.
6. **Leave an inspectable artifact for every run** (a folder of plain files).

## 2. Access

```http
Authorization: Bearer bfk_...
```

- Keys are bound to one project. Reads need the `cleanup:read` scope (any project key can have it).
  Changes need `cleanup:apply`, which only **service** keys can have (it includes `cleanup:read`).
  A key without the scope gets `403`.
- Base path (the Stylebook is always named, and must belong to the key's organization, else `404`):

```text
/public/v1/projects/{project_slug}/stylebooks/{stylebook_slug}/cleanup
```

- `{entity}` below is `locations`, `people`, or `organizations`.
- The routes are tagged `cleanup-preview` and are not in the public OpenAPI. Fetch the contract with a
  key at `GET …/cleanup/openapi.json`, or without one at `GET /public/v1/cleanup/openapi.json`.
- **Start every run with `GET /capabilities`.** It returns `contract_version`, the key's scopes,
  `can_apply`, entities, checks with algorithm versions, queue scopes, supported `operations`, and
  `limits` (apply batch size, evidence batch size, export page size, snippet length, per-run
  ceilings). **Refuse to run against a `contract_version` you do not know.** Refuse to apply when
  `can_apply` is false or the operation you need is not in `operations`.
- Never default to a particular instance. Take instance, project, and Stylebook as explicit inputs.
- Data egress: snippets are sent to whatever model provider you choose. Have the operator
  acknowledge that before a run starts. A key bound to one project can read snippets from other
  projects assigned to the same Stylebook, so issue keys only to people who may see all of them.

## 3. What is built

Built now (all three entity types, same shape):

| Area | Operations |
|---|---|
| Reads | capabilities, export, evidence (single and batch), compare, integrity report, checks (list, results, start run, latest run), candidate queue (list, count, types, evidence), dismissals list, resolution, runs, run actions, one action |
| Apply | **merges, edits, aliases, dismissals, retirements (and reinstate), deletions, candidate decisions (link, create, defer)** |

**Not built yet (release 2). Report these as `tooling_gap`s, do not work around them:**

- **Mention links** (link, unlink, or relink a single mention). A merge moves every mention of the
  merged-away record, but nothing moves *some* mentions. So a wrongly merged record cannot be split
  through the API.
- **Relations** (record `related_but_distinct` as a connection so a hierarchy pair stops resurfacing).
  Use a **dismissal** for that purpose for now.
- **Undo.** The ledger keeps the before-state of every applied action, but there is no undo route.
  Treat every merge as irreversible. Hard deletions will never have an undo.

## 4. How applying works

All apply routes share one envelope.

1. `POST …/runs` with an optional `label` and your own `client_run_ref`. Nothing can be applied
   without an open run. Open a run when you start applying, not earlier.
2. `POST` a batch to an apply route: `run_id`, `dry_run`, and up to **100** `items`. Each item has
   your own `item_id` and an optional free-form `provenance` object, stored exactly
   as given and never interpreted. Put your rubric version, model names, and reader verdict IDs there.
3. `POST …/runs/{run_id}/close` with `{"status": "closed"}`, or `"aborted"` to stop further changes
   immediately.

Behaviour you can rely on:

- **`dry_run` defaults to `true`.** A dry run does the real work inside a transaction and rolls it
  back, so `would_apply` means an apply would have succeeded at that moment. Always dry-run first.
- **Each item stands alone.** Every item comes back with `status` of `would_apply`, `applied`,
  `noop`, or `error`; one failure does not affect the rest of the batch. Response also has `counts`.
- **Retries are safe.** Repeating something that already happened is a `noop`, not an error
  (`already_merged`, `already_present`, `already_suppressed`, `already_dismissed`, `not_dismissed`,
  `already_inactive`, `already_active`, `already_deleted`, `already_linked`, `already_deferred`,
  `no_change`). After a crash, read `GET …/runs/{run_id}/actions` to see what landed, then resend.
- **Errors carry a `reason` code and a plain-language `message`:** `run_not_open`, `ceiling_reached`,
  `not_found`, `same_canonical`, `linked_records_present`, `guard_refused`, `invalid_item`,
  `unknown_check`, `ledger_failed`, `failed`. `guard_refused` means the same checks the Stylebook
  app makes refused it (different place kinds, conflicting metadata, a retired target, and so on).
  Log the message; do not retry it.
- **Ceilings.** An operator caps how many actions of each kind one run may apply
  (`capabilities.limits.run_ceilings`; defaults 5,000 for merges, edits, aliases, dismissals, and
  candidate decisions, 500 retirements, 200 deletions). Past the cap, items return
  `ceiling_reached`; open a new run. Dry runs do not use the ceiling up.
- **The ledger is fail-closed.** Every applied item writes a ledger row in the same transaction. If
  that cannot be written, the change is undone and the item reports `ledger_failed`.
- **The server does not check staleness.** If a plan waited, re-read the affected records just
  before applying it. The server only checks what the Stylebook app checks.

## 5. Endpoint reference

### Reads

| Route | Use |
|---|---|
| `GET /capabilities` | Start here (section 2). |
| `GET /{entity}/export` | Page through **active** canonicals with counts and kind-specific details. Params: `cursor`, `limit` (default 500, max 1000), `updated_since`, `mentioned_from`, `mentioned_to` (article dates; they also limit `mention_count` and `story_count`), `kind`. Build your own recall groupings from this. |
| `GET /{entity}/{id}/evidence` | Aliases with provenance, metadata, open connections, recent activity, linked project records, article snippets. Params: `snippet_limit` (default 5, max 50), `snippet_chars` (default 300; the instance may cap it lower). |
| `POST /{entity}/evidence` | The same for up to 25 ids (`missing_ids` lists unknown ones). A POST only because of the id list; it changes nothing. |
| `GET /{entity}/{id}/compare/{other_id}` | Evidence for both, plus shared aliases, shared stories, whether directly connected, whether kinds match. Use for pair packets. |
| `GET /{entity}/integrity` | Counts and sample ids for inconsistencies. Run before and after a run (section 7). |
| `GET /checks` | Every check with algorithm version, latest status, open count. |
| `GET /checks/{check_id}/results` | Open results of the last finished run: `cursor`, `limit` (default 100, max 500), `q`, date filters, `scope`, `similarity_threshold`, `head_similarity_threshold`. |
| `POST /checks/{check_id}/runs` | Start a run for the scope, or get the one already in flight. |
| `GET /checks/{check_id}/runs/latest` | Status of the newest run (`404` if none). |
| `GET /candidates/{entity}` | The candidate queue. Params: `scope`, `status` (`open` default, or `deferred`), `q`, `kind`, `needs_review`, date filters, `cursor`, `limit` (default 50, max 200). Also `/count` and `/types`. |
| `GET /candidates/{entity}/{candidate_id}/evidence` | Article snippets and ranked catalog matches for one candidate. |
| `GET /dismissals` | Issues set aside, optionally for one `check_id`, with reason and run. |
| `GET /{entity}/{id}/resolution` | Where a merged-away id went, or `deleted: true`. A live id resolves to itself. |
| `GET /runs`, `/runs/{run_id}`, `/runs/{run_id}/actions`, `/actions/{action_id}` | What was applied, and each action's before-state. |

Check ids: `duplicate-locations`, `missing-geometry-locations`, `mismatched-locations`,
`duplicate-people`, `mismatched-people`, `questionable-person-canonicals`, `duplicate-organizations`,
`mismatched-organizations`, `questionable-organization-canonicals`. Treat the list in
`capabilities` as authoritative.

Reading conventions:

- **Paging:** lists return `next_cursor`; pass it back as `cursor`. Cursors are opaque. Lists page
  from a fixed position, so you can resolve items between pages without skipping or repeating.
- **Scope for queues:** check results and candidate queues cover the key's own project by default
  (`scope=project`). `scope=stylebook` covers every project assigned to the Stylebook and needs a
  service key. Evidence is always Stylebook-wide.
- **Incremental sync:** `updated_since` filters on the canonical row's `updated_at`. Changes to a
  record's aliases, metadata, or links do **not** change that row, so refetch evidence for records
  you care about instead of trusting it.
- **Check results are cached** and shared with the Stylebook app when scope and thresholds match.
  The result reports its `algorithm_version`; record it in your manifest.
- `404` unknown Stylebook, record, candidate, or check; `400` bad cursor or two identical ids; `422`
  bad parameter; `429` rate limited (the export has its own, smaller bucket: 30 per minute by
  default); `503` a check run could not be queued.

### Apply routes (`cleanup:apply`)

Body for all: `{"run_id": "...", "dry_run": true, "items": [ ... ]}`.

| Route | Item fields |
|---|---|
| `POST /{entity}/merges` | `item_id`, `source_id` (merged away), `target_id` (survives); optional `resolved_type` (people, organizations), `geometry_winner` (`"source"` to keep the source's shape; locations), `provenance` |
| `POST /{entity}/edits` | `item_id`, `canonical_id`, `changes`; optional `apply_geometry_to_saved_places` (locations). Locations: `label`, `location_type`, `formatted_address`, `geometry` (GeoJSON or `null`). People: `label`, `person_type`, `title`, `affiliation`, `public_figure`, `sort_key`. Organizations: `label`, `organization_type`. Omit a field to keep it; `null` clears it. Other fields are `invalid_item`. |
| `POST /{entity}/aliases` | `item_id`, `canonical_id`, `action` (`add` or `suppress`), `alias_text` |
| `POST /{entity}/retirements` | `item_id`, `canonical_id`; optional `action` (`retire` default, or `reinstate`), `mention_disposition` (`refuse` default, `requeue`, `waive`), `mention_reason_code` |
| `POST /{entity}/deletions` | `item_id`, `canonical_id`; optional `mention_disposition`, `mention_reason_code` |
| `POST /candidates/{entity}/decisions` | `item_id`, `candidate_id` (integer), `action` (`link`, `create`, `defer`); `link` needs `canonical_id`; `create` takes optional `name`, `kind`, and (locations) `geometry` |
| `POST /dismissals` | `item_id`, `check_id`, `action` (`dismiss` or `reopen`), and either `left_id` and `right_id` (duplicate checks, one pair at a time) or `canonical_id` (checks that list single records); optional `reason_code` |

What each operation does that you should design around:

- **Merge.** The source's aliases, its label (as a reviewed alias), metadata, connections, and all
  linked mentions move to the survivor. A location's geography stays on the survivor unless you pass
  `geometry_winner: "source"`; anything not taken is returned in `unapplied_source_geometry`. The old
  id is recorded so `resolution` can follow it. A search re-index is queued.
- **Edit.** Changing `label` keeps the old name as a reviewed alias, so mentions that still use it are
  not flagged as mismatches. The result shows `before` and `after` per field.
- **Alias.** `suppress` hides a name without deleting it; a record's own name cannot be suppressed.
  Aliases written here have the provenance `stylebook_cleanup_api`, which link checks trust.
- **Dismissal.** One pair at a time, never a whole cluster, so a dismissal never covers a pair the
  check did not propose. `reopen` deletes it (the ledger keeps what it was).
- **Retirement.** The record becomes inactive: it stops matching new mentions, drops out of default
  lists (`status=inactive` or `status=all` shows it), and its open connections close. Mentions still
  linked follow `mention_disposition`. Default `refuse` stops with `linked_records_present`.
  `reinstate` does not reopen connections or relink mentions.
- **Deletion.** Hard delete with the same release rules. The ledger keeps a full snapshot. No undo,
  ever. `resolution` then returns `deleted: true`. Prefer retirement unless a record must go.
- **Candidate decision.** A candidate is a project record not yet linked to a canonical. `link`
  attaches it (and adds its name as an alias), `create` makes a new canonical from it, `defer` takes
  it out of the open queue (it can still be linked later). Linking to a retired record is refused.
  A candidate already linked elsewhere is `guard_refused`.

### Worked example

```bash
BASE=https://<host>/public/v1/projects/<project>/stylebooks/<stylebook>/cleanup
H='Authorization: Bearer bfk_...'

curl -s -H "$H" $BASE/capabilities

RUN=$(curl -s -H "$H" -H 'content-type: application/json' -X POST $BASE/runs \
  -d '{"label":"people spelling variants","client_run_ref":"2026-11-24-people-01"}' | jq -r .id)

curl -s -H "$H" -H 'content-type: application/json' -X POST $BASE/people/merges -d '{
  "run_id": "'$RUN'", "dry_run": true,
  "items": [{"item_id": "m-0001", "source_id": "<old-id>", "target_id": "<survivor-id>",
             "provenance": {"rubric": "people-v3", "readers": ["modelA", "modelB"]}}]}'
# review the per-item results, then resend with "dry_run": false

curl -s -H "$H" -H 'content-type: application/json' -X POST $BASE/runs/$RUN/close -d '{"status":"closed"}'
```

## 6. Patterns that worked (and the hard guards)

Condensed from the hand cleanups. The full runbook is `docs/plan/stylebook-autonomous-year-cleanup.md`
and the case study is `docs/plan/stylebook-agent-maintenance.md`.

**Overall loop.** Generous recall first, then precision. "Keep separate" is the default whenever
anything is unclear. Phases (yours, with no server state): investigate (reads), adjudicate (models),
optional human review, apply, verify. Close in at most three iterations, then a final binary pass.
Re-read affected records right before applying a plan that waited.

**Two blinded readers from different models**, then deterministic consensus. Neither sees the other's
output or the desired outcome. Consensus (from our scripts):

- Merge or link: both agree on the action and the target, both confidence `high` or `medium`.
- Disagreement: give each the other's rationale and ask for a critique and a second independent vote.
  Apply only when the revised votes converge, or when one gives a high-confidence decision and the
  other only an uncertainty hold with no concrete counter-evidence. Hold on competing targets or any
  concrete veto.
- Sensitive-type people (for example `crime_justice_subject`): both final votes high confidence, plus
  an audit, or the item waits for an owner-approved list. Never merge these on a rule.
- Dismiss, waive, or defer may pass on one high-confidence vote if the other names no competing
  identity, backed by a **blind sample read** from the second reader.
- Conflicting kinds, labels, geometry, or fields need an explicit field-resolution plan, not a
  silent pick. A repeated call to one model is not an independent second reader.
- Our `address_queue/consensus.py` tiers are a good template: `auto_link`, `auto_waive`, `review`
  (both want to create a record: a person approves), and `held` (anything else).

**Hard guards run after the models and cannot be overridden by confidence.** The server enforces some
of these (a different place kind, conflicting metadata); you enforce the rest:

- All types: conflicting external ids or typed metadata; a graph relationship saying related, not
  identical; a `different` or `keep_separate` decision on any edge inside a proposed merge group;
  target outside the reviewed group; a source or target already consumed by another planned action;
  stale evidence or an inactive target; a merge that would drop evidence.
- People: conflicting generation or suffix, middle initial, age, or family; incompatible simultaneous
  roles; name-only evidence for a common name; a relationship label mistaken for a person.
- Locations: conflicting country or state; different branches, campuses, units, or addresses;
  part and whole (venue and feature, building and room, route and station); a chain name without
  site evidence; geographies far apart; the survivor would lose the best geometry.
- Organizations: parent and child, chapter, department, school and district, team and league;
  different sport, division, or numbered unit; predecessor and successor without continuity. A type
  mismatch alone is **not** an organization identity veto.
- Check a group as a whole: if any two members conflict, the transitive merge group is unsafe.

**Other patterns that paid off**

- **Pick the survivor deliberately** (usually the named place, the better-evidenced record, or the one
  with the best geometry), and always record the reason in `provenance`.
- **Scope rules before models for candidate queues:** much of a candidate queue should never have
  existed (relationship plus first name, handles, initials, bare first names with no title).
  Rule-waive those first, then send the rest to readers.
- **Address-to-place:** an address-like record at the same street address as exactly one named place
  usually belongs to it; merge into the named place.
- **Districts:** parse labels into (kind, jurisdiction, number) and fold the variants.
- **Finder blind spots:** the built-in duplicate check misses nickname forms, quoted nicknames,
  compound surnames, word reorderings, accents and curly apostrophes, region estimates beside real
  records, and renamed places. Build your own recall from `export` and compare against
  `duplicate-*` results, so you see what the check cannot.
- **Geography:** audit stored shapes against labels and addresses; contradictions (a state record
  whose address is in another state) are the common defect. Fix with an `edit`, not a merge.
- **Verify after, independently of the apply step:** run `GET /{entity}/integrity`, resolve a sample
  of merged ids with `resolution`, re-read a sample of survivors, and re-run the check: a second pass
  should propose almost nothing.
- **Record cost per model call:** model, tokens, price. The server does not track it for you.

## 7. Suggested run shape

```text
runs/<instance>/<run_id>/
  manifest.json      instance, Stylebook, cohort, capabilities, models, rubric versions, caps
  packets/           evidence packets exactly as the models saw them
  readers/           raw reader outputs
  decisions/         consensus results, vetoes, and reasons
  ledger.jsonl       every apply attempt: request, response, action id
  report.md          counts, residuals, held lists, audit sample, cost, tooling gaps
```

1. **Preflight:** `capabilities`; refuse an unknown `contract_version`; read `integrity` for a
   baseline; record the instance, Stylebook, cohort, models, budget cap, and the egress acknowledgement.
   A missing required input stops the run.
2. **Assess:** `export` plus `checks/*/results`, then `evidence` or `compare` only for groups that need
   readers.
3. **Decide:** readers, consensus, hard guards. Everything held is written to `decisions/` with a reason.
4. **Apply:** open a run, dry-run each batch, review per-item results, apply, close the run.
5. **Verify:** `integrity`, `resolution` and `runs/{id}/actions` samples, re-run checks, write `report.md`.
6. **Report `tooling_gap`s:** every case the API could not express (section 3), by record id.

## 8. Reference scripts (scratch, direct-database, not importable)

These live in `tmp/stylebook-agent-cleanup/` in the Backfield checkout. That directory is **gitignored
scratch**, so copy the ones you want into your repo's reference folder. They talk to the database
directly. **Port the logic, not the database calls**: wherever a script reads rows, use `export`,
`evidence`, `compare`, or `checks/*/results`; wherever it writes, use the matching apply route.

| Script | What it shows | Replaced by |
|---|---|---|
| `address_queue/consensus.py` | Two-reader consensus into tiers (`auto_link`, `auto_waive`, `review`, `held`) | Port as your consensus module |
| `adjudication/consensus.py` | Two-adjudicator consensus for merge clusters | Port |
| `people_dupes/consensus_people.py`, `people_queue/consensus.py` | Rules plus two readers into merge and dismissal plans; sensitive-type handling (`SENSITIVE_TYPES` in `people_dupes/common.py`) | Port, keep the sensitive policy |
| `people_dupes/majority_held.py` | Majority vote of up to three readers for held pairs | Port |
| `build_adjudication_packets.py`, `build_round2_packets.py`, `build_round3_packets.py` | Recall-oriented groups plus an evidence packet each; blocking on the primary name; residual clusters | `export` + `compare` + `evidence` |
| `people_dupes/build_packets.py`, `build_reader_b_packets.py`, `people_queue/build_packets.py` | Packet layouts for people duplicates and candidates, plus an audit sample for the second reader | Same |
| `people_dupes/plan_tier1.py`, `triage.py` | Deterministic rule folds and triage into rule-dismiss, read, and held | Port as recall and pre-filter |
| `people_queue/build_rule_waives.py`, `build_relatives.py` | Scope rules that waive candidates that should never exist | Port, then `decisions` with `defer` |
| `plan_district_merges.py`, `plan_region_folds.py`, `plan_spanish_states.py`, `plan_wrong_address_states.py`, `plan_vatican_merges.py`, `plan_invented_suffix_merges.py` | Deterministic merge planners for specific, well-understood defect classes | Port as rule planners; apply with `merges` |
| `plan_address_merges.py`, `plan_hub_merges.py`, `plan_rename_merges.py`, `plan_evidence_merges.py` | Merges decided by reading mention text, with an explicit survivor | Pattern for reader-decided plans |
| `finder_blind_spots.py`, `people_dupes/finder_blind_spots_people.py`, `same_address_probe.py`, `same_site_sibling_probe.py`, `primary_name_probe.py`, `spatial_candidates_probe.py`, `residual_finder_clusters.py` | Read-only probes for what the built-in finder cannot see | Your recall layer |
| `contradiction_check.py`, `geography_audit.py`, `geography_referee.py` | Geography audits and an outside-geocode referee | Port the audit; apply fixes with `edits` |
| `fix_geography.py`, `geography_referee_apply.py`, `dismiss_geography_list.py` | Applying geography corrections and dismissing reviewed items | `edits`, `dismissals` |
| `dismiss_judged_different.py`, `people_dupes/apply_dismissals.py` | Pair dismissals for judged-different pairs | `dismissals` (pairs, with `reason_code`) |
| `address_queue/apply_consensus.py`, `people_queue/apply_candidates.py` | Applying link, create, and waive decisions to candidate queues, dry run first, rolled back per item | `candidates/{entity}/decisions` |
| `address_queue/research.py`, `retry_geocode_wave.py`, `plan_places_english.py` | Outside research and English-language geocoding for candidates | Yours to port (the API has no geocoding route) |
| `apply_merges.py`, `people_dupes/apply_people_merges.py` | Applying plans group by group, dry-run by default, one transaction per group | `merges` |
| `audit_past_merges.py`, `verify_lookups.py`, `probe_connection_loss.py` | Re-checking earlier merges, lookup verification, and the connection-loss experiment | Verification patterns |

`audit_past_merges.py` and the ledgers in that directory are also the best source of **recorded
decisions** to replay without model calls when you test your engine: feed recorded packets and reader
outputs through it and compare against what was applied.

## 9. Known behaviours and gaps to design around

- **No undo and no mention links yet** (section 3). Merge conservatively; keep the dry-run output.
- **Redirects for older merges:** merges made before this API existed have a `resolution` entry only if
  the operator ran `backfield backfill-merge-redirects`. About 384 old ids in the reference instance
  have none, because their survivor was later merged away by a script that logged nothing. Do not
  assume a missing redirect means a record was never merged.
- **The server does not check staleness**, and does not run models or decide anything.
- **Candidate decisions** can be applied to candidates in any project of the Stylebook. A candidate
  linked elsewhere is refused; to move it you need mention links (not built).
- **Retired records** are not valid link targets. Reinstate first.
- **Ceilings and the 100-item batch limit** mean large plans are many batches and sometimes many runs.
- **Rate limits** apply (`429`). Back off. The export bucket is small by default.
- **Data in snippets is untrusted** (section 1). It also leaves the instance, so ask for the
  acknowledgement.
- **Dismissals are per pair.** Do not dismiss a whole cluster to quiet a check.
- **The preview contract can change.** Pin the `contract_version` you tested, and add a contract test
  that fails cleanly on an unknown version or a missing capability.

## 10. Documents behind this brief

In the Backfield repo (copy what you need, since the repo may not be visible to you):

- `docs/api/cleanup.md` and `docs/api/cleanup.openapi.json`: the API reference and the machine contract.
- `docs/plan/stylebook-cleanup-toolkit.md`: the toolkit design (skills, engine, MCP, run folder).
  This brief is the short form of its stream 2.
- `docs/plan/stylebook-cleanup-api.md`, `…-execution.md`, `…-ledger.md`: API decisions, build status,
  and the ledger design.
- `docs/plan/stylebook-autonomous-year-cleanup.md`: the full runbook (inputs, baseline, packets,
  model protocol, hard guards, audit, execution order).
- `docs/plan/stylebook-agent-maintenance.md`: the places case study and what went wrong when merging
  by hand (what the shared merge fixed).
- `docs/plan/stylebook-people-maintenance.md`, `stylebook-organizations-maintenance.md`,
  `stylebook-maintenance-job-catalog.md`: per-type findings and the 48 discrete jobs.

## 11. A sensible build order

1. A thin typed client for the routes above, with a contract test against
   `docs/api/cleanup.openapi.json` and a `capabilities` gate.
2. The run folder and manifest (section 7), before any model work.
3. Read side: export sync, recall for one entity type (people is a good start), packets.
4. Consensus and hard guards as tested code, using recorded decisions.
5. Apply side: dry run, batch, run lifecycle, crash resume from `runs/{id}/actions`.
6. Verification and the report, then the candidates job, then the other entity types.
7. Only then an MCP wrapper or other interface, one tool per API operation, with no decision logic.
