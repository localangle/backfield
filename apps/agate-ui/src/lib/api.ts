/**
 * Agate API client — Backfield agate-api.
 */

import {
  normalizeProcessedItemArticleEmbedding,
  type ProcessedItemArticleEmbedding,
} from '@/lib/review/content/articleEmbeddingDisplay'
import {
  normalizeProcessedItemArticleMetaRows,
  type ProcessedItemArticleMetaRow,
} from '@/lib/review/content/articleMetaDisplay'
import {
  normalizeProcessedItemConnections,
  type ProcessedItemConnections,
} from '@/lib/review/content/connectionsDisplay'
import {
  normalizeProcessedItemSemanticIndexing,
  type ProcessedItemSemanticIndexing,
} from '@/lib/review/content/semanticIndexingDisplay'
import { handleTenantResponse } from '@backfield/ui/tenantSession'

export type {
  ProcessedItemArticleEmbedding,
  ProcessedItemArticleEmbeddingStatus,
} from '@/lib/review/content/articleEmbeddingDisplay'
export type {
  ProcessedItemArticleMetaRow,
} from '@/lib/review/content/articleMetaDisplay'
export type {
  ProcessedItemConnections,
  ProcessedItemConnectionsStatus,
} from '@/lib/review/content/connectionsDisplay'
export type {
  ProcessedItemSemanticIndexing,
  ProcessedItemSemanticIndexingStatus,
} from '@/lib/review/content/semanticIndexingDisplay'

/** Agate API base. Default `/api/agate` uses Vite dev proxy to the Agate service (same-origin cookies). */
export const API_BASE =
  import.meta.env.VITE_API_BASE ||
  import.meta.env.VITE_AGATE_API_BASE ||
  import.meta.env.VITE_REWRITE_API_BASE ||
  '/api/agate'

export interface Project {
  id: number
  name: string
  slug: string
  organization_id: number
  system_prompt?: string
  created_at: string
  updated_at?: string
  workspace_id?: number | null
  /** The project's own Stylebook: authoritative for reads, writes, and Stylebook UI routes. */
  stylebook_id?: number | null
  stylebook_name?: string | null
  stylebook_slug?: string | null
  /**
   * The workspace's current Stylebook, which is only the default offered at project creation.
   * It differs from the project's Stylebook whenever the project was created with an explicit
   * choice, so never use it to read or write catalog data. Null when it cannot be resolved.
   */
  workspace_stylebook_id?: number | null
  workspace_stylebook_name?: string | null
  workspace_stylebook_slug?: string | null
}

export interface SlowestFlowStat {
  graph_id: string
  flow_name: string
  avg_ms: number
}

export interface TopFlowByCostStat {
  graph_id: string
  flow_name: string
  avg_estimated_cost: string | number
}

export interface ProjectStats {
  total_runs: number
  articles_processed: number
  /** Runs with status ``succeeded``. */
  runs_succeeded: number
  /** Runs still ``pending`` or ``running``. */
  runs_in_progress: number
  /** Runs with status ``failed`` (includes cancelled runs). */
  runs_failed: number
  avg_duration_ms_per_run: number | null
  min_duration_ms_per_run?: number | null
  max_duration_ms_per_run?: number | null
  avg_duration_ms_per_item: number | null
  slowest_flows?: SlowestFlowStat[]
  /** Mean tracked LLM spend per succeeded run. */
  avg_estimated_ai_cost_per_run?: string | number | null
  /** Mean tracked LLM spend per terminal processed item on succeeded runs. */
  avg_estimated_ai_cost_per_item?: string | number | null
  top_flows_by_cost?: TopFlowByCostStat[]
  avg_estimated_ai_cost_currency?: string | null
  avg_estimated_ai_cost_incomplete?: boolean
}

export interface GraphSummary {
  id: string
  name: string
  description: string
  public_run_enabled: boolean
  project_id: number
  created_at: string
}

export interface Graph extends GraphSummary {
  spec: {
    name: string
    nodes: Array<{
      id: string
      type: string
      params: Record<string, unknown>
      position?: { x: number; y: number }
    }>
    edges?: Array<{
      source: string
      target: string
      sourceHandle?: string | null
      targetHandle?: string | null
    }>
  }
  created_at: string
}

export interface AgateTemplate {
  id: string
  name: string
  description?: string | null
  category?: string | null
}

export interface ProcessedItemSummary {
  id: number
  run_id: string
  /** True when this row is UI-only (no ``agate_processed_item`` row); run output lives on the run. */
  synthetic?: boolean
  source_file: string | null
  input_preview?: string | null
  status: 'pending' | 'running' | 'succeeded' | 'failed' | 'timed_out' | 'skipped' | 'needs_attention'
  error: string | null
  created_at: string
  updated_at: string
  started_at?: string | null
  duration_ms?: number | null
  output_s3_bucket?: string | null
  output_s3_key?: string | null
  input_article_id?: number | null
  input_headline?: string | null
  current_node_types?: string[] | null
  is_array_splitter_item?: boolean
  /** LiteLLM-derived estimated dollar total for this item’s tracked model calls. */
  estimated_ai_cost?: number
  estimated_ai_cost_incomplete?: boolean
  estimated_ai_cost_currency?: string
}

/** Resolved article text for processed item verification (see API docs). */
export interface ArticleContext {
  article_id?: number | null
  headline?: string | null
  body: string
  resolution: 'substrate' | 'inline_fallback' | 'none'
  reason?: string | null
}

