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

## Copies of stored outlines

A place that is linked to a stored boundary reads its shape from the boundary store (see
[boundary containment](../architecture/boundary-containment.md#the-shape-of-a-linked-place)). Rows
from before that change still have a full copy of the outline. Revision `banner_010_cache_boundary`
adds the link to the location cache and removes no copy. An operator command removes them:

```bash
backfield boundaries remove-copies --json > remove-copies-preview.json
backfield boundaries remove-copies --apply
```

1. Stop every API and the worker. Leave the database running. Do not load boundaries until step 6
   is done.
2. Run the migration.
3. Run the command of the new version without `--apply`, and save its report to a file as above.
   Read the counts, and keep the file. Do not write over it when you run a preview again.
4. Run it with `--apply`.
5. Start the new version of every service.
6. Ask each editor to reload the open Backfield and Stylebook pages before they edit.

A page from before the start still runs the old code, and sends the outline that it has in memory.

- When an editor saves an unchanged map, nothing happens while the outline is the same. After a load
  changed the outline, the old one goes on the row as a shape of its own and ends the link.
- When an editor uses "Adopt", a record that had another shape gets a copy of the outline and no
  link.

Later loads then do not update the row. To correct a Stylebook record, open one of its saved
places that is still linked, and use "Adopt for canonical". To correct a saved place, use "Apply to
linked saved places" on a linked record, or process a story that names the place again.

Stop all services first, because the old and the new version must not run together. The new APIs and
the new worker write the link and no copy, and an older service reads only the copy. It would miss
such a place in its searches and maps.

Run the command before the new services start, because it also corrects the map cells that are older
than the outline, and the type and the kind of a linked row that has those of another shape. A layer
that was loaded again before this version left such cells. The new searches use the current outline
at once, and the map would still count such a place in its old cell. A load between the migration and
the command makes more copies differ from the outline, and the command then leaves those copies.

The command is separate from the migration, because the migration has no way to know that the old
services are gone. It covers saved places, Stylebook records, and location cache rows, commits after
each batch, and is safe to repeat or to stop. It needs only the database and
`BACKFIELD_DATABASE_URL_DIRECT`, and no running service.

A saved place or a record changes only when its shape is exactly the stored outline. The report
lists the ids of the rows with another shape, and they stay as they are. Such a shape is a copy from
before a layer was loaded again, or one that a person wrote with SQL. No search or map reads it. The
next story that links the place empties it. When a load removes the boundary, the row loses its link
and keeps this shape, and the searches then read it. The report of the load lists these rows.

A linked row has the type and the kind of the outline (`MultiPolygon`, `boundary`). When a row with
another shape had others, the command replaces them. The file from step 3 is the only sure record of
the old ones (`replaced_types`). The command prints the report of `--apply` at its end, so an
interrupted run prints none, and the next run no longer finds the old values. Services and loads are
stopped from step 1, so the file is still correct in step 4. The shape itself gives the type again later, but not the kind: a polygon then stays
`boundary`. For a Stylebook record the kind matters, because the geocode agent does not replace the
shape of a record that is a `boundary` or a `caller_box`. If the old kind was another one, such as
`llm_box`, set `geometry_kind` again with SQL after the row lost its link or after `restore-copies`.

A cache row gets its link from the geocoder's answer that it keeps, when that boundary still exists
and the project can see it. Its shape goes, also when it is older than the stored outline, because
no person edits the cache. When the boundary is gone, or the project cannot see it, and the shape is
a MultiPolygon, the command deletes the row and reports the number. Every stored outline is a
MultiPolygon, so the shape is most likely an outline that no layer has any more. The next lookup of
the same text asks the geocoder again. A row with a point, a line, or a box stays, because that
shape is from an earlier answer.

The migration builds an index on `backfield_boundary` and blocks loads of boundaries while it does.
With the 561 boundaries of one state it takes less than 0.1 seconds.

PostgreSQL reuses the freed space. `VACUUM FULL` on the three tables returns it to the disk, and it
locks each table while it runs.

To run older code again, look at how far the rollout came:

- **After step 2 or 3** nothing has changed but the schema, and the older code ignores the new
  column. Start the older version.
- **From step 4 on**, also when the command stopped halfway, put the copies back first:

1. Stop every API and the worker. Leave the database running. Do not load boundaries until step 5 is
   done.
2. Run `backfield boundaries restore-copies` of the new version and read the counts.
3. Run `backfield boundaries restore-copies --apply`.
4. Downgrade the schema only if you want to. The older version works with the new schema. A
   downgrade before step 3 loses the links of the cache rows.
5. Start the older version of every service, and ask each editor to reload the open pages.

A load during these steps can set the map cell of a changed outline on a row that the command has
already done. The older version would then find the place by its old shape and count it in the new
cell.

The command needs only the database, and it is safe to repeat or to stop. It does these things:

- It writes a copy of the outline, and the map cell of the outline, on each linked row that has no
  shape. A row that already has a shape keeps it.
- It completes a row that has its own shape in only one column. The other column is empty or holds a
  copy of the outline, and gets that shape. The older version searches by `geometry` and shows
  `geometry_json`. The command does not change a row whose shape cannot be converted. The report lists
  it, and the command then ends with status 1. Correct these rows and run the command again, or
  accept that the older version can miss them or show a wrong shape.
- It keeps both shapes of a row that has two different ones, neither of them the outline. The older
  version searches by one and shows the other, as it did before the upgrade. The report lists these
  rows, and they do not change the status of the command.
- It computes the map cell, the type, and the kind again for each linked row that kept another
  shape. The older version searches by that shape, and `remove-copies` had set the cell of the
  outline.
- It removes the link of the cache rows, also when the schema stays. The older worker does not know
  that link: it would store the shape of another boundary next to it. The link goes into the
  geocoder's answer that the row keeps, and the next `remove-copies` reads it there.

It does not bring back the cache rows that `remove-copies` deleted, or the shape of a place whose
boundary a load removed. To move to the new version again, start with step 1 of the rollout. The
migration step does nothing when the schema was not downgraded.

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

## Embedding columns of any length

Revision `089_embedding_any_dimension` changes `embedding` on the five embedding tables
(person, location, and organization semantic documents, article embeddings, image embeddings)
from `vector(1536)` to the dimensionless `vector` type. Stored values do not change. See
[runtime configuration](runtime-configuration.md) for how search compares vectors afterward.

- **Upgrade.** Postgres changes only the column's type modifier. It does not rewrite the tables.
  The lock is short (milliseconds), and no extra disk is used.
- **Downgrade.** It restores `vector(1536)`, and Postgres then rewrites each table. Before it
  alters anything, it locks all five tables and counts the rows whose vector length is not 1,536.
  If any table has such rows, it stops with each table and its count, and it changes nothing. It
  never deletes data.
- **Run order, both directions.** Stop the worker and every API process, run
  `backfield migrate` (or `alembic upgrade` / `alembic downgrade`), then start the target
  version. The downgrade must run with every writer stopped, from its check to its commit.
- **Measured on a synthetic database** with 35,000 article embeddings, 35,000 image
  embeddings, and 900,000 semantic documents (8.2 GiB, all vectors 1,536 long), on a
  workstation SSD:

  | Direction | Rewrite | Lock held | Elapsed | Extra disk at peak |
  |---|---|---|---|---|
  | Upgrade | No (file nodes unchanged) | 0.014 s | 1.1 s, including process start | None |
  | Downgrade | Yes, every table and its TOAST table | 63 to 85 s | 63 to 85 s | About 8.1 GiB (the five tables twice, until commit) |

  The downgrade's length check alone took 3.4 s. The upgrade needs no maintenance window beyond
  the normal stop and start. The downgrade does: plan for a lock of a minute or more at this
  size, and free disk equal to the size of the five tables.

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
