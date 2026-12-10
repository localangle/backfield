# Troubleshooting

Start with:

```bash
backfield doctor
backfield ps
backfield logs --no-follow
```

Filter logs to a service when the failure is isolated:

```bash
backfield logs agate-api worker
```

## The CLI cannot import `backfield_cli`

Run from the repository root:

```bash
make bootstrap
backfield doctor
```

The launcher repairs a failed import probe, but a partial `uv sync` from an app or package directory can leave stale editable installs. Use `uv sync --all-packages` at the root. Do not use `uv run backfield`; `backfield` is a repository launcher, not a Python console-script entry point.

## Initialization or API startup times out

Inspect container state and the failing API:

```bash
docker compose -f infra/docker-compose.yml ps
docker compose -f infra/docker-compose.yml logs agate-api
```

`backfield init` checks readiness inside each API container. If a container is healthy but the host URL fails or returns unexpected content, another host process may own port 8000, 8003, or 8004. Stop that process or change the port mapping.

Compose orders migrations before database-dependent services. On a cold volume, migration failure can prevent Core API and the worker from starting; inspect the one-off `migrate` service logs.

## A run remains pending

Check:

1. worker logs for startup or task errors
2. Redis connectivity and `REDIS_URL`
3. that producer and worker use the same `CELERY_QUEUE` (`agate` by default)
4. that the worker has the graph's provider credentials

For a batch with many UI items marked Running but few active Celery tasks, old claims may remain after child crashes. The worker reconciles inactive claims when running rows exceed concurrency **or** exceed the inspected active Celery task count, throttled by `BATCH_ORPHAN_RECONCILE_INTERVAL_S` and aged by `BATCH_ORPHAN_RUNNING_AFTER_S`. After reconciliation, retry failed items from Agate UI.

## APIs slow down during a large run

Look for long Backfield Output persistence and database timeout errors. API statement/lock timeouts are intended to fail contended reads instead of hanging indefinitely.

Inspect PgBouncer:

```bash
psql postgresql://postgres:postgres@localhost:6432/pgbouncer -c 'SHOW POOLS;'
psql postgresql://postgres:postgres@localhost:6432/pgbouncer -c 'SHOW STATS;'
```

If PostgreSQL reports too many clients, remember that every Celery child has its own SQLAlchemy pool. Reduce worker pool size/overflow, lower `DBOUTPUT_MAX_CONCURRENT_PERSISTS` / `CANONICAL_ADJUDICATION_MAX_CONCURRENT`, reduce `CELERY_WORKER_CONCURRENCY`, tune PgBouncer capacity, or raise PostgreSQL capacity in the deployment. Local Compose defaults the worker pool to size 2 with overflow 1 so nested checkout during post-persist embedding auth does not hit QueuePool timeouts; raising persist or adjudication caps increases write fan-in and is not a reason to grow the pool further. Long-lived processes should use the shared `get_engine()` rather than creating extra engines; use `null_pool_session()` for short nested writes while an outer pooled Session is held.

If Backfield Output repeatedly reports deadlocks, workers may be updating the same shared entity row (locations, people, organizations). Persist locks the existing shared rows an article touches up front, in ascending id order, using `FOR NO KEY UPDATE` so foreign-key checks from mention rows do not block on them; after a model call it re-locks in the same order. Remaining deadlocks are retried up to 10 times with a 0.5s–8s jittered exponential backoff (long enough for the competing persist to commit). Lower `CELERY_WORKER_CONCURRENCY` or `DBOUTPUT_MAX_CONCURRENT_PERSISTS` temporarily if retries remain exhausted. Concurrent first-time geocode lookups of the same query are handled by a savepoint fallback, so a duplicate-cache insert no longer fails the item.

If items fail with `PendingRollbackError` / “transaction has been rolled back” and the original
cause mentions `substrate_*_semantic_document` “expected to update N row(s)”, that is concurrent
semantic-doc sync (`StaleDataError`). Sync now runs in a SAVEPOINT with one stale-data retry; a
remaining failure marks semantic indexing failed without failing the whole article persist. Restart
workers after deploying that fix. Lower `DBOUTPUT_MAX_CONCURRENT_PERSISTS` if stale races stay frequent.