export interface ProcessedItem {
  id: number
  run_id: string
  synthetic?: boolean
  source_file: string | null
  input_preview?: string | null
  input: Record<string, unknown>
  output: Record<string, unknown> | null
  node_outputs: Record<string, unknown> | null
  node_logs: Record<string, string[]> | null
  status: 'pending' | 'running' | 'succeeded' | 'failed' | 'timed_out' | 'skipped' | 'needs_attention'
  error: string | null
  created_at: string
  updated_at: string
  started_at?: string | null
  duration_ms?: number | null
  estimated_ai_cost?: number
  estimated_ai_cost_incomplete?: boolean
  estimated_ai_cost_currency?: string
  /** Human review overlay (mutable); model output stays in ``output`` / ``node_outputs``. */
  overlay?: Record<string, unknown> | null
  /** Optimistic concurrency for ``patchProcessedItemOverlay`` (``If-Match``). */
  overlay_version?: number
  /** Merged model + overlay location lane (see API docs). */
  merged_locations?: Array<Record<string, unknown>>
  /** Merged model + overlay people lane (see API docs). */
  merged_people?: Array<Record<string, unknown>>
  /** Merged model + overlay organizations lane (see API docs). */
  merged_organizations?: Array<Record<string, unknown>>
  /** Overlay patches whose anchor no longer exists in model output. */
  stale_overlay_entries?: Array<Record<string, unknown>>
  stale_people_overlay_entries?: Array<Record<string, unknown>>
  stale_organizations_overlay_entries?: Array<Record<string, unknown>>
  /** Materialized model output + overlay for JSON export; absent when no review saved. */
  reviewed_output?: Record<string, unknown> | null
  article_context?: ArticleContext
  /** Compact semantic search indexing status from Backfield Output. */
  semantic_indexing?: ProcessedItemSemanticIndexing
  /** Compact article text embedding status from Embed Text. */
  article_embedding?: ProcessedItemArticleEmbedding
  /** Persisted article metadata tags for Meta review. */
  article_meta?: ProcessedItemArticleMetaRow[]
  /** Compact automatic connections status from Backfield Output. */
  connections?: ProcessedItemConnections
  node_timings?: ProcessedItemNodeTiming[]
}

export interface ProcessedItemNodeTiming {
  node_id: string
  node_type: string
  elapsed_ms: number
}

export interface S3BatchSummary {
  total_json_objects: number
  skipped_invalid: number
  skipped_cap: number
  skipped_unchanged: number
  skipped_claim_conflict: number
  valid_executed: number
}

export interface Run {
  id: string
  graph_id: string
  project_id: number
  status: 'pending' | 'running' | 'completed' | 'completed_with_errors' | 'needs_attention'
  created_at: string
  updated_at: string
  total_items: number
  pending_items: number
  running_items: number
  succeeded_items: number
  failed_items: number
  needs_attention_items: number
  /** Run-level failure message from the API (``error_message``), when present. */
  error?: string | null
  items?: ProcessedItemSummary[] | null
  node_outputs?: Record<string, unknown> | null
  /** When there are no batch rows, LLM cost for the whole run (``processed_item_id`` null on call rows). */
  whole_run_ai_cost_estimate?: number
  whole_run_ai_cost_incomplete?: boolean
  whole_run_ai_cost_currency?: string
  /** Sum of tracked LLM spend for this run (when provided by the API). */
  estimated_ai_cost_total?: number
  estimated_ai_cost_total_incomplete?: boolean
  /** Pinned flow spec JSON captured when the run started (when available). */
  graph_spec_snapshot_json?: string | null
  /** True when the saved flow differs from the pinned snapshot; null when no snapshot exists. */
  flow_changed_since_run?: boolean | null
  /** S3 Input scan counters when this run used batch setup. */
  s3_batch?: S3BatchSummary | null
}

export interface ApiKey {
  key_name: string
  created_at: string
  updated_at: string
}

export interface ApiKeyCreate {
  key_name: string
  value: string
}

export interface GraphCreate {
  name: string
  description?: string
  public_run_enabled?: boolean
  project_id: number
  spec: {
    name: string
    nodes: Array<{
      id: string
      type: string
      params: Record<string, unknown>
      position?: { x: number; y: number }
    }>
    edges?: Array<{
      source: string
      target: string
      sourceHandle?: string | null
      targetHandle?: string | null
    }>
  }
}

export interface RunCreate {
  input?: Record<string, unknown>
  /** Legacy compatibility flag; saved-data policy now lives on Backfield Output. */
  replace_article_geography_on_persist?: boolean
}

export interface ProjectCreate {
  name: string
  slug?: string
  workspace_id: number
  /** Omit to inherit the workspace's Stylebook. */
  stylebook_id?: number | null
}

export interface ProjectUpdate {
  name?: string
  slug?: string | null
  system_prompt?: string | null
}

interface RawGraph {
  id: string
  name: string
  description?: string | null
  public_run_enabled?: boolean | null
  project_id: number
  spec?: Graph['spec']
  created_at: string
}

export interface ListGraphsOptions {
  projectId?: number
  includeSpec?: boolean
}

export interface ListRunsOptions {
  projectId?: number
  graphId?: string
  limit?: number
  offset?: number
  includeResult?: boolean
  includeGraphSpecSnapshot?: boolean
}

export interface ListProcessedItemsOptions {
  limit?: number
  offset?: number
  sort?: 'id' | 'source' | 'status' | 'duration' | 'estimated_cost' | 'created_at'
  direction?: 'asc' | 'desc'
  status?: ProcessedItemSummary['status']
}

interface RawProcessedItem {
  id: number
  run_id: string
  source_file: string | null
  input_preview?: string | null
  status: string
  error_message: string | null
  created_at: string
  updated_at: string
  started_at?: string | null
  duration_ms?: number | null
  estimated_ai_cost?: string | number | null
  estimated_ai_cost_incomplete?: boolean
  estimated_ai_cost_currency?: string | null
}

