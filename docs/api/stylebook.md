# Stylebook API

Stylebook API owns editorial catalogs, saved entity evidence, candidate review, catalog cleanup, catalog transfer, and semantic mention search. It runs from `apps/stylebook-api`.

The current canonical domains are locations, people, and organizations.

## Authentication and tenancy

Routes accept the signed browser `session` cookie or `SERVICE_API_TOKEN` Bearer authentication.
Project-bound `bfk_…` credentials are rejected throughout Stylebook API; consumer reads belong on
Core API's documented `/public/v1` routes. `GET /health` is unauthenticated.

Two scopes are used:

- Project-scoped routes take `project_slug`, resolve it to a project, and require project access.
  They always use the project's assigned Stylebook. A temporary `stylebook_slug` parameter remains
  accepted only when it matches that assignment; conflicting values are rejected.
- Stylebook-scoped routes take `stylebook_slug` and require the Stylebook to belong to the authenticated organization. Reads follow the caller's catalog access. Writes require an organization admin, a Stylebook editor membership, or the service token.

Organization library routes compare `org_id` with the session organization. The service token is allowed for automation across organizations.

## Catalogs and permissions

`/v1/organizations/{org_id}/stylebooks` lists, resolves, creates, renames, sets defaults, previews deletion, deletes, and manages Stylebook members.

- Slugs are stable catalog identifiers. Slug redirects keep renamed Stylebook URLs resolvable.
- Deleting a Stylebook requires explicit name confirmation.
- Deleting the default requires a replacement default.
- Workspaces pointing at a deleted Stylebook are reassigned to the effective default.
- `/v1/stylebooks/{stylebook_slug}/permissions` reports the caller's current catalog capabilities.

## Canonical entity families

Stylebook-scoped families under `/v1/stylebooks/{stylebook_slug}` provide list/search, type facets, detail, create, update, delete, linked saved entities, mentions, metadata, aliases, and connections as applicable:

- `/canonical-locations`
- `/canonical-people`
- `/canonical-organizations`

Canonical identifiers are UUID strings. Catalog responses expose immutable slugs for stable links. Project filters narrow mention and evidence counts without changing catalog ownership.
Canonical location, person, and organization lists return active records by default; use
`status=inactive` for retained audit rows or `status=all` for both. The location `PATCH` does not
accept `status`; records are retired through the cleanup API.

Location geometry uses GeoJSON `Point`, `Polygon`, or `MultiPolygon` with longitude-latitude coordinate order. Canonical and saved-place geometry PATCH routes write GeoJSON together with PostGIS `geometry`, `geometry_type`, and H3 (article geo-search requires PostGIS; a write that cannot bind PostGIS is rejected rather than leaving GeoJSON/H3 updated alone). Editors can copy a canonical location’s current geography onto selected linked saved places with `POST /v1/stylebooks/{stylebook_slug}/canonical-locations/{id}/geometry/apply-to-substrates`. That write marks those saved places so later ingest does not replace the editorial shape. A new shape sent to the saved-place geometry PATCH route sets the same mark, an unchanged shape does not, and `null` clears the shape and the mark, so that the next story can bring the geocoder's shape. The apply route also deletes matching project geocode-cache rows. It answers 409 and changes nothing when the canonical location has no geography, or when the optional `shown_geometry_json`, the shape that the editor saw, is not the shape that the location has now. `POST /v1/stylebooks/{stylebook_slug}/canonical-locations/{id}/geometry/adopt-from-substrate` with `substrate_location_id` goes the other way: the location gets the current geography of one of its linked saved places, and also its link to a stored boundary. When the saved place has a shape of its own, the location gets that shape and loses its own link. The optional `shown_geometry_json` is the shape that the editor saw. It is only compared: when the saved place has another shape now, the route answers 409 and changes nothing. To save geography that the editor did not redraw, use that route and do not send the shape to the PATCH route: a shape that differs from the stored outline replaces the link.

Canonical metadata is Stylebook-wide editorial data: one typed scalar attribute per
`meta_type` slug on a canonical (`text`, `number`, or `boolean`). Rows retain a project
association for storage and bundle transfer, but reads are not filtered to that project.
Writes use the organization's first project as that association, so the organization must
contain at least one project. POST upserts by `meta_type`; DELETE hard-deletes.

## Saved entities and candidate review

Stylebook-scoped candidate inboxes use
`/v1/stylebooks/{stylebook_slug}/candidates/{locations|people|organizations}` and the matching
`/count` route. They combine only caller-accessible projects assigned to that Stylebook, support
an optional `project_slug` filter, and return project ID, slug, and name with each candidate.
Counts include per-project totals for the project filter. The matching `/types` route aggregates
available candidate types across the same accessible project scope and review status.

Candidate reads require project access. Location, person, and organization candidate mutations
(notes, deferral, recommendation clearing, acceptance/linking, unlinking, or canonical creation)
reload the candidate's project and require both project access and edit permission for its
assigned Stylebook.

Project-scoped saved entity routes manage article evidence before or after a canonical decision:

- `/v1/locations` and `/v1/candidates`
- `/v1/people` and `/v1/people/candidates`
- `/v1/organizations` and `/v1/organizations/candidates`

Saved entities can be inspected, edited, linked or unlinked from a canonical, and removed from an article. Unlink responses include ``canonical_pruned`` when the last linked saved entity caused an ingest-only catalog row to be removed. Article-evidence create routes for each current domain validate selected quote offsets and create the saved entity, mention, and first occurrence together.

Candidate queues support open and deferred review, notes, context, suggested canonicals,
recommendation clearing, acceptance into a new or existing canonical, and type facets. Existing
project-specific candidate routes remain compatibility contracts during rolling deployments.
Location clustering is available in addition to the flat location queue.

