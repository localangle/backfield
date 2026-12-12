# Agate API

Agate API is the control plane for projects, flows, templates, runs, processed items, and node metadata. It runs from `apps/agate-api`; workers execute queued flows.

Processed-item editing contracts are documented in [`processed-item-review.md`](processed-item-review.md).

## Authentication and tenancy

Authenticated routes accept:

- the signed browser `session` cookie;
- `Authorization: Bearer <SERVICE_API_TOKEN>`.

Project, flow, and run access is checked against the resource's project. Organization admins see
every project in their organization. Members see projects from workspace membership plus any
explicit project grants that remain in use. The service token has automation-wide access.
Project-bound `bfk_…` credentials are rejected throughout Agate API; consumer access belongs on
Core API's documented `/public/v1` routes.

`GET /health` and `GET /nodes/metadata` are intentionally unauthenticated.

## Route families

### Projects

`/projects` owns project creation, listing, detail, updates, deletion, statistics, tracked AI cost, encrypted project secrets, and project-scoped processed-item discovery.

The trusted offline `backfield organization create` command is the only project-creation exception.
It uses a shared database transaction because a starter project must be committed atomically with
its organization, Stylebook, workspace, administrators, and curated model snapshot. It is not an
HTTP endpoint and does not change Agate API ownership of interactive project lifecycle operations.

- List responses are filtered to visible projects.
- Project creation requires `workspace_id`. Session users must belong to the workspace
  organization; members need workspace membership, and org admins may assign any workspace in
  their org. The required workspace is the explicit organization context for service-token
  callers; the endpoint never falls back to a default organization.
- Project creation accepts an optional `stylebook_id`. It must belong to the workspace's
  organization, and any other value is rejected with `400`. When it is omitted, the workspace's
  Stylebook is copied into the project's direct ownership field. Assigning a Stylebook does not
  require Stylebook editor membership. There is no endpoint for changing a project's Stylebook
  after creation.
- Secret responses contain metadata, never secret values.
- Project responses expose the authoritative `stylebook_id`, `stylebook_name`, and
  `stylebook_slug` fields. Use them for every read, write, and Stylebook UI route.
- The `workspace_stylebook_*` response fields remain, but they now report the workspace's own
  Stylebook rather than the project's. For a project created with an explicit choice the two
  differ, so a caller that treats them as interchangeable will target the wrong Stylebook. They
  are null when the workspace or its Stylebook cannot be resolved, which is logged and degraded
  rather than failing the request. A later workspace Stylebook change does not alter existing
  projects.
- Project deletion is organization-admin only. `GET /projects/{project_id}/delete-preview`
  returns counts (flows, runs, processed items, articles, API credentials, secrets) for the
  confirmation UI. `POST /projects/{project_id}/delete` requires a body
  `{ "confirm_name": "<exact project name>" }` and hard-deletes the project container: flows,
  runs, processed items, tracked AI call records, project secrets and API credentials,
  project-scoped Stylebook meta/connections, and durable substrate articles and entities for
  that project. Shared Stylebook canonicals for the organization are kept. The reserved
  `general` project cannot be deleted. Unlike flow deletion, project deletion does **not**
  preserve durable article content.
- `GET /projects/{project_id}/processed-items` lists one row per story (newest processing)
  for Agate UI Articles discovery. Optional `q` matches headline and URL (linked article or
  input fields) plus `source_file`; it does not search article body text. `total` counts
  stories. Pagination uses `limit` / `offset` (limit 1–500). Each row includes `title`,
  `url`, `status`, `created_at`, `flow_name`, `run_id`, `processing_count`, and `article_id`
  so the client can open `/runs/{run_id}/items/{id}` for review. Pass `article_id` or `url`
  to list that story's processings, newest first, without grouping.

### Flows and templates

`/graphs` creates, lists, validates, updates, and deletes saved `GraphSpec` flows. Graph create and
update normalize Backfield Output and GeocodeAgent compatibility parameters to the project's
Stylebook. Completed run snapshots are not rewritten. Graph responses include descriptive and
public-run settings used by Agate UI and Core API.

`/templates` lists flow templates and instantiates a template into a project after project-access checks.

Deleting a flow removes its run-control records and detaches durable article rows from deleted run identifiers; it does not treat durable article content as graph-owned data.

### Runs

`/runs` creates, replays, lists, inspects, cancels, and reports cost for runs.

- A run pins the effective graph specification before work is queued.
- S3 Input starts batch setup and creates one processed item per input object. Create rejects
  with `400` (and does not create a run) an S3 folder that is empty, cannot be read, has only files
  that were already processed (unless "Reprocess completed files" is on) or are being processed by
  another run, or has no new file with article text.
