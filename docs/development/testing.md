# Testing

## Default validation

For Python, API, worker, and package changes:

```bash
make lint
make test
```

`make lint` runs Ruff across `packages`, `apps`, and `tests`.

`make test` runs package unit tests under `packages/*/tests` and the root `tests/` suite. Both
run in parallel across all CPU cores with `pytest-xdist`, so tests must not share files, ports, or
database state; use `tmp_path` and per-test engines. Running `uv run pytest <path>` directly stays
serial, which is easier for debugging a single failure.

For UI changes, also run frontend typecheck and unit tests, then build the affected production bundle:

```bash
make ui-typecheck
make ui-test
make agate-ui-build
make stylebook-ui-build
make api-playground-build
# or all UI production builds:
make ui-build
```

`ui-typecheck` and `ui-test` install locked dependencies in `packages/backfield-ui` and each app,
then run TypeScript checks and the package/app test suites. For `apps/agate-ui`, both targets run
`npm run sync-nodes` first so the gitignored node registry exists before `tsc` or tests.
`ui-typecheck` also runs ESLint on `apps/agate-ui` (`npm run lint`): React hook rule violations
fail the check; hook dependency warnings are reported without failing it.
The UI build targets install locked dependencies before running the production build.

## Test layout

- `packages/*/tests/`: focused package and runtime unit tests
- `tests/agate_api/`: Agate API integration tests
- `tests/core_api/`: Core API integration tests
- `tests/stylebook_api/`: Stylebook API integration tests
- `tests/entities/`: entity-domain tests
- `tests/contracts/`: cross-service schema, index, and runtime contract checks
- `tests/worker/`: worker behavior
- `tests/core_api/test_cleanup_review_api.py`: starting reviews, tool write-back, review queues,
  and parity between the Stylebook API and `/public/v1` review shapes
- `tests/entities/test_matching_channels.py`: the shared matcher's retrieval channels
- `tests/test_cleanup_openapi_contract.py`: fails when `docs/api/cleanup.openapi.json` is stale;
  regenerate with `uv run python scripts/export_cleanup_openapi.py`
- `tests/smoke/`: live-stack and specialized smoke harnesses

Shared root-test fixtures live in `tests/conftest.py`.

## Live-stack smoke tests

Start the stack before running a live lane:

```bash
make up-detached
```

Provision an administrator with `backfield init` or `backfield seed` (not HTTP/env bootstrap):

```bash
backfield seed \
  --admin-email smoke@local.test \
  --admin-password-file /tmp/backfield-admin-password
```

Common Make targets:

- `make smoke-fast`: auth, basic Agate, basic Stylebook, and cleanup API checks (no external LLM
  required). The cleanup check creates a throwaway service key and two "Smoke cleanup" places,
  opens a run, dry-runs then applies one merge, reads the ledger and `merged_into` resolution
  back, and removes everything it created (`SMOKE_KEEP_DATA=1` keeps it)
- `make smoke`: the primary Agate-to-Stylebook handoff, including Starter flow execution and
  persisted output (needs configured model credentials)
- `make smoke-observability`: EMF metric emission plus optional live success/failure run checks;
  see [`../operations/observability.md`](../operations/observability.md)

Specialized smoke scripts remain available under `tests/smoke/`. Run them directly when you need a
focused lane:

```bash
uv run python -u tests/smoke/smoke_worker_async.py
uv run python -u tests/smoke/smoke_stylebook_editorial.py
uv run python -u tests/smoke/smoke_stylebook_import_export.py
uv run python -u tests/smoke/smoke_s3_batch.py
uv run python -u tests/smoke/place_geocode_smoke.py
uv run python -u tests/smoke/smoke_people_stack.py --via-agate-api
uv run python -u tests/smoke/smoke_webhooks.py
```

The webhook smoke starts a local HTTP callback receiver, creates and verifies a
webhook endpoint, runs a subscribed flow, checks the signed delivery, retry
classification against a failing receiver, the public event feed, and the
run-articles endpoint. It needs the local Compose defaults
(`BACKFIELD_WEBHOOKS_ENABLED=1`, `BACKFIELD_WEBHOOK_ALLOW_PRIVATE_DESTINATIONS=1`)
and containers that can reach the host via `host.docker.internal` (override with
`SMOKE_WEBHOOK_CALLBACK_HOST`). See
[`webhooks.md`](webhooks.md) for the delivery contract. It is deterministic —
no external LLM or geocoder calls.

