# Runtime configuration

Backfield services are configured through environment variables. Keep connection strings and secrets
out of images, use the same shared values on every service that participates in a contract, and
distinguish pooled runtime database traffic from direct administrative traffic.

This document describes configuration for local Compose and for systems that consume published
artifacts. **Production self-hosting from this checkout is unsupported**; first administrators are
provisioned with `backfield seed` / `backfield init`, not environment-variable admin bootstrap.

Day-to-day operators usually need only the **Required** section. Everything under **Advanced** has
working code defaults—override when diagnosing capacity, rate limits, or soft-timeouts.

## Required

### Service identity and routing

- `BACKFIELD_CLIENT`: trusted deployment slug used as the EMF `Client` dimension. Required when
  application metrics are enabled; see [`observability.md`](observability.md).
- `BACKFIELD_ENV`: deployment label on structured log lines; defaults to `development`. Core API
  also uses `BACKFIELD_ENV=production` to apply production cookie behavior.
- `BACKFIELD_HTTP_PATH_PREFIX`: optional prefix stripped before API routing, such as `/api/agate`
  or `/api/stylebook`.
- `APP_VERSION`, `GIT_SHA`, `BUILD_TIME`: build identity returned by API `/version` and emitted at
  worker startup.
- `UI_ORIGIN` / `UI_ORIGINS`: allowed browser origins for API access.
- `PLAYGROUND_ORIGIN`: exact Playground origin allowed by Core and Stylebook API CORS for that
  deployment (for example `https://playground.{organization-slug}.backfield.news`). Local Compose
  already allows `http://localhost:5176` through `UI_ORIGINS` / localhost defaults.
- `PLAYGROUND_ORIGIN_REGEX`: optional CORS origin regex. Defaults to empty; leave unset in
  production and prefer an exact `PLAYGROUND_ORIGIN` per tenant deployment.

All APIs and the worker emit JSON lines to stderr. API request logs exclude health/version paths and
carry shared context such as service, environment, request ID, client, run ID, and job ID. Celery
tasks emit task start/end events.

Health endpoints are `GET /health` on Agate API, Stylebook API, and Core API.

Frontend cross-app destinations are build-time Vite settings. `VITE_AGATE_UI_ORIGIN` and
`VITE_STYLEBOOK_UI_ORIGIN` override tenant sibling-app discovery, `VITE_HELP_URL` overrides the Help
destination (default `https://docs.backfield.news`), and `VITE_PLAYGROUND_URL` overrides the hosted
API Playground destination. Local Agate and Stylebook builds otherwise link to
`http://localhost:5176`; production builds derive
`https://playground.{organization-slug}.backfield.news`. A custom `VITE_PLAYGROUND_URL` may contain
the literal `{organization_slug}` placeholder or identify a fixed tenant deployment.

### Database

- `BACKFIELD_DATABASE_URL`: application database connection string.
- `BACKFIELD_DATABASE_URL_DIRECT`: direct PostgreSQL connection for migrations and administrative
  commands. Migration tooling prefers this value when present.
- `BACKFIELD_ALEMBIC_ROOT`: directory containing `alembic.ini` and `alembic/`; the Agate API
  production image sets it.

Local Compose routes runtime traffic through PgBouncer in transaction mode and sends migration
traffic directly to PostgreSQL.

### Authentication and encryption

- `MASTER_ENCRYPTION_KEY`: one Fernet key shared by Agate API, Core API, Stylebook API, and worker.
  It protects project and organization integration secrets.
- `SESSION_SECRET`: **required** signing key shared by every service that verifies the session
  cookie. There is no built-in application default; unset or empty values fail when creating or
  verifying session tokens (not at package import). Local Compose may inject a development default
  when the variable is absent from the host environment; `backfield init` generates a value into
  `.env`. Never reuse Compose development defaults outside local development.
- `SESSION_COOKIE_DOMAIN`: **optional**. When unset or blank, Core API omits the cookie `Domain`
  attribute (host-only cookies). Set it only when sibling hosts must share a session (for example
  a production cookie domain consumed by a separate deployment system). The tenant Playground
  requires a shared parent domain such as `.backfield.news` so its requests to the tenant Core and
  Stylebook APIs include the signed-in session.