interface RawRun {
  id: string
  graph_id: string
  project_id: number
  status: string
  result?: unknown
  error_message?: string | null
  created_at: string
  updated_at: string
  total_items?: number
  pending_items?: number
  running_items?: number
  succeeded_items?: number
  failed_items?: number
  needs_attention_items?: number
  processed_items?: RawProcessedItem[] | null
  whole_run_ai_cost_estimate?: string | number | null
  whole_run_ai_cost_incomplete?: boolean
  whole_run_ai_cost_currency?: string | null
  estimated_ai_cost_total?: string | number | null
  estimated_ai_cost_total_incomplete?: boolean
  graph_spec_snapshot_json?: string | null
  flow_changed_since_run?: boolean | null
  s3_batch?: {
    total_json_objects?: number
    skipped_invalid?: number
    skipped_cap?: number
    skipped_unchanged?: number
    skipped_claim_conflict?: number
    valid_executed?: number
  } | null
}

interface RawRunStatus {
  id: string
  graph_id: string
  project_id: number
  status: string
  error_message?: string | null
  created_at: string
  updated_at: string
  total_items: number
  pending_items: number
  running_items: number
  succeeded_items: number
  failed_items: number
  needs_attention_items?: number
  estimated_ai_cost_total?: string | number | null
  estimated_ai_cost_total_incomplete?: boolean
  graph_spec_snapshot_json?: string | null
  flow_changed_since_run?: boolean | null
  s3_batch?: {
    total_json_objects?: number
    skipped_invalid?: number
    skipped_cap?: number
    skipped_unchanged?: number
    skipped_claim_conflict?: number
    valid_executed?: number
  } | null
}

interface RawProcessedItemsPage {
  run_id: string
  total: number
  limit: number
  offset: number
  sort: string
  direction: 'asc' | 'desc'
  items: RawProcessedItem[]
}

export interface ProcessedItemsPage {
  run_id: string
  total: number
  limit: number
  offset: number
  sort: string
  direction: 'asc' | 'desc'
  items: ProcessedItemSummary[]
}

function _parseCostAmount(v: unknown): number {
  if (v === null || v === undefined) return 0
  if (typeof v === 'number' && !Number.isNaN(v)) return v
  const n = Number(v)
  return Number.isNaN(n) ? 0 : n
}

function _currencyFromRaw(v: unknown, fallback: string): string {
  return typeof v === 'string' && v.trim() ? v.trim().toUpperCase() : fallback
}

function normalizeS3BatchSummary(raw: unknown): S3BatchSummary | null {
  if (!raw || typeof raw !== 'object') return null
  const obj = raw as Record<string, unknown>
  const asInt = (key: string): number => {
    const value = obj[key]
    if (typeof value === 'number' && Number.isFinite(value)) return value
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : 0
  }
  return {
    total_json_objects: asInt('total_json_objects'),
    skipped_invalid: asInt('skipped_invalid'),
    skipped_cap: asInt('skipped_cap'),
    skipped_unchanged: asInt('skipped_unchanged'),
    skipped_claim_conflict: asInt('skipped_claim_conflict'),
    valid_executed: asInt('valid_executed'),
  }
}

function normalizeGraphSummary(raw: RawGraph): GraphSummary {
  return {
    id: raw.id,
    name: raw.name,
    description: typeof raw.description === 'string' ? raw.description : '',
    public_run_enabled: Boolean(raw.public_run_enabled),
    project_id: raw.project_id,
    created_at: raw.created_at,
  }
}

function normalizeGraph(raw: RawGraph): Graph {
  if (!raw.spec) {
    throw new Error(`Graph ${raw.id} is missing spec`)
  }
  return {
    ...normalizeGraphSummary(raw),
    spec: raw.spec,
  }
}

function mapRunStatus(
  s: string
): 'pending' | 'running' | 'completed' | 'completed_with_errors' | 'needs_attention' {
  if (s === 'pending') return 'pending'
  if (s === 'running') return 'running'
  if (s === 'succeeded') return 'completed'
  if (s === 'needs_attention') return 'needs_attention'
  if (s === 'failed') return 'completed_with_errors'
  return 'completed_with_errors'
}

function _mapDbProcessedItem(row: RawProcessedItem): ProcessedItemSummary {
  const st = row.status
  const uiStatus: ProcessedItemSummary['status'] =
    st === 'skipped'
      ? 'skipped'
      : st === 'pending' ||
          st === 'running' ||
          st === 'succeeded' ||
          st === 'failed' ||
          st === 'timed_out' ||
          st === 'needs_attention'
        ? st
        : 'pending'
  const cur = _currencyFromRaw(row.estimated_ai_cost_currency, 'USD')
  return {
    id: row.id,
    run_id: row.run_id,
    source_file: row.source_file,
    input_preview: row.input_preview ?? null,
    status: uiStatus,
    error: row.error_message ?? null,
    created_at: row.created_at,
    updated_at: row.updated_at,
    started_at: row.started_at ?? null,
    duration_ms:
      typeof row.duration_ms === 'number' && !Number.isNaN(row.duration_ms)
        ? row.duration_ms
        : null,
    output_s3_bucket: null,
    output_s3_key: null,
    input_article_id: null,
    input_headline: null,
    current_node_types: null,
    is_array_splitter_item: false,
    estimated_ai_cost: _parseCostAmount(row.estimated_ai_cost),
    estimated_ai_cost_incomplete: Boolean(row.estimated_ai_cost_incomplete),
    estimated_ai_cost_currency: cur,
  }
}