## Worker children exit with signal 9

Signal 9 without a Celery time-limit message usually indicates an out-of-memory kill. Total memory grows with `CELERY_WORKER_CONCURRENCY` because each prefork child has an import baseline plus the current article's working set.

Lower concurrency or increase the container/Docker VM memory allocation. `CELERY_MAX_MEMORY_PER_CHILD_KB` replaces a child only after a task completes; it cannot prevent a single task from exceeding container memory.

After SIGKILL/OOM, `acks_late` redelivers tasks while DB claims may still be `running`. The worker releases aged orphan claims (or retries claim collisions with countdown backoff) instead of `Reject(requeue=True)`, which previously pegged CPU with immediate requeue storms. Look for `Claim collision for processed_item` and orphan-release log lines; if storms recur, confirm orphan reconcile is firing (`running` count above live active tasks) and that `BATCH_ORPHAN_RUNNING_AFTER_S` is not far longer than your crash-recovery window.

## Worker timeouts

Compare `TASK_SOFT_TIME_LIMIT` and `TASK_HARD_TIME_LIMIT` with node-level LLM timeouts and `AGATE_NODE_TIMEOUT_S` (values in [runtime configuration](runtime-configuration.md)). Do not reduce the soft limit below a node's LLM timeout plus the worker execution buffer. A node that fails with an "LLM call exceeded its total time budget" message used its whole `llmTimeout` (default 600 s) across retries. Extract nodes cap each model request at `EXTRACT_LLM_ATTEMPT_TIMEOUT_S` (default 120 s) and retry, so one stalled request no longer uses the full budget.

Wide batches that stay `running` until soft-timeout often indicate geocoder stampede or a long
Backfield Output persist wait—not LLM stretch. Check worker logs for
`geocode_pelias_ticket_wait` (Pelias queue wait) / `geocode_request_gate_acquired` /
`dboutput_persist_slot_acquired` (logged when a persist waited over a second for a slot), and Stylebook
geocoder health for elevated `rate_limit` on Pelias, Nominatim, or Geocodio. Keep fleet gates
(`GEOCODE_PELIAS_MAX_RPS` / `GEOCODE_PELIAS_MAX_CONCURRENT`, Nominatim/Geocodio concurrent
caps) and `S3_BATCH_MAX_INFLIGHT` before raising `TASK_SOFT_TIME_LIMIT`. Persist hold should
be seconds-scale after semantic embedding and entity-matching model calls moved outside the Redis
persist slot.

If persists still stall for minutes inside the slot, local Compose starts Postgres with
`log_lock_waits=on` and `deadlock_timeout=1s`, so `docker compose logs postgres` shows each
statement that waited longer than a second ("process N still waiting for ... lock"), what it was
waiting on (relation and row), and the process holding it.

## Parallel graph execution fails during imports

If LiteLLM/OpenAI reports a Python module-lock deadlock, rebuild and restart the worker so startup import warmup is present. For diagnosis, set this in the root `.env` and restart:

```bash
BACKFIELD_PARALLEL_GRAPH_LEVELS=0
```

This serializes nodes within each item; it does not change concurrency across different batch items.

## Extract nodes fail with truncated JSON

Person, Organization, and Place Extract can fail with `Unterminated string` or similar
JSON parse errors when a GPT-5.6 or GPT-6 model (Terra/Luna especially) spends the
completion budget on hidden reasoning and returns a half-written object. Backfield
forces `reasoning_effort=none` and an explicit `max_completion_tokens` for `gpt-5.6*`
and `gpt-6*`. When a reply is cut off by that budget it retries once with a larger one (four
times the budget, up to the model's output limit and 65,536 tokens); a reply that ended
normally but is not valid JSON is retried once with the same budget. If failures persist, add
Document Chunker or switch the extract node to GPT-5.5. A failed call's error message shows
`output_chars` and the last 300 characters of the reply: a repeating tail means the model
looped, which a larger budget will not fix.

If the error says the model provider's content filter stopped the reply (`finish_reason`
`content_filter`), the provider blocked the output partway through, for example on an article
about violence. Backfield does not retry it, because the same input gets the same block.
Re-run the item with a different model on that node, or accept the failure for that article.