- Inline Text Input or JSON Input creates a processed item at trigger time.
- Run cancellation is available while pending or running. Cancellation atomically fails active
  items, preserves completed items, and returns the same compact status shape used for polling.
  Repeating cancellation returns that terminal status without changing the run again.
- Replay creates a new run from an existing run contract; item rerun requeues an existing processed item and clears its review state.
- `POST /runs/{run_id}/replay` and `POST /runs/{run_id}/items/{item_id}/rerun` accept optional
  JSON `{ "use_current_flow": true }` to execute the current saved flow. Omit the flag (the default)
  to keep the run’s pinned spec. In-place item rerun does not replace that pin. Item rerun also
  accepts `{ "continue_past_processing_guard": true }` for one attempt that continues after a
  Processing Guard limit is exceeded. Omit it and the guard stops the story again.

For active runs, poll `GET /runs/{run_id}/status` and page summaries through `GET /runs/{run_id}/items`. Full `GET /runs/{run_id}` remains supported for callers that need the complete run response. Status accepts `include_graph_spec_snapshot=false` so long-lived pollers can skip the pinned flow JSON (still returned by default and on initial load); `flow_changed_since_run` stays available either way.

Run and item status `needs_attention` is terminal. It means a Processing Guard
limit was exceeded, later steps did not run, and `error_message` is empty. Guard
findings stay on the item result under `processing_guard`. Run responses include
`needs_attention_items`. Batch status is `failed` when any item failed, otherwise
`needs_attention` when any item was held, otherwise `succeeded`.
`GET /runs/{run_id}/items?status=` accepts `pending`, `running`, `succeeded`,
`failed`, `skipped`, and `needs_attention` (unknown values return 400). Replay and
item rerun still accept held items and run the guard again. Item rerun with
`continue_past_processing_guard` keeps the findings, sets `continued_anyway`, and
runs later steps for that attempt only.

`GET /runs/{run_id}/estimated-ai-cost` returns run totals and node-level attribution aggregated from tracked call records. Geocoder provider health on that response is read from the run result. Processed-item results are not scanned. Project statistics and project cost routes aggregate the same tracked call records at project scope.

A cost total is flagged incomplete when any call record has no price. Language-model and embedding calls are priced from LiteLLM's response; Jev decision-model calls are priced from the token counts in the Jev usage block at LiteLLM's rates. Attempts that failed before any response (timeouts, server errors) have nothing to price, so they are recorded as zero cost (`cost_estimate_source` `no_response`) and do not set the flag.

### Processed items

Project-scoped discovery (list/search without knowing a run) is
`GET /projects/{project_id}/processed-items` — see **Projects** above. Review and mutation
routes remain under `/runs/{run_id}/items/…`.

Important item routes are:

- `GET /runs/{run_id}/items/{item_id}` for input, immutable execution output, review state, enriched review lanes, article context, indexing state, connection state, and item cost;
- `PATCH /runs/{run_id}/items/{item_id}` to replace the review overlay with optimistic concurrency;
- article metadata create, update, and delete routes below the item;
- `POST …/rerun` to requeue the item and clear overlay and reviewed output (optional
  `{ "use_current_flow": true }` runs the current saved flow without replacing the run pin);
- `POST …/s3-sync` to overwrite the item's recorded S3 Output object with reviewed output when present.

Synthetic `items/1` views support whole-flow runs that have no stored processed-item row. They are readable, but mutations that require an `agate_processed_item` row reject them.

### Node metadata

`GET /nodes/metadata` returns node metadata shipped by the Agate package for dynamic UI use. Runtime node implementation remains in `packages/backfield-agate`; the API does not duplicate node definitions.

## Run lifecycle

1. Agate API validates project and flow access and stores a pending run with its pinned graph.
2. It queues batch setup or a processed-item task on the `agate` queue.
3. Workers move the run and items through running and terminal states and store execution output.
4. Clients use compact status and paged item routes while work is active.
5. Review changes remain separate from immutable execution output and may be exported or synchronized explicitly.

Core API's `/public/v1/projects/{project_slug}/runs` trigger uses the same run-trigger service. It additionally requires a project service key with `runs:trigger` and a flow whose public-run setting is enabled.

## Backfield Output persistence

Backfield Output persists consolidated article content and the domains present in its input. Current persisted content includes:

- locations, people, and organizations with article mentions and Stylebook matching;
- article identity, text, and images;
- article and image embeddings;
- article metadata;
- custom records;
- semantic mention documents when enabled;
- automatic entity connections when configured.

Entity reconciliation supports `add_only`, `smart_merge`, and `replace`. The policy applies to
each current entity domain represented in the consolidated payload, and the node returns
per-domain reconciliation summaries. Catalog matching always uses the project's Stylebook; a
legacy node value is accepted only when it matches.

Backfield Output persistence runs in the worker. The package-level runner is a no-op outside that worker context so local graph execution can still return the node's output shape.