function _syntheticWholeRunItem(
  raw: RawRun,
  status: ProcessedItemSummary['status'],
  {
    estimated_ai_cost,
    estimated_ai_cost_incomplete,
    estimated_ai_cost_currency,
  }: {
    estimated_ai_cost: number
    estimated_ai_cost_incomplete: boolean
    estimated_ai_cost_currency: string
  },
): ProcessedItemSummary {
  return {
    id: 1,
    run_id: raw.id,
    synthetic: true,
    source_file: null,
    input_preview: null,
    status,
    error: status === 'failed' ? raw.error_message || 'failed' : null,
    created_at: raw.created_at,
    updated_at: raw.created_at,
    output_s3_bucket: null,
    output_s3_key: null,
    input_article_id: null,
    input_headline: null,
    current_node_types: null,
    is_array_splitter_item: false,
    estimated_ai_cost,
    estimated_ai_cost_incomplete,
    estimated_ai_cost_currency,
  }
}

function normalizeRun(raw: RawRun): Run {
  const st = mapRunStatus(raw.status)
  const outputs =
    raw.result && typeof raw.result === 'object' && !Array.isArray(raw.result)
      ? (raw.result as Record<string, unknown>)
      : null

  const wrEst = _parseCostAmount(raw.whole_run_ai_cost_estimate)
  const wrInc = Boolean(raw.whole_run_ai_cost_incomplete)
  const wrCur = _currencyFromRaw(raw.whole_run_ai_cost_currency, 'USD')

  let items: ProcessedItemSummary[] = []
  if (raw.processed_items && raw.processed_items.length > 0) {
    items = raw.processed_items.map(_mapDbProcessedItem)
  } else if (st === 'pending') {
    items = [
      _syntheticWholeRunItem(raw, 'pending', {
        estimated_ai_cost: wrEst,
        estimated_ai_cost_incomplete: wrInc,
        estimated_ai_cost_currency: wrCur,
      }),
    ]
  } else if (st === 'running') {
    items = [
      _syntheticWholeRunItem(raw, 'running', {
        estimated_ai_cost: wrEst,
        estimated_ai_cost_incomplete: wrInc,
        estimated_ai_cost_currency: wrCur,
      }),
    ]
  } else if (st === 'completed' && outputs) {
    items = [
      _syntheticWholeRunItem(raw, 'succeeded', {
        estimated_ai_cost: wrEst,
        estimated_ai_cost_incomplete: wrInc,
        estimated_ai_cost_currency: wrCur,
      }),
    ]
  } else if (st === 'needs_attention') {
    items = [
      _syntheticWholeRunItem(raw, 'needs_attention', {
        estimated_ai_cost: wrEst,
        estimated_ai_cost_incomplete: wrInc,
        estimated_ai_cost_currency: wrCur,
      }),
    ]
  } else if (st === 'completed_with_errors') {
    items = [
      _syntheticWholeRunItem(raw, 'failed', {
        estimated_ai_cost: wrEst,
        estimated_ai_cost_incomplete: wrInc,
        estimated_ai_cost_currency: wrCur,
      }),
    ]
  }

  const succeeded = items.filter((i) => i.status === 'succeeded').length
  const failed = items.filter((i) => i.status === 'failed' || i.status === 'timed_out').length
  const needsAttention = items.filter((i) => i.status === 'needs_attention').length
  const pending_items = items.filter((i) => i.status === 'pending').length
  const running_items = items.filter((i) => i.status === 'running').length
  const hasServerItemCounts =
    typeof raw.total_items === 'number' &&
    typeof raw.pending_items === 'number' &&
    typeof raw.running_items === 'number' &&
    typeof raw.succeeded_items === 'number' &&
    typeof raw.failed_items === 'number'

  const hasTotalAggregate =
    raw.estimated_ai_cost_total !== undefined && raw.estimated_ai_cost_total !== null

  const s3BatchFromField = normalizeS3BatchSummary(raw.s3_batch)
  const s3BatchFromResult =
    outputs && typeof outputs === 'object'
      ? normalizeS3BatchSummary((outputs as Record<string, unknown>).s3_batch)
      : null
  const s3Batch = s3BatchFromField ?? s3BatchFromResult

  return {
    id: raw.id,
    graph_id: raw.graph_id,
    project_id: raw.project_id,
    status: st,
    created_at: raw.created_at,
    updated_at: raw.updated_at,
    total_items: hasServerItemCounts ? (raw.total_items ?? 0) : items.length,
    pending_items: hasServerItemCounts ? (raw.pending_items ?? 0) : pending_items,
    running_items: hasServerItemCounts ? (raw.running_items ?? 0) : running_items,
    succeeded_items: hasServerItemCounts ? (raw.succeeded_items ?? 0) : succeeded,
    failed_items: hasServerItemCounts ? (raw.failed_items ?? 0) : failed,
    needs_attention_items:
      typeof raw.needs_attention_items === 'number' ? raw.needs_attention_items : needsAttention,
    error: raw.error_message ?? null,
    items,
    node_outputs: outputs,
    whole_run_ai_cost_estimate: wrEst,
    whole_run_ai_cost_incomplete: wrInc,
    whole_run_ai_cost_currency: wrCur,
    ...(hasTotalAggregate
      ? {
          estimated_ai_cost_total: _parseCostAmount(raw.estimated_ai_cost_total),
          estimated_ai_cost_total_incomplete: Boolean(raw.estimated_ai_cost_total_incomplete),
        }
      : {}),
    ...(raw.graph_spec_snapshot_json != null
      ? { graph_spec_snapshot_json: raw.graph_spec_snapshot_json }
      : {}),
    ...(raw.flow_changed_since_run === true || raw.flow_changed_since_run === false
      ? { flow_changed_since_run: raw.flow_changed_since_run }
      : {}),
    ...(s3Batch ? { s3_batch: s3Batch } : {}),
  }
}