Person and Organization Extract no longer copy article sentences into their replies (see
Document Chunker in [nodes](../development/nodes.md)), which was the usual trigger for
copyright blocks on wire stories. A flow saved before that change keeps its own copy of the
node's prompt; the numbered-unit instructions at the end of the prompt override it, but for a
cleaner prompt, clear the node's saved prompt so it uses the current default.

## Extract nodes succeed but return no entities

A run can succeed with every Place, Person, or Organization Extract returning an empty
list. With `gpt-5-nano` at `reasoning_effort=minimal`, the model answers the extract
prompt with the empty envelope (about 14 completion tokens per call, with no reasoning
tokens) even for articles full of entities. Those three nodes now send `low` to `gpt-5`,
`gpt-5-mini`, and `gpt-5-nano`. If you still see it, check the per-call completion tokens: a
constant, tiny count across articles of different lengths means the model is answering
"none" rather than extracting.

PersonExtract skips malformed entries (a missing name or a badly shaped mention list) and
logs `skipped N malformed person entries` instead of failing the item, so a response made
only of malformed entries yields an empty people list. Search worker logs for that line when
an article seems to be missing people.

## DBOutput fails with "Antipodal (180 degrees long) edge detected"

PostGIS geography rejects shapes with an edge half the globe wide, such as an LLM-estimated
natural place covering the whole world (for example "the Moon"). Saved places now drop such
geometry and keep the place without a boundary (logged as `Dropping geometry too wide to
store`), and the natural-place estimate rejects boxes 180 degrees or wider.

## Neighborhoods or regions show a city-level name

If many different neighborhoods or regions in the Stylebook duplicate-locations list are named
only `Chicago, IL` (city and state), the display-label step shortened them. This is fixed for new
runs: the label keeps the named area first (`South Chicago, Chicago, IL`). Older shortened rows
keep their identity; a later run of the same article creates a correctly named row beside the
shortened one instead of reusing it. Both can link to the same canonical after an editorial merge.

## Different branches of a chain look like duplicates

Several `Starbucks, Chicago, IL` entries in the duplicate-locations list are usually different
stores. For new runs, the display-label step marks chain venues (one branch of a brand with
many locations) and, when the article gave a street address with a house number, writes the
street into the name: `Starbucks, 5807 S. Western Ave., Chicago, IL`. One-of-a-kind places keep
the plain label. The street is written as the article gave it, so the same store described two
ways (`S. State St.` and `South State Street`) can still appear twice.

## Provider or secret errors

- Verify `MASTER_ENCRYPTION_KEY` is the same non-empty value on all APIs and the worker.
- Remove an empty `MASTER_ENCRYPTION_KEY=` line from `.env` or generate a valid Fernet key.
- Verify `SESSION_SECRET` is shared across session-verifying services.
- Verify `SERVICE_API_TOKEN` matches between service callers and APIs.
- For model failures, check the effective project and organization provider credentials on the worker.
- For Stylebook/geocode cache failures, check `STYLEBOOK_API_URL`, project scope, and service auth.

Generate a local Fernet key with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

## A Stylebook review will not start or stays queued

- "Choose a model for this review" (`422`): no model was chosen and none could be inferred. Run the
  review from the Stylebook's Review page and pick a model; later reviews of that Stylebook,
  including ones started through the cleanup API, reuse it.
- "No AI models are set up" or "No AI credentials" (`422`): add a generative model and its
  credentials in Settings → AI models.
- "A review is already running" (`409`, `review_running`): each Stylebook runs one review at a time.
  Wait for it or use **Stop review**.
