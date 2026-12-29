# Runtime architecture

## Run creation and dispatch

Agate API and Core API use `agate_runtime.run_trigger.trigger_agate_run` to create runs.
The trigger validates the stored `GraphSpec`, applies an optional public ingress override, and
stores the effective graph spec in `agate_run.result_json.graph_spec_json`. Workers execute that
snapshot so later graph edits do not change queued work.

For S3Input graphs, the trigger runs `agate_runtime.s3_preflight` (using project/org storage
credentials) before inserting an `agate_run`. It lists the configured bucket/prefix and applies the
worker's skip rules: objects already succeeded in the ingestion ledger are skipped unless
`reprocess_unchanged` is set, files another run holds under a live processing lease are skipped
(the worker's claim conflict), and the first few remaining objects are read until one is a JSON
document with article text. An empty or unreadable prefix, or a prefix with nothing new and usable,
raises `ValueError`, which both create-run APIs map to HTTP `400`, so no run row is created and
nothing is enqueued. If the first ten new objects are all unusable the run is allowed and the
worker decides. The worker still ends a run with no items as a safety net (for example when files
change between create and intake, or when two identical requests land before either has claimed a
file; callers should send an idempotency key to avoid duplicate triggers).

Core public run requests may reserve a seven-day idempotency key before creating the run. The
reservation, run, and Celery enqueue descriptor are committed atomically with
`enqueue_state=pending`, then the API claims the row and publishes to the broker. A successful
publish marks `published`; a definite broker failure returns the row to `pending` and responds
`503` with `Retry-After` so the same `Idempotency-Key` can finish enqueue. Concurrent requests with
the same project, operation, and key converge on one run. The table retains only a deterministic
request hash, run link, and enqueue descriptor—never the input body. Unkeyed public creates still
enqueue best-effort after commit; clients that need durable trigger semantics should send
`Idempotency-Key`.

TextInput runs create one `agate_processed_item` and enqueue `execute_processed_item`.
JSONInput with a single document (pasted or one uploaded file) does the same. JSONInput with
two or more uploaded files stores them under node `documents` (capped at 20) and enqueues
`execute_json_input_batch_setup`, which creates one processed item per file and dispatches a
Celery chord—the same completion path as S3 (`finalize_s3_parent_run`). S3Input runs enqueue
`execute_s3_batch_setup`, which:

1. Ensures a stable `source_id` on the S3 Input node (minted and persisted when missing).
2. Lists JSON objects under the snapshotted bucket and prefix (paginated), including list
   metadata used only for discovery optimization.
3. Skips unchanged objects via the `agate_s3_ingestion_ledger` (metadata short-circuit or
   matching content SHA-256) without creating processed-item rows.
4. Atomically claims new or retryable revisions (`processing` + claim token + lease), then
   stores claimed documents as `agate_processed_item` rows linked by `ingestion_ledger_id`.
   Invalid JSON / get failures do not create ledger or item rows; `max_files` limits new
   claims per scan.
5. Dispatches claimed items as a Celery chord on the `agate` queue. Steps 2–5 repeat per
   chunk for large prefixes: each chunk is read in parallel, committed, and queued while later
   chunks load, and `s3_batch.intake_complete` blocks parent finalization until the last chunk
   is committed (see [runtime configuration](../operations/runtime-configuration.md)).
6. Marks each ledger revision `succeeded` or `failed` when that item finishes (not when the
   parent run finishes). `finalize_s3_parent_run` aggregates child statuses onto the parent
   `agate_run`. A scan with objects but zero new claims succeeds as caught up. The S3 Input
   **Reprocess completed files** (`reprocess_unchanged`) setting reclaims previously succeeded
   revisions so unchanged objects can be claimed again.

In `apps/worker`, `celery_app.py` configures Celery and `jobs/` holds the tasks: `runs.py`
(graph and processed-item execution, claims, staleness), `s3.py` (S3 batch setup, output
sync, and parent-run finalization), `webhooks.py` (delivery dispatch), and `stylebook.py`
(bundles, semantic reindexing, and review runs). `tasks.py` is the `celery -A worker.tasks`
entry point that registers them; task names stay `worker.tasks.*`. Chunked intake lives in
`s3_batch_setup_intake.py` and the sliding-window dispatch (Redis pending list, chord queueing)
in `s3_batch_dispatch.py`.

Run replay clones replayable processed-item inputs and executes them against the graph snapshot
carried by the replay run (the source pin, or the current saved flow when `use_current_flow` is
true); it does not consult the S3 ingestion ledger.

## Item execution

`execute_processed_item` claims an item, loads its parent run and project, resolves project and
organization credentials, and releases its setup session before graph execution. It replaces the
graph's ingress runner with a shim backed by the item's `input_json`; S3 shims also add batch and
source-file metadata.

The worker calls `agate_runtime.executor.execute_graph` with worker-owned runners such as
Backfield Output. Node results are persisted on `agate_processed_item.result_json`; review
overlays remain separate, and `reviewed_output_json` holds the materialized reviewed result when
present. Node wall-clock measurements are stored in `agate_node_timing`. The parent run is
finalized after each single-item completion and by the S3 chord callback for batch runs.

`BACKFIELD_RUN_ID` remains the parent run id during item execution, so all Backfield Output writes
from a batch retain common run provenance.

## Graph scheduling and outputs

The executor always honors graph dependencies and rejects cycles. By default it executes ready
nodes sequentially. With `BACKFIELD_PARALLEL_GRAPH_LEVELS=1`, predecessor-ready nodes run
concurrently:

- ordinary nodes wait for their direct upstream nodes;
- JSON Output and Gather wait for all relevant non-downstream nodes;
- Backfield Output waits for its directly wired inputs and consolidates all completed node
  outputs available at that point.

Public result keys are stable snake_case names derived from node type and topological order.
`Output` maps to `json_output`, Backfield Output maps to `stylebook_output`, and repeated node
types receive deterministic suffixes.

`ProcessingGuard`, when present, runs before any other middle node. A triggered
guard raises `NeedsAttention` instead of `GraphExecutionError`. The executor keeps
the input and guard findings, cancels or never schedules descendants, and does not
invoke their hooks or side effects (including Output, Backfield Output, and S3
Output). Item and run status `needs_attention` is terminal and is not a failure:
`error_message` stays empty. Batch rollup is any failure, then any held item, then
success. S3 ledger rows in `needs_attention` are not reclaimed unless **Reprocess
completed files** is on. Explicit rerun and replay remain possible and still pass
through the guard. Item rerun may set `continue_past_processing_guard` so that one
attempt continues after a limit is exceeded; a later successful completion records
the S3 revision as succeeded. Adaptive extraction is deferred.

Optional `DocumentChunker` keeps one processed item and one canonical article text per source
document. Chunks are execution units inside extract nodes (bounded concurrency, ownership
ranges, cross-chunk stitching). The transient chunk envelope is stripped from consolidated /
exported bodies; only a bounded `chunking_summary` appears in projected run JSON. Replay
regenerates chunks from the original `input_json` and pinned graph.

## Backfield Output

Backfield Output consolidates article content and supported domains, then persists them through
worker handlers. A non-empty article body alone is enough to upsert the article (for example
Text/JSON Input wired directly to Backfield Output). Current handlers cover locations, people,
and organizations; article metadata, custom records, images, and article embeddings use their
own persistence paths. Stylebook matching, automatic connections, and semantic indexing apply
only when this run produces the relevant domains or mentions; otherwise they are no-ops. Node
settings control:

- Stylebook matching and optional explicit Stylebook id;
- rules or AI-assisted canonicalization;
- automatic application of canonical decisions;
- `add_only`, `smart_merge`, or `replace` reconciliation;
- semantic-document synchronization and embedding;
- high-confidence automatic Stylebook connections.

An explicit Stylebook id must belong to the project's organization. Without an override,
Backfield Output resolves the organization's default Stylebook. A missing organization catalog
causes catalog-backed canonicalization to be skipped without discarding substrate persistence.

The Redis persistence slot covers substrate and auxiliary writes only. After that transaction
commits and the slot is released, automatic connection model calls run in bounded, session-free
batches; connection reinforcement commits in a separate short transaction. Inference failure does
not roll back the persisted article. Connection calls disable completion-budget retries so the
per-article request ceiling is also a physical provider-request ceiling.

## Geocode cache path

When a worker supplies project context and a GeocodeAgent node enables cache,
`agate-runtime` attaches database-backed cache operations to its execution context. A node-level
Stylebook id enables exact canonical-label and active-alias lookup, canonical adjudication, and
materialization. The project-scoped `substrate_location_cache` fingerprint lookup remains
available without a Stylebook id. Type, content, component, and jurisdiction sanity checks can
reject a cache candidate so external geocoding or configured AI adjudication can run.

The lookup of stored boundaries for areas does not depend on the cache setting. It runs after the
cache and before external geocoding, and a cached box never replaces its answer (see
[`boundary-containment.md`](boundary-containment.md#linking-a-place)).

GeocodeAgent does not fall back to the organization's default Stylebook for canonical cache
operations. Runs without worker project context skip the database cache. When no database bundle
is attached, a cache-enabled node can still use an injected `cache_resolve` callable or a
configured Stylebook HTTP URL and project slug.

## A replace is saved completely or not at all

With the `replace` policy, Backfield Output deletes the old places, people, and organizations of an
article and saves the new ones in one transaction. A run that fails, or stops, changes nothing.

The run can need a model to match a name, and no transaction may stay open during that call. The
steps are:

1. The worker starts to save. It stops when it has a question that has no answer yet.
2. The worker rolls the transaction back. The old rows are there again.
3. The worker asks the model.
4. The worker starts to save again from the beginning, and uses the answers that it has.

An answer belongs to the exact text of its question. If another story changes the candidates during
the call, the worker asks again. After ten rounds, the worker treats a question that still has no
answer like a failed model call.

The other policies do not delete first. They commit before they ask the model and continue after
the answer.

## Active compatibility behavior

These compatibility paths remain part of current execution:

- Workers prefer `agate_run.result_json.graph_spec_json` but fall back to the graph's current
  `spec_json` when a run has no snapshot.
- `execute_agate_run` still executes runs without processed-item rows and stores the whole graph
  result on `agate_run.result_json`; Agate API presents those runs as synthetic `items/1` views.
- Node Stylebook references accept both `stylebook_id` and the older `stylebookId` spelling.
- Backfield Output treats `replace_article_geography_on_persist` as `replace` only when the node
  has no explicit reconciliation policy.
- The UI reads current snake_case output keys, older `__outputKeysByNodeId` maps, and direct node-id
  keys.