function normalizeRunStatus(raw: RawRunStatus): Run {
  return {
    id: raw.id,
    graph_id: raw.graph_id,
    project_id: raw.project_id,
    status: mapRunStatus(raw.status),
    created_at: raw.created_at,
    updated_at: raw.updated_at,
    total_items: raw.total_items,
    pending_items: raw.pending_items,
    running_items: raw.running_items,
    succeeded_items: raw.succeeded_items,
    failed_items: raw.failed_items,
    needs_attention_items: raw.needs_attention_items ?? 0,
    error: raw.error_message ?? null,
    items: null,
    node_outputs: null,
    estimated_ai_cost_total: _parseCostAmount(raw.estimated_ai_cost_total),
    estimated_ai_cost_total_incomplete: Boolean(raw.estimated_ai_cost_total_incomplete),
    ...(raw.graph_spec_snapshot_json != null
      ? { graph_spec_snapshot_json: raw.graph_spec_snapshot_json }
      : {}),
    ...(raw.flow_changed_since_run === true || raw.flow_changed_since_run === false
      ? { flow_changed_since_run: raw.flow_changed_since_run }
      : {}),
    ...(normalizeS3BatchSummary(raw.s3_batch)
      ? { s3_batch: normalizeS3BatchSummary(raw.s3_batch) }
      : {}),
  }
}

async function fetchAPI(path: string, options?: RequestInit): Promise<unknown> {
  const response = await handleTenantResponse(await fetch(`${API_BASE}${path}`, {
    ...options,
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      ...options?.headers,
    },
  }))

  if (response.status === 401) {
    throw new Error('Unauthorized')
  }

  if (!response.ok) {
    const error = await response.text()
    throw new Error(`API error: ${response.status} - ${error}`)
  }

  if (response.status === 204) {
    return null
  }

  return response.json()
}

export async function createGraph(data: GraphCreate): Promise<Graph> {
  const raw = (await fetchAPI('/graphs', {
    method: 'POST',
    body: JSON.stringify({
      name: data.name,
      description: data.description ?? '',
      public_run_enabled: Boolean(data.public_run_enabled),
      project_id: data.project_id,
      spec: data.spec,
    }),
  })) as RawGraph
  return normalizeGraph(raw)
}

export async function listGraphs(
  options: ListGraphsOptions & { includeSpec: false },
): Promise<GraphSummary[]>
export async function listGraphs(options?: ListGraphsOptions): Promise<Graph[]>
export async function listGraphs(options: ListGraphsOptions = {}): Promise<Graph[] | GraphSummary[]> {
  const params = new URLSearchParams()
  if (options.projectId != null) {
    params.set('project_id', String(options.projectId))
  }
  if (options.includeSpec === false) {
    params.set('include_spec', 'false')
  }
  const query = params.toString()
  const raw = (await fetchAPI(`/graphs${query ? `?${query}` : ''}`)) as RawGraph[]
  if (options.includeSpec === false) {
    return raw.map(normalizeGraphSummary)
  }
  return raw.map(normalizeGraph)
}

export async function listGraphSummaries(projectId?: number): Promise<GraphSummary[]> {
  return listGraphs({ projectId, includeSpec: false })
}

export async function getGraph(id: string | number): Promise<Graph> {
  const raw = (await fetchAPI(`/graphs/${id}`)) as RawGraph
  return normalizeGraph(raw)
}

export async function updateGraph(id: string | number, data: GraphCreate): Promise<Graph> {
  const raw = (await fetchAPI(`/graphs/${id}`, {
    method: 'PUT',
    body: JSON.stringify({
      name: data.name,
      description: data.description ?? '',
      public_run_enabled: Boolean(data.public_run_enabled),
      project_id: data.project_id,
      spec: data.spec,
    }),
  })) as RawGraph
  return normalizeGraph(raw)
}

export async function deleteGraph(id: string | number): Promise<void> {
  await fetchAPI(`/graphs/${id}`, { method: 'DELETE' })
}

export async function createRun(graphId: string | number, data: RunCreate = {}): Promise<Run> {
  const body: Record<string, unknown> = { graph_id: String(graphId) }
  if (data.replace_article_geography_on_persist) {
    body.replace_article_geography_on_persist = true
  }
  const raw = (await fetchAPI('/runs', {
    method: 'POST',
    body: JSON.stringify(body),
  })) as RawRun
  return normalizeRun(raw)
}

export async function replayRun(
  runId: string,
  options: { useCurrentFlow?: boolean } = {},
): Promise<Run> {
  const raw = (await fetchAPI(`/runs/${runId}/replay`, {
    method: 'POST',
    body: JSON.stringify(
      options.useCurrentFlow ? { use_current_flow: true } : {},
    ),
  })) as RawRun
  return normalizeRun(raw)
}

export async function listRuns(options: ListRunsOptions = {}): Promise<Run[]> {
  const params = new URLSearchParams()
  if (options.projectId != null) {
    params.set('project_id', String(options.projectId))
  }
  if (options.graphId) {
    params.set('graph_id', options.graphId)
  }
  if (options.limit != null) {
    params.set('limit', String(options.limit))
  }
  if (options.offset != null) {
    params.set('offset', String(options.offset))
  }
  if (options.includeResult === false) {
    params.set('include_result', 'false')
  }
  if (options.includeGraphSpecSnapshot === false) {
    params.set('include_graph_spec_snapshot', 'false')
  }
  const query = params.toString()
  const raw = (await fetchAPI(`/runs${query ? `?${query}` : ''}`)) as RawRun[]
  return raw.map(normalizeRun)
}

export async function getRun(id: string | number): Promise<Run> {
  const raw = (await fetchAPI(`/runs/${id}`)) as RawRun
  return normalizeRun(raw)
}

