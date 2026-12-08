# Database architecture

`packages/backfield-db` is the source of truth for SQLModel tables, schema conventions,
encryption helpers, sessions, and Alembic migrations. Applications and other packages may query
these models but do not define parallel table contracts.

## Schema ownership

Table names identify their owning domain:

- `backfield_*` — tenancy, identity, credentials, secrets, and shared AI infrastructure.
- `agate_*` — flow definitions and execution.
- `substrate_*` — project-scoped ingested content, extracted entities, evidence, and search data.
- `stylebook*` — organization-scoped catalogs, canonicals, editorial metadata, relationships,
  activity, import/export jobs, and cleanup workflows.

All schema changes use the single Alembic chain under `packages/backfield-db/alembic`.

## Current tables

### Identity, access, and AI

- Organizations, workspaces, projects, and users:
  `backfield_organization` (optional `settings_json` for tenant preferences such as
  `map_default_viewport`), `backfield_workspace`, `backfield_project`, `backfield_user`.
  Projects store both their workspace and a direct Stylebook ownership reference. The direct
  reference and workspace are required and indexed. The Stylebook is set once at creation, either
  from an explicit same-organization choice or by copying the selected workspace's Stylebook.
  Composite foreign keys prevent projects and workspaces from retaining cross-organization
  ownership references. Users created with provisioning temporary passwords carry
  `must_change_password` until the password-change flow succeeds.
- Access grants and API keys: `backfield_organization_membership`,
  `backfield_workspace_membership`, `backfield_project_membership`,
  `backfield_api_credential`. Personal API credentials retain their owning `user_id` and are
  authorized against the owner's current enabled state, organization membership, and project
  access on every use. Ownerless personal rows fail closed. Ownerless `service` credentials are
  the explicit administrator-managed automation form. Revocation timestamps and hashes are
  retained; raw keys are never stored.
- Public request safety: `backfield_public_idempotency_record` stores a seven-day
  project/operation/key reservation, canonical request hash, linked Agate run, and
  retryable enqueue state (`pending` / `publishing` / `published`) with a Celery
  task descriptor. It never stores request bodies or credentials.
- Encrypted credentials: `backfield_project_secret`,
  `backfield_organization_integration_secret`.
- Shared AI catalog and accounting: `backfield_ai_model_config`,
  `backfield_ai_project_model_override`, `backfield_ai_default_model_role`,
  `backfield_ai_call_record`. Curated preset *shape* is shared package data in `backfield-db`;
  the live flagship and Jev decision lists are generated in `backfield-ai` from LiteLLM's model
  cost map.
  Provisioning snapshots only the operator's explicit selection into organization-owned rows.
  Core API and `backfield organization create` use the same generated catalog. `backfield-db`
  does not import LiteLLM.

### Agate execution

- `agate_graph` stores a project-owned graph spec and public-run gate.
- `agate_template` stores reusable graph specs.
- `agate_run` stores parent execution status, graph snapshot payload, result, and error state.
- `agate_processed_item` stores per-document input, immutable model result, review overlay,
  reviewed output, status, article provenance, and an optional link to an S3 ingestion ledger
  revision (`ingestion_ledger_id`).
- `agate_s3_ingestion_ledger` stores cross-run S3 Input object revisions keyed by project,
  `source_id`, `logical_item_id`, and `content_fingerprint`, with claim/lease state so unchanged
  objects are skipped within a project and failed or abandoned claims can retry.
- `agate_node_timing` stores per-node wall-clock measurements for processed items.

### Substrate content and entities

- Content: `substrate_article`, `substrate_image`, `substrate_article_meta`,
  `substrate_custom_record`. `substrate_article` stores optional timezone-aware
  `published` and `updated` timestamps from the ingest payload. They are
  independent of the calendar `pub_date`, and `(project_id, published)` and
  `(project_id, updated)` are indexed for public article search sorts.
- Generated vectors: `substrate_article_embedding`, `substrate_image_embedding`.
- Locations: `substrate_location`, `substrate_location_mention`,
  `substrate_location_mention_occurrence`, `substrate_location_cache`,
  `substrate_location_semantic_document`.
- People: `substrate_person`, `substrate_person_mention`,
  `substrate_person_mention_occurrence`, `substrate_person_semantic_document`.
- Organizations: `substrate_organization`, `substrate_organization_mention`,
  `substrate_organization_mention_occurrence`,
  `substrate_organization_semantic_document`.

