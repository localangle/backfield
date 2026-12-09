# Database migrations

Backfield has one Alembic chain in `packages/backfield-db/alembic`. Run it once as a standalone
operation; API and worker processes do not migrate on startup.

## S3 article outlet source repair

Rows persisted while S3 ingest wrote `substrate_article.external_source = backfield_s3_ingestion`
can be rewritten to the publication/outlet name (then URL host, then the text-fingerprint
source) with an operator command. This is not a schema migration.

```bash
backfield repair s3-article-sources
backfield repair s3-article-sources --apply
backfield repair s3-article-sources --project-slug general --json
```

Dry-run is the default. `--apply` commits updates. Unique-key collisions are skipped and listed;
those rows stay `backfield_s3_ingestion`. The command uses `BACKFIELD_DATABASE_URL`. After apply,
public `external_source` filters and facets use outlet names; `backfield_s3_ingestion` is no
longer a facet value for repaired rows.

## Connection knowledge-graph cutover

Phase A connection redesign landed as schema revisions `077_conn_kg_phase_a` and
`078_conn_kg_cutover` (open-edge unique index on Stylebook scope; drop connection
`description` / `evidence_json`; cascade-delete evidence with parent). New environments take
those revisions through the normal `make migrate` path. Offline data remaps for retained
databases were one-shot cutover work and are no longer exposed on the `backfield` CLI.

After cutover, Stylebook Remove soft-closes edges (`closed_at`); reopen clears it.
Public entity connection lists hide closed rows unless `include_closed=true`.
Hard-delete remains for internal/migrate paths only.

Downgrading `078` is unsupported on retained data: the dropped `description` / `evidence_json`
values are not restored, and recreating the legacy exact-edge unique index can fail once
soft-closed duplicates of an open edge exist. Prefer forward repair.

## Connection currentness

Revision `079_connection_currentness` adds reported currentness without introducing validity
intervals. Existing connections backfill to `unknown`, and existing evidence backfills to
`unspecified`; the migration does not guess whether retained relationships are current or former.
For article-linked evidence, `observed_at` is corrected to the article publication date when one is
available. Otherwise its existing value is retained.

The migration is additive and can run through the normal `make migrate` release task. After
deployment, new dynamic connection evidence can update the edge's reported current/former summary;
static connections and editorial `closed_at` lifecycle remain independent.

Revision `080_conn_currentness_review` adds `currentness_review_source` to distinguish
model-reviewed, manual, deterministic, and unreviewed evidence. Existing rows remain `unreviewed`;
this revision does not reclassify or backfill historical currentness.

Revision `081_conn_evidence_fk` sets `stylebook_connection_evidence.article_id` to
`ON DELETE SET NULL` so project teardown can remove articles without FK violations, and drops
redundant indexes superseded by composite keys (`stylebook_id` + endpoints, `connection_id` +
`created_at`, and the unused `currentness` btree).

## Historical connection inference

`backfield backfill connections` reuses the forward evidence, budget, resolution, and reinforce
paths. It requires an explicit project or Stylebook scope and defaults to dry-run:

```bash
backfield backfill connections --project-id 42 --limit 100
backfield backfill connections --stylebook-id 7 --after-article-id 12000 --limit 100 \
  --report connection-backfill.json
backfield backfill connections --project-id 42 --after-article-id 12000 --apply
```

The JSON report includes per-article diagnostics, budget-limited `unprocessed` candidate counts,
and `resume_cursor`; pass that value back through `--after-article-id` after an interruption.
`--start-article-id`, `--end-article-id`,
`--max-requests-per-article` (default and maximum 16), `--model`, and `--model-config-id` provide bounded
control. Apply mode is idempotent: it reinforces existing endpoint+nature edges, skips article
evidence already attached, and never closes existing edges.

## Local workflow

With the Compose stack configuration:

```bash
make migrate
```

This runs the one-off `migrate` service against Postgres through
`BACKFIELD_DATABASE_URL_DIRECT`.

When Postgres is reachable from the host:

```bash
make migrate-host
```