export interface GetRunStatusOptions {
  /** When false, omit the pinned flow snapshot (poll-friendly). Default true. */
  includeGraphSpecSnapshot?: boolean
}

export async function getRunStatus(
  id: string | number,
  options: GetRunStatusOptions = {},
): Promise<Run> {
  const params = new URLSearchParams()
  if (options.includeGraphSpecSnapshot === false) {
    params.set('include_graph_spec_snapshot', 'false')
  }
  const query = params.toString()
  const raw = (await fetchAPI(
    `/runs/${id}/status${query ? `?${query}` : ''}`,
  )) as RawRunStatus
  return normalizeRunStatus(raw)
}

export async function getRunProcessedItemsPage(
  runId: string | number,
  options: ListProcessedItemsOptions = {},
): Promise<ProcessedItemsPage> {
  const params = new URLSearchParams()
  if (options.limit != null) {
    params.set('limit', String(options.limit))
  }
  if (options.offset != null) {
    params.set('offset', String(options.offset))
  }
  if (options.sort) {
    params.set('sort', options.sort)
  }
  if (options.direction) {
    params.set('direction', options.direction)
  }
  if (options.status) {
    params.set('status', options.status)
  }
  const query = params.toString()
  const raw = (await fetchAPI(
    `/runs/${runId}/items${query ? `?${query}` : ''}`,
  )) as RawProcessedItemsPage
  return {
    ...raw,
    items: raw.items.map(_mapDbProcessedItem),
  }
}

export interface RunEstimatedAiCost {
  run_id: string
  currency: string
  estimated_total: string
  incomplete_estimate: boolean
  attempt_count: number
  node_breakdown: Array<{
    node_id: string | null
    node_type?: string | null
    estimated_total: string
  }>
  geocoder_provider_health?: Array<{
    provider: string
    auth_error: number
    rate_limit: number
    http_error: number
  }>
  geocoder_degraded?: boolean
}

export async function getRunEstimatedAiCost(runId: string): Promise<RunEstimatedAiCost> {
  return fetchAPI(`/runs/${runId}/estimated-ai-cost`) as Promise<RunEstimatedAiCost>
}

export interface ProjectEstimatedAiCost {
  project_id: number
  currency: string
  estimated_total: string
  incomplete_estimate: boolean
  attempt_count: number
  model_breakdown: Array<{ provider_model_id: string; estimated_total: string }>
}

export async function getProjectEstimatedAiCost(
  projectId: number,
): Promise<ProjectEstimatedAiCost> {
  return fetchAPI(`/projects/${projectId}/estimated-ai-cost`) as Promise<ProjectEstimatedAiCost>
}

export interface ProjectProcessedItem {
  id: number
  run_id: string
  flow_name: string
  title: string
  url: string | null
  status: string
  created_at: string
  source_file: string | null
  processing_count: number
  article_id: number | null
}

export interface ProjectProcessedItemsPage {
  total: number
  limit: number
  offset: number
  q: string | null
  items: ProjectProcessedItem[]
}

export interface ListProjectProcessedItemsOptions {
  q?: string | null
  limit?: number
  offset?: number
  articleId?: number | null
  url?: string | null
}

export async function listProjectProcessedItems(
  projectId: number,
  options: ListProjectProcessedItemsOptions = {},
): Promise<ProjectProcessedItemsPage> {
  const params = new URLSearchParams()
  if (options.q != null && options.q.trim()) {
    params.set('q', options.q.trim())
  }
  if (options.articleId != null) {
    params.set('article_id', String(options.articleId))
  } else if (options.url != null && options.url.trim()) {
    params.set('url', options.url.trim())
  }
  if (options.limit != null) {
    params.set('limit', String(options.limit))
  }
  if (options.offset != null) {
    params.set('offset', String(options.offset))
  }
  const query = params.toString()
  return fetchAPI(
    `/projects/${projectId}/processed-items${query ? `?${query}` : ''}`,
  ) as Promise<ProjectProcessedItemsPage>
}

interface RawProcessedItemDetail {
  id: number
  run_id: string
  synthetic?: boolean
  source_file: string | null
  input_preview?: string | null
  input: Record<string, unknown>
  output: Record<string, unknown> | null
  node_outputs: Record<string, unknown> | null
  node_logs: Record<string, string[]> | null
  status: string
  error: string | null
  created_at: string
  updated_at: string
  started_at?: string | null
  duration_ms?: number | null
  estimated_ai_cost?: string | number | null
  estimated_ai_cost_incomplete?: boolean
  estimated_ai_cost_currency?: string | null
  overlay?: Record<string, unknown> | null
  overlay_version?: number
  reviewed_output?: Record<string, unknown> | null
  merged_locations?: Array<Record<string, unknown>>
  merged_people?: Array<Record<string, unknown>>
  merged_organizations?: Array<Record<string, unknown>>
  stale_overlay_entries?: Array<Record<string, unknown>>
  stale_people_overlay_entries?: Array<Record<string, unknown>>
  stale_organizations_overlay_entries?: Array<Record<string, unknown>>
  article_context?: unknown
  semantic_indexing?: unknown
  article_embedding?: unknown
  article_meta?: unknown
  connections?: unknown
  node_timings?: Array<{ node_id: string; node_type: string; elapsed_ms: number }>
}