The place-geocode smoke exercises live provider credentials. For named,
addressable places, confirm the audit shows the expected Brave Web → Brave
Place → DuckDuckGo progression and that a provider is selected only after a
complete address is found. Use the focused unit fixtures for deterministic
address assertions; do not rely on changing live search rankings in `make test`.

For an on-demand local regression over prior Needs-review and successful
`place`, `street_road`, `natural`, and `address` rows (gitignored
corpus/results under `tests/smoke/artifacts/`):

```bash
uv run python -u tests/smoke/geocode_ondemand.py --build --run
```

The handoff and extract lanes need credentials for their configured model. For local runs, configure
them through **Settings → AI models**; trusted CI may inject provider keys into a temporary root
`.env` as an unattended fallback. The deterministic fast, editorial, import/export, and S3 batch
lanes do not require external LLM or geocoder calls.

Session-shaped smoke configuration:

- `SMOKE_EMAIL`, `SMOKE_PASSWORD`: Core login; `make smoke` uses service Bearer auth when omitted
- `SMOKE_WORKSPACE_SLUG`, `SMOKE_PROJECT_SLUG`: target scope
- `SMOKE_POLL_TIMEOUT_SECONDS`, `SMOKE_POLL_INTERVAL_SECONDS`: polling behavior
- `SMOKE_AGATE_BEARER`: override the Agate Bearer token
- `SMOKE_KEEP_DATA=1`: retain temporary graphs, runs, canonicals, and entity rows for inspection

Most live DB-writing lanes remove their temporary data by default.

### Connection inference validation

Candidate, batching, resolution, writer, and DB Output coverage lives in:

```bash
uv run pytest -q tests/entities/test_connection_candidate_pairs.py \
  tests/entities/test_connection_candidate_batching.py \
  tests/entities/test_connection_proposal_resolution.py
uv run pytest -q tests/worker/test_worker_db_output_auto_connections.py
```

Before applying historical inference, run `backfield backfill connections` without `--apply` on a
representative scoped sample. Review candidate source/rejection counts, accepted previews,
ambiguous conflicts, requests per article, elapsed time, and false positives. Runtime changes to
inline or deferred inference also require `make smoke`.

## When to run what

- Documentation-only changes: targeted link or command checks when examples changed
- Python/backend changes: `make lint` and `make test`
- Database changes: default validation plus the relevant migration and live-stack path
- Runtime/integration changes: default validation plus `make smoke-fast` and/or `make smoke`
- UI changes: default validation plus `make ui-typecheck`, `make ui-test`, the affected UI build,
  and a manual browser pass when interaction behavior changed

Use the starter geocode flow—Text Input → Place Extract → Geocode → Backfield Output—as the primary
end-to-end regression path. Add focused tests when changing API names, queue names, statuses, output
schemas, graph handles, or entity reconciliation rules.

## CI contract (fork-safe)

GitHub Actions uses Python 3.11 and Node.js 20 on
[localangle/backfield](https://github.com/localangle/backfield).

On pull requests and pushes that run CI:

1. syncs all Python workspace packages
2. runs `make lint`
3. runs `make ui-typecheck ui-test`, builds all three production UIs, and checks same-origin bundles
4. builds the production API and worker images
5. runs `make test` split across three machines (see below)
6. secret-scans the tree
7. starts backend Compose services, waits for API health, seeds a fixed smoke user with
   `backfield seed`, and runs **`make smoke-fast`**

**Provider-dependent golden-path smoke** (`make smoke` / `smoke-handoff`) runs only on **trusted
canonical** workflows: the `localangle/backfield` repository, on pushes or on pull requests whose
head branch is in the same repository. That job requires `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`
as a repository secret. Fork pull requests do not receive those secrets and are expected to rely on
`smoke-fast` plus lint/test/UI/image checks.

All checks, including both smoke jobs, start in parallel; each smoke job builds its own stack on a
fresh database. Artifact publishing waits for every check. A new push to a pull request cancels
that pull request's older run; runs on `main` are never cancelled.

The `test` job runs as three shards, `test (shard 1/3)` through `test (shard 3/3)`. Each sets
`BACKFIELD_TEST_SHARD` (for example `2/3`), and the root `conftest.py` keeps a stable, hash-based
third of every test suite, so new tests and folders are covered automatically. To reproduce one
shard locally, run `BACKFIELD_TEST_SHARD=2/3 make test`.

Successful pushes to `main` on the canonical repository may additionally publish immutable
production artifacts when artifact publisher configuration is present. See
[deployment](../operations/deployment.md).