- `SERVICE_API_TOKEN`: Bearer token for service-to-service access (comma-separated for multiple).

Never use Compose development defaults in a deployed environment. An empty environment value is not
equivalent to an unset value and can mask a safe local default with an unusable secret.

### Redis and Celery (core)

- `REDIS_URL`: Celery broker/backend for Agate enqueueing, worker execution, Core public run
  triggers, public API rate limiting, and asynchronous Stylebook jobs.
- `CELERY_QUEUE`: queue name; defaults to `agate`.
- `CELERY_WORKER_CONCURRENCY`: prefork child count; defaults to 16 in the worker image.

The worker app name is `agate_worker`. Queue task families include whole-run and per-item execution,
S3 batch setup/finalization and reviewed-output synchronization, Stylebook bundle transfer, semantic
reindexing, and Stylebook reviews.

### Credentials (Settings first)

Configure AI credentials through **Settings → AI models** and platform credentials through
**Settings → Integrations**. Project overrides take precedence over organization integrations.
The worker overlays those secrets into the process environment for each run.

Provider-shaped environment keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`,
`OPENROUTER_API_KEY`, `AZURE_API_KEY` / `AZURE_API_BASE`, `PELIAS_API_KEY`, `GEOCODIO_API_KEY`,
`BRAVE_SEARCH_API_KEY`) remain a **CI / operator fallback** when Settings is empty—not the normal
credential-management path. Local bootstrap does **not** copy them into project secrets.

An extraction node with no model set, and no catalog pin, uses `gpt-6-luna` (previously
`gpt-4o-mini`). The worker's `DEFAULT_MODEL` environment value overrides that fallback.

The Settings preset dropdown is generated from LiteLLM's model cost map at process start. LiteLLM
fetches that map from GitHub unless `LITELLM_LOCAL_MODEL_COST_MAP=true`, which forces the JSON
bundled in the installed package. `STYLEBOOK_API_URL` and `SERVICE_API_TOKEN` enable worker/node
access to Stylebook caching and APIs.

### Stylebook bundles (when used)

- `STYLEBOOK_BUNDLE_S3_BUCKET`: staging bucket for Stylebook import/export. Bundle job routes return
  503 when unset.
- `STYLEBOOK_BUNDLE_S3_PREFIX`: object prefix; defaults to `stylebook-bundles`.
- `AWS_S3_ENDPOINT_URL`: optional S3-compatible endpoint.
- `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, optional `AWS_SESSION_TOKEN`: explicit credentials
  when the standard AWS credential chain or task role is unavailable.

Set bundle configuration on both Stylebook API and worker. In local Compose, put bundle variables in
the root `.env`. Do not add an empty `${STYLEBOOK_BUNDLE_S3_BUCKET}` service override: Compose
environment entries take precedence over `env_file` and would mask the configured value.

### Local workspace bootstrap

- `BACKFIELD_LOCAL_BOOTSTRAP`: Agate API startup ensures the default workspace/project. Compose
  defaults to `1`. It does **not** sync provider API keys into project secrets.

This flag does **not** create users or administrators. Provision the first admin with
`backfield init` or `backfield seed` only. See [local setup](../development/local-setup.md).

### Feature gates operators may flip

- `BACKFIELD_PARALLEL_GRAPH_LEVELS`: enables predecessor-ready node execution inside one item.
  Defaults to `1` in Compose; set `0` for sequential topological execution.
- `BACKFIELD_STRICT_CANONICAL_GATES`: deterministic autolink safeguards are enabled when unset or
  set to `1`. Set `0` only for diagnosis.
- `BACKFIELD_WEBHOOKS_ENABLED` / `BACKFIELD_WEBHOOK_ALLOW_PRIVATE_DESTINATIONS`: webhook delivery
  controls (local Compose enables both; keep private destinations off outside local testing).

## Advanced