Substrate entity rows are project-scoped. Their mention rows aggregate an entity's relationship
to an article; occurrence rows preserve individual evidence spans. Canonical linkage is nullable
and points from a substrate entity to a Stylebook canonical. `canonical_link_status` distinguishes
unlinked, pending, linked, and waived rows, while `canonical_review_reasons_json` records the
decision trace and suggestions.

Entity `source_details_json` describes the latest project-scoped ingest of the shared entity.
Item-local extraction identity belongs on the article-scoped mention:
`source_details_json.raw_entry_id` records the processed-item row anchor for that article. Review
enrichment prefers this article anchor, then a unique domain identity match; positional anchors on
shared entity rows are not trusted because sibling batch items may reuse the same list indexes.

### Stylebook

- Catalog and access: `stylebook`, `stylebook_membership`, `stylebook_slug_redirect`.
- Locations: `stylebook_location_canonical`, `stylebook_location_alias`,
  `stylebook_location_meta`.
- People: `stylebook_person_canonical`, `stylebook_person_alias`, `stylebook_person_meta`.
- Organizations: `stylebook_organization_canonical`, `stylebook_organization_alias`,
  `stylebook_organization_meta`.
- Relationships and history: `stylebook_connections` (identity scope `stylebook_id`; open-edge
  unique on ends + nature among non-closed rows; soft-close via `closed_at`),
  `stylebook_connection_evidence` (citations; cascade delete with parent),
  `stylebook_connection_nature_custom`, `stylebook_activity`. Preferred natures live in code
  (`backfield_entities.connections.natures`); see [`knowledge-graph.md`](knowledge-graph.md).
  Connection narrative lives on evidence only (no connection-level `description` /
  `evidence_json`). Stylebook Remove soft-closes (`closed_at`); public and Stylebook
  lists hide closed by default (`include_closed=true` to show). Reopen clears
  `closed_at`. Dynamic connections also materialize the newest explicit reported
  `current` / `former` evidence as `currentness`, `currentness_as_of`, and
  `currentness_evidence_id`; evidence stores `asserted_currentness`, while
  `currentness_review_source` identifies whether that assertion was reviewed by a model,
  entered manually, determined by a rule, or left unreviewed. `observed_at` is the
  source/reference time (article publication time when available).
  These fields are a currentness summary, not validity intervals or `as_of` history.
- Transfer and review workflows: `stylebook_bundle_job`, `stylebook_cleanup_dismissal`,
  `stylebook_cleanup_check_run`, `stylebook_cleanup_check_result`, `stylebook_review_run`, and
  `stylebook_review_verdict`. A review run (one in flight per Stylebook, enforced by a partial
  unique index) records phase progress, the model, the estimate, AI calls, and actual cost. Each
  check it runs is a `stylebook_cleanup_check_run` with `review_run_id`, and each result keeps its
  recommendation in `recommendation_json`. Candidate recommendations live in the candidate's
  `canonical_review_reasons_json`. `stylebook_review_verdict` caches the model's answer per question
  fingerprint so later reviews skip unchanged questions. Migration `087` dropped the earlier
  `stylebook_candidate_ai_review`, `stylebook_cleanup_ai_review`, and
  `stylebook_cleanup_ai_proposal` tables and their unaccepted proposals.
- Keyed cleanup API: `stylebook_cleanup_run` (a caller-opened grouping), `stylebook_cleanup_action`
  (the ledger: one row per applied item with its request, result, and before-state, written in the
  same transaction as the change), and `stylebook_canonical_redirect` (`merged_into`: a merged-away
  canonical id to its survivor, unique per Stylebook, entity type, and old id). A dismissal made by a
  cleanup run also records `reason_code` and `run_id`. See
  [`../plan/stylebook-cleanup-api-ledger.md`](../plan/stylebook-cleanup-api-ledger.md).

Canonical ids are UUID strings. Canonical slugs are unique within a Stylebook, and aliases are
unique by canonical plus normalized alias. A Stylebook belongs to one organization. The project's
direct `stylebook_id` is authoritative for project-scoped reads and runtime writes. Compatibility
slug or node parameters are accepted only when they match that assignment. A workspace's Stylebook
is only the default offered at project creation; changing it does not rewrite existing project
ownership.