function _normalizeArticleContext(raw: unknown): ArticleContext {
  if (!raw || typeof raw !== 'object') {
    return {
      article_id: null,
      headline: null,
      body: '',
      resolution: 'none',
      reason: null,
    }
  }
  const o = raw as Record<string, unknown>
  const res = o.resolution
  const resolution: ArticleContext['resolution'] =
    res === 'substrate' || res === 'inline_fallback' || res === 'none' ? res : 'none'
  const aid = o.article_id
  const articleId =
    typeof aid === 'number' && !Number.isNaN(aid)
      ? aid
      : typeof aid === 'string'
        ? Number.parseInt(aid, 10) || null
        : null
  const hl = o.headline
  const headline = typeof hl === 'string' ? hl : null
  const bodyRaw = o.body
  const body = typeof bodyRaw === 'string' ? bodyRaw : ''
  const reasonRaw = o.reason
  const reason = typeof reasonRaw === 'string' ? reasonRaw : null
  return {
    article_id: articleId,
    headline,
    body,
    resolution,
    reason,
  }
}

function normalizeProcessedItemDetail(raw: RawProcessedItemDetail): ProcessedItem {
  const st = raw.status
  const uiStatus: ProcessedItem['status'] =
    st === 'skipped'
      ? 'skipped'
      : st === 'pending' ||
          st === 'running' ||
          st === 'succeeded' ||
          st === 'failed' ||
          st === 'timed_out' ||
          st === 'needs_attention'
        ? st
        : 'pending'
  const cur = _currencyFromRaw(raw.estimated_ai_cost_currency, 'USD')
  const overlayVersion =
    typeof raw.overlay_version === 'number' && !Number.isNaN(raw.overlay_version)
      ? raw.overlay_version
      : typeof raw.overlay_version === 'string'
        ? Number.parseInt(raw.overlay_version, 10) || 0
        : 0
  return {
    id: raw.id,
    run_id: raw.run_id,
    synthetic: Boolean(raw.synthetic),
    source_file: raw.source_file,
    input_preview: raw.input_preview ?? null,
    input: raw.input,
    output: raw.output,
    node_outputs: raw.node_outputs,
    node_logs: raw.node_logs,
    status: uiStatus,
    error: raw.error,
    created_at: raw.created_at,
    updated_at: raw.updated_at,
    started_at: raw.started_at ?? null,
    duration_ms:
      typeof raw.duration_ms === 'number' && !Number.isNaN(raw.duration_ms)
        ? raw.duration_ms
        : null,
    estimated_ai_cost: _parseCostAmount(raw.estimated_ai_cost),
    estimated_ai_cost_incomplete: Boolean(raw.estimated_ai_cost_incomplete),
    estimated_ai_cost_currency: cur,
    overlay: raw.overlay ?? null,
    overlay_version: overlayVersion,
    merged_locations: Array.isArray(raw.merged_locations) ? raw.merged_locations : [],
    merged_people: Array.isArray(raw.merged_people) ? raw.merged_people : [],
    merged_organizations: Array.isArray(raw.merged_organizations)
      ? raw.merged_organizations
      : [],
    stale_overlay_entries: Array.isArray(raw.stale_overlay_entries)
      ? raw.stale_overlay_entries
      : [],
    stale_people_overlay_entries: Array.isArray(raw.stale_people_overlay_entries)
      ? raw.stale_people_overlay_entries
      : [],
    stale_organizations_overlay_entries: Array.isArray(raw.stale_organizations_overlay_entries)
      ? raw.stale_organizations_overlay_entries
      : [],
    reviewed_output:
      raw.reviewed_output && typeof raw.reviewed_output === 'object'
        ? raw.reviewed_output
        : null,
    article_context: _normalizeArticleContext(raw.article_context),
    semantic_indexing: normalizeProcessedItemSemanticIndexing(raw.semantic_indexing),
    article_embedding: normalizeProcessedItemArticleEmbedding(raw.article_embedding),
    article_meta: normalizeProcessedItemArticleMetaRows(raw.article_meta),
    connections: normalizeProcessedItemConnections(raw.connections),
    node_timings: Array.isArray(raw.node_timings)
      ? raw.node_timings.map((row) => ({
          node_id: String(row.node_id),
          node_type: String(row.node_type),
          elapsed_ms: Number(row.elapsed_ms),
        }))
      : [],
  }
}

export async function getProcessedItem(
  runId: string | number,
  itemId: number
): Promise<ProcessedItem> {
  const raw = (await fetchAPI(`/runs/${runId}/items/${itemId}`)) as RawProcessedItemDetail
  return normalizeProcessedItemDetail(raw)
}

export async function patchProcessedItemOverlay(
  runId: string | number,
  itemId: number,
  overlay: Record<string, unknown>,
  ifMatchVersion: number
): Promise<ProcessedItem> {
  const raw = (await fetchAPI(`/runs/${runId}/items/${itemId}`, {
    method: 'PATCH',
    headers: {
      'If-Match': `"${ifMatchVersion}"`,
    },
    body: JSON.stringify({ overlay }),
  })) as RawProcessedItemDetail
  return normalizeProcessedItemDetail(raw)
}

export async function createProcessedItemArticleMeta(
  runId: string | number,
  itemId: number,
  body: {
    meta_type: string
    category: string
    rationale?: string
    confidence?: number
    prompt_preset?: string
  },
  ifMatchVersion: number,
): Promise<ProcessedItem> {
  const raw = (await fetchAPI(`/runs/${runId}/items/${itemId}/article-meta`, {
    method: 'POST',
    headers: {
      'If-Match': `"${ifMatchVersion}"`,
    },
    body: JSON.stringify(body),
  })) as RawProcessedItemDetail
  return normalizeProcessedItemDetail(raw)
}

export async function patchProcessedItemArticleMetaCategory(
  runId: string | number,
  itemId: number,
  metaRowId: number,
  category: string,
  ifMatchVersion: number,
): Promise<ProcessedItem> {
  const raw = (await fetchAPI(`/runs/${runId}/items/${itemId}/article-meta/${metaRowId}`, {
    method: 'PATCH',
    headers: {
      'If-Match': `"${ifMatchVersion}"`,
    },
    body: JSON.stringify({ category }),
  })) as RawProcessedItemDetail
  return normalizeProcessedItemDetail(raw)
}