That command delegates to `backfield migrate`. The migration entrypoint ensures the database
exists, retries transient startup and connection failures, and applies `alembic upgrade head`.

After a schema change, run the repository's database validation and live migration/smoke flow
appropriate to the change. Do not use `SQLModel.metadata.create_all` as a deployment migration.

### Model and schema drift check

`make migrate-check` runs `alembic check` against the migrated database and fails when the ORM
models and the schema disagree on tables, columns, nullability, foreign-key delete rules, unique
constraints, or plain column indexes. CI runs it after the stack migrates a fresh database. Keep
the models and migrations in step: index names, `ondelete` rules, and uniqueness belong in both.

`alembic/env.py` excludes from the comparison what the models cannot describe:

- PostGIS-owned tables such as `spatial_ref_sys`.
- Indexes that exist only in migrations: partial (`WHERE`), non-btree (GIN, GiST, HNSW, trigram),
  and expression indexes. Define these in a migration with `op.create_index` or raw SQL; do not
  add them to the models.
- Unbounded `TEXT` versus `VARCHAR`, which SQLModel's `str` columns produce interchangeably.

## Deployment

Run `backfield migrate` or the `backfield-migrate` entrypoint as one release task before starting
updated application tasks. Do not let several services race to upgrade the same database.

Use a direct Postgres connection for migrations:

- `BACKFIELD_DATABASE_URL_DIRECT` is preferred for DDL and database creation.
- `BACKFIELD_DATABASE_URL` remains the runtime application connection and may point to PgBouncer.
- `BACKFIELD_ALEMBIC_ROOT` must point to the directory containing `alembic.ini` and `alembic/`
  when those assets are outside the installed Python package.

Back up production data before applying schema changes and verify the current
`alembic_version.version_num` when the upgrade path crosses a destructive warning.

## Active upgrade warnings

New environments use the normal migrate-before-app order. The bullets below document historical
hazards for upgrades that still cross these revisions (tenancy cutover was `068`–`072`; current
heads are far past that).

- The unified Stylebook review migration (`087_stylebook_review_run`) drops
  `stylebook_candidate_ai_review`, `stylebook_cleanup_ai_review`, and
  `stylebook_cleanup_ai_proposal`. AI review proposals that were never accepted are lost (accepted
  ones already changed the catalog); run a Stylebook review afterward to get fresh recommendations.
  Downgrading does not recreate those tables, and it deletes AI call records that belong only to a
  review run. Back up the database before running `make migrate` (or `backfield migrate`) across
  this revision on any database whose AI review history matters, including a local one.
- The organization-scoped project slug migration (`071_project_org_slug_scope`) permits the same
  project slug in different organizations and is an explicit exception to the normal
  migrate-before-app sequence. Environments that still need to cross `071` must use two
  deployments: first deploy organization-qualified readers and writers while the old global
  constraint remains; then verify every old reader is retired before applying `071`. Do not create
  cross-organization duplicate slugs between those phases. During the first phase, create requests
  can still be rejected by the old global constraint and return a temporary-unavailability conflict
  instead of a server error. A downgrade stops if cross-organization duplicates already exist.
- The project-scoped S3 ingestion ledger migration (`068_s3_ledger_project_scope`) permits
  otherwise-identical revisions in different projects. After such rows exist, downgrading to
  `067_s3_ingestion_ledger` cannot restore the former global uniqueness constraint without
  manually reconciling those rows. Prefer forward repair after deployment.
- The location-canonical UUID migration (`019_sb_loc_canon_uuid`) drops and recreates location
  canonical-linked tables and does not preserve their rows. A database whose current revision is
  before this migration must not be upgraded in place when that catalog data matters. Rebuild a
  disposable local database with `make reset-db`; use an explicit export/rebuild/import procedure
  for retained environments.
- Postgres upgrades require permission and server support for PostGIS, `pg_trgm`, pgvector's
  `vector` extension, and H3. The migration fails if a required extension cannot be installed.
  Provision those extensions before upgrading managed databases where the migration role cannot
  create them.

`make reset-db` is destructive: it removes the local database data. It is not an upgrade command
for retained environments.