Deleting a Stylebook reassigns projects, workspaces, and graph Stylebook refs, resets linked
substrate rows to pending, removes non-cascading dependents (activity, bundle jobs, cleanup rows, review runs, and cached
review verdicts), and deletes canonical trees before the catalog row itself.

## Shared entity field contracts

New entity domains follow the executable field-name contracts in
`packages/backfield-db/src/backfield_db/entity_contracts.py`:

- A substrate entity carries project ownership, display and normalized names, status, its
  type-specific canonical foreign key, link status and review reasons, external identity,
  identity fingerprint, source provenance, and timestamps.
- A mention links one substrate entity to an article and carries role, nature, review state,
  editor-change flags, source provenance, and timestamps.
- An occurrence links to a mention and preserves the grounded text, quote, character offsets,
  ordering, labels, suppression state, source provenance, and timestamps.
- A canonical carries Stylebook ownership, label, stable slug, status, optional primary-substrate
  compatibility link, and timestamps.
- An alias carries its type-specific canonical foreign key, original and normalized text,
  provenance, suppression state, and timestamps.
- A metadata row carries a project association, its type-specific canonical foreign key, a
  normalized metadata type slug, a typed scalar value (`text` / `number` / `boolean` columns),
  editor-change flags (`added` / `edited`), and creation time. Each canonical allows at most one
  live row per metadata type.

Type-specific models may add fields, but should not omit the shared contract without an explicit
architecture decision and matching test changes.

## Indexing

Models and migrations index expected ownership, join, queue, and lookup paths. Important
specialized indexes include:

- GIN full-text search over article headline, text, and URL for public article search;
- GIN full-text search over article headline and URL (body excluded) for project Articles
  discovery;
- GIN trigram indexes for canonical labels and aliases used by recall and cleanup;
- GiST indexes on location geometry, including geography-cast indexes used by radius queries;
- project plus H3 resolution/cell indexes for map aggregation;
- partial pending-candidate indexes on substrate entity tables;
- unique identity fingerprints within a project and canonical slugs within a Stylebook;
- unique project slugs within an organization, with organization/slug, organization/workspace,
  and organization/Stylebook lookup indexes;
- unique public idempotency keys within project and operation, plus expiry, run,
  and enqueue-state indexes for retention cleanup, run linkage, and publish recovery;
- processed-item run/status indexes for batch progress and finalization, plus run, node-type,
  activity-feed, cleanup-run, and AI-call aggregation indexes.

Postgres uses PostGIS, `pg_trgm`, pgvector, and H3. Migrations create required extensions and fail
when the database role cannot install them.

## Connections and pooling

Runtime services use `BACKFIELD_DATABASE_URL`; local Compose routes it through PgBouncer in
transaction pooling mode. Migration and database-administration commands prefer
`BACKFIELD_DATABASE_URL_DIRECT` so DDL bypasses PgBouncer.

`backfield_db.session.get_engine()` provides one process-wide engine. Postgres connections disable
psycopg server-side prepared statements for transaction-pool compatibility. Optional pool size
and overflow come from `BACKFIELD_SQLALCHEMY_POOL_SIZE` and
`BACKFIELD_SQLALCHEMY_MAX_OVERFLOW`. Local Compose maps worker-specific
`WORKER_BACKFIELD_SQLALCHEMY_*` vars onto those settings with defaults **2** / **1** so a nested
checkout during post-persist embedding auth does not exhaust a single-connection pool. API
statement and lock limits are applied with `SET LOCAL` per transaction. Short nested worker
writes can use `null_pool_session`; normal request and task code uses the shared engine and
releases sessions around long graph or model execution.

## Secrets

Project and organization integration secrets are encrypted before storage and decrypted only in
authorized runtime paths. `MASTER_ENCRYPTION_KEY` must be identical in every service that reads or
writes encrypted values.

Project secrets use unique `(project_id, key)` identities. Organization integration secrets use
unique `(organization_id, integration_key)` identities and hold shared provider credentials.
AI model rows reference those integration secrets rather than storing provider keys in model
configuration or call-accounting rows. AI call records retain routing, usage, cost, latency, and
safe error metadata; they do not store prompts or responses. Calls made by a Stylebook review carry
`organization_id`, `stylebook_review_run_id`, and `call_purpose` and may have no `project_id`; a
check constraint requires a project or a review run on each new row, so a review's spend can be
summed without a project.