Override these when diagnosing capacity, provider rate limits, soft-timeouts, or public API abuse.
Defaults are tuned for normal local and deployed workloads.

### Database pools and timeouts

- `BACKFIELD_SQLALCHEMY_POOL_SIZE`, `BACKFIELD_SQLALCHEMY_MAX_OVERFLOW`: per-process SQLAlchemy
  pool settings. SQLAlchemy defaults are 5 and 10 when unset. Local Compose APIs use 3 / 2.
- `WORKER_BACKFIELD_SQLALCHEMY_POOL_SIZE` / `WORKER_BACKFIELD_SQLALCHEMY_MAX_OVERFLOW`: mapped onto
  the worker process pool (Compose defaults **2** / **1**).
- `BACKFIELD_PG_STATEMENT_TIMEOUT_MS`, `BACKFIELD_PG_LOCK_TIMEOUT_MS`: PostgreSQL statement and lock
  limits (Compose APIs use 30000 and 5000).
- `PGBOUNCER_DEFAULT_POOL_SIZE`: server connections per db/user (default **32**, capped by
  `MAX_DB_CONNECTIONS=80`).

Each Celery child owns a pool, so worker concurrency multiplies database capacity requirements.

### Celery process hygiene

- `CELERY_PREFETCH_MULTIPLIER`: defaults to 1.
- `CELERY_MAX_TASKS_PER_CHILD`: defaults to 1 to release retained Python heap between articles.
- `CELERY_MAX_MEMORY_PER_CHILD_KB`: defaults to 1048576 (1 GiB).
- `CELERY_LOG_LEVEL`: defaults to `info`.

### Execution timeouts and concurrency