Each candidate in a Stylebook-scoped inbox carries `recommendation` (the shared shape described
in [`cleanup.md`](cleanup.md#reviews-and-recommendations)), `changed_since_review`, and
`review_group`: the open candidates recommended for the same new record, so accepting one creates
it once and links the rest. Person and organization candidates also carry `other_names`, the
other names the article gives for them (empty when it gives none). Suggested-canonical responses mark a match `strong` when automatic
matching would link to it without asking; the create dialog's "link instead" prompt uses that flag.
Person and organization suggestions also set `matched_other_name` when the match came only through
another name the article gives, and the link dialog notes it beside that entry.
Recommendations come from ingest and from Stylebook reviews and change nothing until accepted.

## Connections and metadata

Canonical location, person, and organization metadata is available on Stylebook-scoped routes. Connections can link current canonical domains and supported target types. Connection identifiers are serialized as strings so UUID-backed entities share one response contract.

Current Stylebook-scoped connection and nature routes are the primary catalog contract. Project-scoped canonical location metadata and connection paths remain supported compatibility contracts for callers that resolve catalog scope from `project_slug`.

## Imports, transfer, and cleanup

### Imports

Stylebook-scoped import routes analyze and import:

- GeoJSON locations;
- CSV people;
- CSV organizations.

Analysis returns detected input information before mutation. Imports allow partial success and report created and failed rows. Catalog write permission is required.

### Catalog transfer

Organization bundle-job routes export and import complete Stylebook catalog bundles asynchronously. Current bundles (schema version 5) carry location, person, and organization canonicals and their catalog relationships, including aliases, typed metadata, and connections. Legacy freeform `data_json` metadata rows are not rehydrated on import.

Successful export downloads use a presigned GET whose `Content-Disposition` save-as name is
`{stylebook-slug}-stylebook-export-{YYYY-MM-DD}.zip` (UTC date from the job). Object keys in the
bundle bucket remain job-id based.

Bundles do not transfer project saved entities, candidate queues, caches, activity
history, or articles. Connection evidence keeps quotes/reasons on import but drops
source `article_id` / `processed_item_id` (those rows are not in the bundle). Import
upload and finalize are separate operations, and project mappings control
project-scoped content such as metadata and connections.

### Review

`/v1/stylebooks/{stylebook_slug}/review` runs one review over the whole Stylebook: candidates, then
questionable records, duplicates, mismatches, and geography.

- `GET models`: the organization's active generative models and `selected_model_config_id`, the
  model a review uses when none is chosen (the previous review's model, else the organization
  default, else the only model; null when the editor must choose).
- `GET estimate?model_config_id=`: the model, questions and AI calls per phase, and estimated cost.
  `422` when the model is unavailable or no model is chosen and none can be inferred.
- `POST runs` with `{"confirm": bool, "model_config_id": str | null}`: start a review. Above `BACKFIELD_REVIEW_CONFIRM_MODEL_CALLS`
  estimated calls it answers `409` with `reason: confirmation_required` and the estimate; one review
  per Stylebook at a time (`409`, `reason: review_running`).
- `GET runs/latest` and `POST runs/{run_id}/cancel`: phase progress, AI calls, actual cost, and a
  cooperative stop.
- `GET queues?project=`: every queue in run order (the three candidate queues, narrowed by the
  optional project, then each check) with open, changed, and per-tier counts.
- `POST recommendations/accept`: accept recommendations by fingerprint. Each accept goes through the
  same cleanup apply path as the cleanup API, under one cleanup run attributed to the editor. A
  stale fingerprint is refused; an item changed since the review needs `allow_changed`.
  `group_candidate_ids` creates one record for a candidate group.

Starting, stopping, and accepting need catalog edit access; the reads need Stylebook access.

### Cleanup

`/v1/stylebooks/{stylebook_slug}/cleanup` provides:

- available checks with status, open, changed, and per-tier counts from the latest review. Checks
  run only inside a review, over the whole Stylebook; `project` narrows linked and mention counts.
  Result pages include `reviews`, keyed by cluster id or record id;
- duplicate checks for locations, people, and organizations;
- missing-geometry and canonical/entity mismatch checks;
- questionable-person and questionable-organization checks with keep, delete, and bulk actions;
- merge and empty-canonical deletion actions for all current canonical domains. Merges (including
  accepted review recommendations) share one apply path, `backfield_entities.cleanup.apply_merge`,
  that runs the merge, queues the semantic reindex, and writes the activity row;
- dismissal recording.

Cleanup mutations require catalog edit access and preserve catalog tenancy.

## Activity, search, and dashboard stats

- `/v1/stylebooks/{stylebook_slug}/activity` returns a filtered, paginated catalog activity stream.
- Person and location semantic mention search ranks indexed article evidence within project scope and can filter by canonical, saved entity, mention, occurrence, and domain-specific fields.
- `/v1/stats` returns Stylebook UI home-card counts. Canonical totals are keyed by
  the path/query `stylebook_slug` (or the project's assigned Stylebook when omitted).
  Pending-candidate totals use `project_slug` only when that project owns the same
  Stylebook; a mismatched project scope returns real canonical counts with
  `candidate_count: 0` instead of zeroing the whole response.
- `/v1/place-extract-location-types` exposes the shared location taxonomy used by extraction and catalog filters.

There is no HTTP geocode resolve endpoint and no Work API. Pipeline geocoding runs in the Agate worker (`geocode_agent`), not through Stylebook API. Canonical organization clients should use the Stylebook-scoped canonical organization family.