- The review stays queued: check that the worker is up and consumes the same `CELERY_QUEUE` as the
  APIs. A review task redelivered after a worker restart resumes at its first unfinished phase.
- The review shows running but the worker is not working on it: **Stop review** marks it stopped
  right away, which frees the Stylebook for a new review.
- Starting a review through the API returns `409` with `confirmation_required`: the estimate is
  above `BACKFIELD_REVIEW_CONFIRM_MODEL_CALLS` (default 5000). Resend with `confirm: true`.

## Stylebook bundle routes return 503

Set `STYLEBOOK_BUNDLE_S3_BUCKET` and matching AWS credentials on both Stylebook API and worker. In Compose, place the values in the root `.env`; an explicitly empty Compose environment override masks `env_file`.

For a non-AWS object store, ensure `AWS_S3_ENDPOINT_URL` is reachable by the API, worker, and browser when it follows a presigned export URL.

## Overpass returns 429, 5xx, or HTML

Public interpreters are rate-limited. Each lookup has a hard time budget (`OVERPASS_LOOKUP_BUDGET_S`, default 45 s), capacity errors move straight to the next mirror, and after an overloaded failure every worker skips Overpass for `OVERPASS_COOLDOWN_S` (log line `overpass_cooldown_started`). Intersections then use the language-model estimate. If many lookups still fail, lower `GEOCODE_OVERPASS_MAX_CONCURRENT` or `OVERPASS_MAX_CONCURRENT`, increase `OVERPASS_QUERY_STAGGER_S`, or use a dedicated `OVERPASS_API_URL`. Keep a descriptive `OVERPASS_USER_AGENT`.

## Natural places time out or Nominatim returns 429

Every worker shares one Nominatim request slot (`GEOCODE_NOMINATIM_MAX_CONCURRENT`, default 1), so a
busy batch queues behind it (`geocode_request_gate_acquired provider=nominatim wait_ms=...`, logged for waits over a second). Each
lookup has a hard budget (`NOMINATIM_LOOKUP_BUDGET_S`, default 60 s) so a location no longer waits
out the 300 s per-location limit; rivers, lakes, and regions then use the language-model estimate.
Successful searches are shared between workers for `NOMINATIM_SEARCH_CACHE_TTL_S`, so repeated names
cost one request. After a lookup stays rate limited, every worker skips Nominatim for
`NOMINATIM_COOLDOWN_S` (log line `nominatim_cooldown_started`). Do not raise the shared slot count: it would break the public server's
one-request-per-second policy.

## UI dependencies are missing

For `vite: not found` or unresolved shared `@backfield/ui` imports, rebuild the affected image without cache:

```bash
docker compose -f infra/docker-compose.yml build agate-ui stylebook-ui --no-cache
make up-detached
```

Compose bind-mounts app and package source while retaining image-built `node_modules` in anonymous volumes. Stale volumes or images can break that alignment.

## PostgreSQL cannot resize a shared memory segment

`could not resize shared memory segment ... No space left on device` (often with
`CONTEXT: parallel worker`) means PostgreSQL's parallel query workers filled the container's
`/dev/shm`, not that the disk is full. Docker's default is 64 MB; local Compose gives the
`postgres` service `shm_size: 1g`. An older container keeps its old size until it is recreated
with `docker compose -f infra/docker-compose.yml up -d postgres`; the data volume is kept. Check
the size with `docker exec infra-postgres-1 df -h /dev/shm`.

## Docker reports no space left

Start with cleanup that preserves volumes:

```bash
make docker-trim
```

If more space is required, `make docker-trim-full` also prunes unused volumes and can delete the database volume after the stack is stopped; use it only when local data loss is acceptable.

## Orphaned Compose resources

Normal cleanup:

```bash
make down
```

If renamed services left orphaned containers:

```bash
docker compose -f infra/docker-compose.yml down --remove-orphans
```

`make down` preserves Compose volumes. Do not add `-v` unless deleting local database data is intentional.