- `AGATE_NODE_TIMEOUT_S`: async node wall-clock timeout; default **1200**.
- `EXTRACT_LLM_ATTEMPT_TIMEOUT_S`: longest a single extract-node model request may take before
  retry; default **120** (capped by the node's `llmTimeout`). `0` gives each request the whole
  budget.
- `TASK_SOFT_TIME_LIMIT` / `TASK_HARD_TIME_LIMIT`: Celery limits for processed items; defaults
  **1500** / **1800** (above the node timeout with buffer).
- `TASK_STALE_RUNNING_GRACE_S`: extra time before an over-limit running item is stale; default 300.
- `BATCH_ORPHAN_RUNNING_AFTER_S` / `BATCH_ORPHAN_RECONCILE_INTERVAL_S`: claim recovery; defaults
  120 / 30.
- `CANONICAL_ADJUDICATION_MAX_CONCURRENT`: parallel LLM calls per Backfield Output domain pass;
  default **12**.
- `STYLEBOOK_REVIEW_MAX_CONCURRENT`: parallel LLM calls within one Stylebook review run; default
  the smaller of `CANONICAL_ADJUDICATION_MAX_CONCURRENT` and **3**, so review progress writes stay
  within the worker's small database pool.
- `DBOUTPUT_MAX_CONCURRENT_PERSISTS`: Redis-backed cap on concurrent transactional persistence;
  default **12** (`0` disables). Embedding / connection inference run after the slot is released.
- `DBOUTPUT_PERSIST_LOCK_TTL_S`: persistence-gate lock lifetime; default 1800.

Semantic embedding and automatic connection inference both run **after** the persistence slot is
released (best-effort; failures do not roll back the persisted article).

### Geocode / Overpass

Fleet-wide geocoder HTTP concurrency (Redis slots; `0` disables that provider's gate):

- `GEOCODE_PELIAS_MAX_CONCURRENT`: default **20**
- `GEOCODE_PELIAS_MAX_RPS`: default **10** (keep at Geocode Earth's hard cap unless quota rises)
- `GEOCODE_NOMINATIM_MAX_CONCURRENT`: default 1
- `NOMINATIM_LOOKUP_BUDGET_S` (60), `NOMINATIM_COOLDOWN_S` (60, `0` off),
  `NOMINATIM_SEARCH_CACHE_TTL_S` (21600, `0` off)
- `GEOCODE_GEOCODIO_MAX_CONCURRENT`: default 8
- `GEOCODE_OVERPASS_MAX_CONCURRENT`: default 3
- `GEOCODE_REQUEST_GATE_TTL_S`: default 120
- `GEOCODE_MAX_CONCURRENT`: per-article GeocodeAgent fan-out; default **10**
- `GEOCODE_DB_MAX_CONCURRENT`: Stylebook cache lookups holding a DB connection at once; default 1

Overpass:

- `OVERPASS_API_URL`, `OVERPASS_MIRROR_URLS`, `OVERPASS_USER_AGENT`
- `OVERPASS_MAX_CONCURRENT` (default **4**), `OVERPASS_QUERY_STAGGER_S` (default **0.5**)
- `OVERPASS_LOOKUP_BUDGET_S` (45), `OVERPASS_REQUEST_TIMEOUT_S` (30),
  `OVERPASS_ATTEMPTS_PER_ENDPOINT` (2), `OVERPASS_COOLDOWN_S` (60, `0` off)

Prefer lowering `S3_BATCH_MAX_INFLIGHT` or worker concurrency over raising Pelias RPS when
soft-timeouts appear.

### S3 / JSON batch intake

- `S3_BATCH_MAX_INFLIGHT`: sliding window of in-flight processed items; default **100** (`0` =
  unlimited). Dispatch interleaves longest and shortest article bodies.
- `S3_BATCH_INTAKE_CHUNK_SIZE` (50), `S3_BATCH_FETCH_WORKERS` (16), `S3_BATCH_RAMP_SECONDS` (60):
  streaming intake for large prefixes.

### Public API rate limits and cleanup ceilings

- `BACKFIELD_PUBLIC_RATE_LIMIT_ENABLED`: defaults to `1`.
- `BACKFIELD_PUBLIC_RATE_LIMITS`: optional JSON object overriding per-key per-minute buckets.
  Defaults: `{"reads":600,"search":60,"runs":5,"cleanup_export":30}`. Project-aggregate buckets are
  four times each per-key limit. Redis errors fail open.
- Legacy single-bucket vars (`BACKFIELD_PUBLIC_RATE_LIMIT_READS_PER_MINUTE`, `_SEARCH_`, `_RUNS_`,
  `_CLEANUP_EXPORT_`) still work when set; a bucket named in the JSON object wins over its legacy
  var.
- `BACKFIELD_CLEANUP_SNIPPET_MAX_CHARS`: longest cleanup evidence snippet; default 500 (`0` off).
- `BACKFIELD_CLEANUP_CEILINGS`: optional JSON object overriding per-run apply caps. Defaults:
  `{"merge":5000,"edit":5000,"alias":5000,"dismissal":5000,"decision":5000,"retirement":500,"deletion":200}`.
- Legacy `BACKFIELD_CLEANUP_CEILING_<OPERATION>` single keys still work when set.
- `BACKFIELD_REVIEW_CONFIRM_MODEL_CALLS`: estimated AI calls above which starting a Stylebook
  review needs explicit confirmation (the start request answers `409` with the estimate until it
  is resent with `confirm`). Default 5000; `0` asks whenever any AI calls are expected. Read by the Stylebook API and Core
  API when estimating or starting a review.

### Flow S3

Configure S3 Input and S3 Output credentials through project or organization integrations. Bucket,
prefix, and region remain flow-node settings. Worker environment credentials are a compatibility
fallback. `AGATE_TIMEZONE` controls S3 Output date partitions (default `America/Chicago`).

An optional role ARN (`platform.storage.s3_role_arn`, worker env `BACKFIELD_S3_ROLE_ARN`) tells the
worker to call `sts:AssumeRole` with those keys on each flow S3 client. Stylebook bundle storage
does not assume this role.

### Run execution context (not operator config)

The worker binds project / organization / graph / run identity through a typed
`run_execution_context` for each task. Nodes read that context instead of ambient
`BACKFIELD_PROJECT_ID`-style environment injection. Legacy env fallbacks remain for unit tests and
ad-hoc scripts.