export async function deleteProcessedItemArticleMeta(
  runId: string | number,
  itemId: number,
  metaRowId: number,
  ifMatchVersion: number,
): Promise<ProcessedItem> {
  const raw = (await fetchAPI(`/runs/${runId}/items/${itemId}/article-meta/${metaRowId}`, {
    method: 'DELETE',
    headers: {
      'If-Match': `"${ifMatchVersion}"`,
    },
  })) as RawProcessedItemDetail
  return normalizeProcessedItemDetail(raw)
}

export interface RerunItemResponse {
  item_id: number
  run_id: string
  status: string
  message: string
}

export async function rerunProcessedItem(
  runId: string | number,
  itemId: number,
  options: { useCurrentFlow?: boolean; continuePastProcessingGuard?: boolean } = {},
): Promise<RerunItemResponse> {
  const body: Record<string, boolean> = {}
  if (options.useCurrentFlow) body.use_current_flow = true
  if (options.continuePastProcessingGuard) body.continue_past_processing_guard = true
  return fetchAPI(`/runs/${runId}/items/${itemId}/rerun`, {
    method: 'POST',
    body: JSON.stringify(body),
  }) as Promise<RerunItemResponse>
}

export interface S3SyncItemResponse {
  item_id: number
  run_id: string
  message: string
}

/** Queue a worker upload that overwrites the story's S3 Output file with current JSON. */
export async function syncProcessedItemS3Output(
  runId: string | number,
  itemId: number
): Promise<S3SyncItemResponse> {
  return fetchAPI(`/runs/${runId}/items/${itemId}/s3-sync`, {
    method: 'POST',
  }) as Promise<S3SyncItemResponse>
}

export async function cancelRun(runId: string | number): Promise<Run> {
  const raw = (await fetchAPI(`/runs/${runId}/cancel`, {
    method: 'POST',
  })) as RawRunStatus
  return normalizeRunStatus(raw)
}

export async function checkHealth(): Promise<{ ok: boolean }> {
  return fetchAPI('/health') as Promise<{ ok: boolean }>
}

export async function createProject(data: ProjectCreate): Promise<Project> {
  return fetchAPI('/projects', {
    method: 'POST',
    body: JSON.stringify({
      name: data.name,
      slug: data.slug,
      workspace_id: data.workspace_id,
      ...(data.stylebook_id != null ? { stylebook_id: data.stylebook_id } : {}),
    }),
  }) as Promise<Project>
}

export async function listProjects(): Promise<Project[]> {
  return fetchAPI('/projects') as Promise<Project[]>
}

export async function getProject(id: number): Promise<Project> {
  return fetchAPI(`/projects/${id}`) as Promise<Project>
}

export async function getProjectBySlug(slug: string): Promise<Project> {
  return fetchAPI(`/projects/by-slug/${encodeURIComponent(slug)}`) as Promise<Project>
}

export async function getProjectStats(projectId: number): Promise<ProjectStats> {
  return fetchAPI(`/projects/${projectId}/stats`) as Promise<ProjectStats>
}

export async function getProjectStatsBySlug(slug: string): Promise<ProjectStats> {
  return fetchAPI(
    `/projects/by-slug/${encodeURIComponent(slug)}/stats`
  ) as Promise<ProjectStats>
}

export async function updateProject(id: number, data: ProjectUpdate): Promise<Project> {
  return fetchAPI(`/projects/${id}`, {
    method: 'PATCH',
    body: JSON.stringify(data),
  }) as Promise<Project>
}

export interface ProjectDeletePreview {
  project_id: number
  name: string
  slug: string
  flow_count: number
  run_count: number
  processed_item_count: number
  article_count: number
  api_credential_count: number
  secret_count: number
}

export async function getProjectDeletePreview(id: number): Promise<ProjectDeletePreview> {
  return fetchAPI(`/projects/${id}/delete-preview`) as Promise<ProjectDeletePreview>
}

export async function deleteProject(id: number, confirmName: string): Promise<void> {
  await fetchAPI(`/projects/${id}/delete`, {
    method: 'POST',
    body: JSON.stringify({ confirm_name: confirmName }),
  })
}

export async function listTemplates(): Promise<AgateTemplate[]> {
  return fetchAPI('/templates') as Promise<AgateTemplate[]>
}

export async function instantiateTemplate(
  templateId: string,
  body: { project_id: number; name?: string }
): Promise<Graph> {
  const raw = (await fetchAPI(`/templates/${templateId}/instantiate`, {
    method: 'POST',
    body: JSON.stringify(body),
  })) as RawGraph
  return normalizeGraph(raw)
}

export async function listProjectApiKeys(projectId: number): Promise<ApiKey[]> {
  const rows = (await fetchAPI(`/projects/${projectId}/secrets`)) as Array<{
    key_name: string
    created_at: string
    updated_at: string
  }>
  return rows.map((r) => ({
    key_name: r.key_name,
    created_at: r.created_at,
    updated_at: r.updated_at,
  }))
}

export async function setProjectApiKey(
  projectId: number,
  data: ApiKeyCreate
): Promise<ApiKey> {
  return fetchAPI(`/projects/${projectId}/secrets/${encodeURIComponent(data.key_name)}`, {
    method: 'PUT',
    body: JSON.stringify({ value: data.value }),
  }) as Promise<ApiKey>
}

export async function deleteProjectApiKey(projectId: number, keyName: string): Promise<void> {
  await fetchAPI(`/projects/${projectId}/secrets/${encodeURIComponent(keyName)}`, {
    method: 'DELETE',
  })
}
