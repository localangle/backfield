# Public API

Project API keys resolve their bound project first and then validate the project slug in the path.
Trusted service-token calls to slug routes must also send `X-Backfield-Organization-ID`; project
slugs are unique only inside an organization.

Backfield's consumer-facing HTTP API is owned and served by **Core API**. Its
public namespace is:

```text
/public/v1
```

The implementation is mounted in
[`core_api.main`](../../apps/core-api/src/core_api/main.py) and assembled by the
[`core_api.routers.public`](../../apps/core-api/src/core_api/routers/public/)
package. Agate API and Stylebook API continue to own their internal workflow
surfaces; they are not alternate public API hosts.

## Local base URL

With the local stack running (`make up`), Core API listens at:

```text
http://127.0.0.1:8004
```

Public routes are therefore under `http://127.0.0.1:8004/public/v1/...`.

## API Playground

The local stack serves the interactive API Playground at
[localhost:5176](http://localhost:5176). Opening it requires a signed-in Backfield session
(unauthenticated visits redirect to Agate login). Once signed in, it loads the public OpenAPI
contract so the endpoint catalog and request fields can be browsed. Apply a project API key in the
Playground to execute requests and load project-scoped choices. Generated curl commands use
`$BACKFIELD_PROJECT_API_KEY` instead of embedding the key.

See the [`apps/api-playground` guide](../../apps/api-playground/README.md) for interaction,
security, and frontend development details.

## Authentication and project scope

Send a project API key as a Bearer token:

```http
Authorization: Bearer bfk_...
```

Create and revoke keys from Core API under
`/v1/projects/{project_id}/api-keys` (session auth in the product UI, or see
[`core.md`](core.md)). Keys are bound to one project. Project keys include the
`read` scope when minted. Starting a run additionally requires `runs:trigger`;
that scope is limited to service-type project keys. The preview cleanup routes use `cleanup:read`
(any key) and `cleanup:apply` (service keys only; it includes `cleanup:read`).

Personal keys remain valid only while the owner is enabled, belongs to the project's organization,
and can currently access the project. Revocation, account disablement, organization removal, or
project-access removal takes effect on the next request. Ownerless legacy personal keys are
rejected; ownerless service keys are reserved for trusted administrator-managed automation.

Public resources are project-scoped under
`/public/v1/projects/{project_slug}`. The authentication dependency validates
the key and verifies that it belongs to the requested project. Browser session
cookies are rejected on this surface. Internal service Bearer tokens remain
runtime-compatible for trusted automation, but are not part of the public
credential contract.

The project and organization context come from the validated key. Tenant headers cannot redirect a
project key, and a path project slug must match the bound project even when another organization
uses the same slug. Shared canonical identity fields remain visible from the project's assigned
Stylebook. Article bodies, mentions, evidence, runs, processed items, candidates, and other
project-owned records are always filtered to the bound project.

The current checks live in
[`public/deps.py`](../../apps/core-api/src/core_api/routers/public/deps.py), with
shared authentication and project authorization in
[`backfield_auth.gate`](../../packages/backfield-auth/src/backfield_auth/gate.py).

### Example

```bash
curl -sS \
  -H "Authorization: Bearer bfk_..." \
  "http://127.0.0.1:8004/public/v1/projects/<project-slug>"
```

## Shipped route families

The public router currently exposes:

- **Projects** — project metadata, effective Stylebook information, and summary
  statistics.
- **Articles** — keyword, semantic, and geographic discovery; facets and
  metadata; article detail; geo-cell coverage and drill-down; and
  article-scoped mentions, locations, people, organizations, custom records,
  and images.
- **Mentions** — project-wide search, facets, and evidence detail across
  locations, people, and organizations.
- **People, organizations, and locations** — list and search, available types,
  canonical detail, mention evidence and timelines, related articles, and
  connections. Locations also provide geographic search.
- **Runs** — triggering an API-enabled Agate graph, polling the resulting run,
  and listing the articles a run persisted (per execution attempt).
- **Events** — a durable, ascending project event feed for webhook recovery and
  polling integrations.

There is no public `works` router or project-wide custom-record search router in
the current implementation. The article-scoped custom-record route is present.

## Pagination and errors

- Structured boundaries use Pydantic response models. Paginated collections
  generally return `items` plus `pagination` containing `limit`, `offset`, and
  `total`; individual routes define their precise schema in OpenAPI.
- Every public error uses one envelope:
  `{"error":{"code":"...","message":"...","details":...},"request_id":"..."}`.
  Codes such as `unauthorized`, `forbidden`, `not_found`, and
  `validation_error` are stable identifiers; message text is explanatory.
  Error responses include `X-Request-ID`. Internal APIs retain FastAPI's
  existing error shape.
- The surface is read-oriented except for the scoped run trigger.
- Successful responses include `RateLimit-Limit`, `RateLimit-Remaining`, and
  `RateLimit-Reset` (seconds until reset). Limits use per-key and project-aggregate
  one-minute buckets. A `429` also includes `Retry-After`. Redis failures are
  logged and fail open so rate limiting never turns into an authentication outage.

Article and mention metadata filters use repeatable `meta` values. Publication
filters use `external_source`; compatibility aliases and single metadata-field
parameters are not part of the v1 contract.

People, organizations, and locations list/search (and locations geo-search) accept
repeatable entity-attribute filters via `attr` (distinct from article `meta=`). Forms:
`key` (exists), `!key` (missing), `key:value` (eq), and `key:op:value` with
`eq|neq|ieq|ineq|lt|lte|gt|gte`. OR within `eq`/`ieq` uses `|`; repeated clauses AND.
Examples: `party`, `!party`, `party:Democrat`, `population:gt:100000`,
`party:eq:Democrat|Independent`. Entity detail always returns typed `metadata`;
list/search/geo-search include it only with `include=metadata` (otherwise the
field is an empty array).

Article keyword search accepts `sort=relevance|pub_date|published|updated` and
`sort_direction=asc|desc`. With `q`, the default is relevance descending;
without `q`, the default is publication date descending. Relevance sorting
requires a non-empty `q` and keeps publication date as its secondary key.
`published` and `updated` are optional timestamps. Missing values sort last
when descending and first when ascending. Date filters stay on `pub_date`.
Responses echo the effective sort and direction.

`external_source` is the publication/outlet name (not the ingest pipeline). S3-backed
articles store the S3 ledger UUID in `external_id` and the outlet in `external_source`.
Filter `external_source=Chicago Sun-Times` therefore includes S3-era rows after those
articles are persisted or repaired. The former pipeline value `backfield_s3_ingestion`
is not written for new articles.

Article keyword, semantic, and geographic search, plus canonical person,
organization, and location article-list endpoints, accept repeatable
`include=counts` (mention and entity totals, image count, custom records, and
the embedded flag) and `include=images` (up to 10 attached images with url,
caption, and image_id; the full set remains on the article images route).
Article detail also accepts `include=text` (full body) and `include=embedding`
(stored vector with `model`, `dimensions`, and `vector`); when embedding is
requested but missing, the field is `null`. List and search routes reject those
detail-only tokens.
Canonical article-list endpoints also accept the same repeatable `meta` grammar
plus `author` and `external_source`. Article-scoped people, organizations, and locations share
repeatable `nature` (OR) and `quote` filters; location lists additionally accept
`location_type`. Entity list/search/geo routes use the same repeatable `nature`
filter for “has a matching mention.” Entity connection lists use the standard
`items` and `pagination` envelope, default to 25 items (maximum 100), and accept
`to_entity_type` and repeatable `nature` (OR).

People, organizations, and locations **list**, **search**, and **types** routes
(and locations **geo-search**) accept an optional `stylebook_slug` query
parameter. When omitted, catalog queries use the organization's default
Stylebook. When set, the slug must name a Stylebook in the project's
organization; unknown or foreign slugs return `404` with
`error.code=not_found`. Mention evidence still scopes to the authenticated
project; only the catalog (canonical) scope changes.

## Run trigger and polling

1. `POST /public/v1/projects/{project_slug}/runs` with a body that includes
   `graph_id` and `inputs`. Requires a service-type project key with
   `runs:trigger`. The target graph must have public run trigger enabled. The
   response is `202 Accepted` with `Location` and `Retry-After`. S3Input graphs
   whose bucket/prefix has nothing to process (no JSON objects, all already processed or being
   processed by another run, or no new file with article text) return `400` and do not create a run.
2. Poll `GET /public/v1/projects/{project_slug}/runs/{run_id}` until status and
   item counts settle. Pending and running responses include `Retry-After`.
   `needs_attention` is a finished status: the story was held by a Processing
   Guard, later steps did not run, and it is not a failure. Counts include
   `needs_attention` (0 when none were held).

Clients should send an `Idempotency-Key` of 1–128 URL-safe visible characters when
they need durable create-or-replay semantics. For seven days, repeating the key with
the same canonical JSON body returns the current snapshot of the original run and
`Idempotency-Replayed: true`; reusing it with a different body returns `409`. If the
run was reserved but not yet queued, a replay finishes publish. A definite broker
failure returns `503` with `Retry-After`; retry the same key. Only a SHA-256 request
hash and enqueue descriptor are retained, not the request body or credentials.
Creates without `Idempotency-Key` still enqueue best-effort after commit.

Default one-minute limits are 600 standard reads, 60 semantic/geographic
searches, and 5 run triggers per API key. Each project's aggregate limit is four
times its corresponding per-key limit. Internal service tokens receive bounded
token-derived identities and use the same limits.

## Run articles

`GET /public/v1/projects/{project_slug}/runs/{run_id}/articles` lists the
articles a run persisted through DBOutput, using the standard `items` +
`pagination` envelope. Each run execution attempt keeps an immutable article
snapshot: the default response covers the latest attempt that produced output,
and `?attempt=N` reads earlier attempts. Partial output from failed or
cancelled runs is exposed; articles later deleted from the project are counted
in the snapshot but omitted from `items`. Unknown attempts return `404`.

## Event feed

`GET /public/v1/projects/{project_slug}/events` is an immutable, ascending
project event feed retained for 90 days. It backs webhook recovery: consumers
that miss webhook deliveries replay the feed from their last processed cursor.
See [`../development/webhooks.md`](../development/webhooks.md) for the full
webhook and event contract.

- Each item carries an opaque `cursor`; pass the last processed one back as
  `?cursor=` to resume. `next_cursor` repeats the final item's cursor.
- `flow_id` is repeatable and limits results to specific flows. `type` is
  repeatable and limits results to specific event types (unknown types return
  `400`).
- Feed items use the same versioned envelope as webhook bodies: `id`, `type`
  (`agate.run.completed`, `agate.article.created|updated`,
  `stylebook.canonical.created|updated|deleted|merged`,
  `stylebook.canonical.evidence.changed`), `schema_version`, `occurred_at`,
  `flow`, `run` (id, attempt, url), `article_id` and `entity` (type, id) scope
  refs, the type-specific `data` payload, and `links` to the relevant public
  resources (run, run articles, article, or canonical entity).
- Synthetic webhook verification events never appear in the feed.
- A cursor older than the retention window returns `410` with
  `error.code=cursor_expired`; restart without a cursor. Malformed cursors
  return `400`.

## OpenAPI artifact

A filtered public-only OpenAPI document is committed at
[`public.openapi.json`](public.openapi.json). Regenerate after route changes:

```bash
uv run python scripts/export_public_openapi.py
```

When a public route gains or changes query/body fields, `include` tokens, filters, or
discovery values, update the Playground in `apps/api-playground` in the same change
(especially `src/lib/presentation.ts` include pickers and helper text). The Playground
loads OpenAPI for the catalog, but several controls are hardcoded and will not pick up
new tokens from the spec alone. See the
[`apps/api-playground` guide](../../apps/api-playground/README.md).

Core API serves this public-only contract without authentication at
`/public/v1/openapi.json`. The document contains only public paths and schemas
reachable from them, declares project API key Bearer authentication, and lists
production and local server URLs. Paths retain the `/public/v1` prefix, so
clients append them directly to the server URL. The full internal schema
remains available at `/openapi.json`.

## Preview: Stylebook cleanup

Routes under `/public/v1/projects/{project_slug}/stylebooks/{stylebook_slug}/cleanup` are a
**preview** for outside cleanup tools. They are tagged `cleanup-preview`, work with the scopes above,
and are deliberately left out of `/public/v1/openapi.json` and `public.openapi.json` until they
graduate. The API Playground lists their read operations under a separate **Cleanup (preview)**
group, loaded from `GET /public/v1/cleanup/openapi.json` (no key needed; it is the schema only).
Operations that change data (opening and closing runs, applying changes, starting reviews, and
writing recommendations) are not shown in the Playground. The
Stylebook is
always named in the path and must belong to the key's organization. The app's own `/openapi.json`
lists them. The design is tracked in the Stylebook cleanup API plan under `docs/plan/`.

The read routes (export, evidence, compare, checks, candidates, dismissals, integrity, capabilities),
the apply routes (with runs and an action ledger), Stylebook reviews, and recommendation write-back
are built. See [`cleanup.md`](cleanup.md) for the route list,
conventions, and the keyed contract.

## Related documentation

- [`agate.md`](agate.md) — internal Agate API conventions and orchestration
- [`core.md`](core.md) — Core API auth, projects, and API keys
- [`../architecture/overview.md`](../architecture/overview.md) — service and package boundaries
- [`apps/core-api/src/core_api/routers/public/`](../../apps/core-api/src/core_api/routers/public/)
  — public route implementation
- [`packages/backfield-entities/src/backfield_entities/public/`](../../packages/backfield-entities/src/backfield_entities/public/)
  — shared public query and serialization logic
