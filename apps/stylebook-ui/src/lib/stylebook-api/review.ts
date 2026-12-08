import { stylebookJsonFetch } from "@/lib/stylebook-api/client"

export type RecommendationTier = "confident" | "likely" | "needs_review"
export type RecommendationSource = "review_run" | "ingest" | "cleanup_tool"
export type RecommendationAction =
  | "link"
  | "create"
  | "defer"
  | "merge"
  | "split"
  | "keep_separate"
  | "flag"
  | "keep"

export interface RecommendationGroup {
  member_ids: string[]
  keeper_id?: string | null
}

export interface Recommendation {
  action: RecommendationAction
  target_canonical_id?: string | null
  groups: RecommendationGroup[]
  tier: RecommendationTier
  source: RecommendationSource
  model?: string | null
  model_confidence?: number | null
  fingerprint?: string | null
  rationale?: string | null
  review_run_id?: string | null
  created_at?: string | null
}

/** Review fields the server attaches to each candidate row. */
export interface CandidateReviewFields {
  recommendation?: Recommendation | null
  changed_since_review?: boolean
  /** Open candidates (this one included) recommended for the same new record. */
  review_group?: number[]
}

/** Review fields for one check result, keyed by cluster id or record id. */
export interface CheckResultReview {
  result_id: number
  recommendation?: Recommendation | null
  changed_since_review: boolean
}

export interface TierCounts {
  confident: number
  likely: number
  needs_review: number
}

export interface QueueCounts {
  open: number
  changed: number
  tiers: TierCounts
}

export type ReviewPhase = "candidates" | "questionable" | "duplicates" | "mismatches" | "geography"
export type ReviewEntity = "people" | "organizations" | "locations"

export interface ReviewQueue {
  id: string
  kind: "candidates" | "check"
  phase: ReviewPhase
  entity: ReviewEntity
  check_id?: string | null
  counts: QueueCounts
  status: string
  completed_at?: string | null
  error_message?: string | null
}

export interface ReviewModelChoice {
  id: string
  name: string
  provider_model_id: string
}

export interface ReviewModels {
  models: ReviewModelChoice[]
  /** The previous review's model (or the only one); null when the editor must choose. */
  selected_model_config_id: string | null
}

export interface ReviewEstimatePhase {
  phase: ReviewPhase
  questions: number
  model_calls: number
}

export interface ReviewEstimate {
  model_config_id: string
  provider_model_id: string
  phases: ReviewEstimatePhase[]
  model_calls: number
  estimated_cost_usd: number | null
  price_known: boolean
  requires_confirmation: boolean
  confirmation_threshold: number
}

export type ReviewRunStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled"

export interface ReviewPhaseProgress {
  status: "pending" | "running" | "done" | "failed"
  total: number
  done: number
  model_calls: number
  error?: string | null
}

export interface ReviewRun {
  id: string
  status: ReviewRunStatus
  phase: ReviewPhase | null
  progress: { phases: Record<string, ReviewPhaseProgress> }
  provider_model_id: string | null
  model_call_count: number
  actual_cost: string | number | null
  error_message: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export interface RecommendationAcceptItem {
  item_id: string
  kind: "candidate" | "check_result"
  entity?: ReviewEntity
  candidate_id?: number
  group_candidate_ids?: number[]
  result_id?: number
  fingerprint: string
  allow_changed?: boolean
}

export interface RecommendationAcceptResponse {
  cleanup_run_id: string
  counts: { would_apply: number; applied: number; noop: number; error: number }
  items: Array<{
    item_id: string
    status: string
    reason?: string | null
    message?: string | null
  }>
  ceiling_reached: boolean
}

/** Largest accept request the server takes. */
export const MAX_ACCEPT_ITEMS_PER_REQUEST = 100

function reviewPath(stylebookSlug: string, suffix: string): string {
  return `/v1/stylebooks/${encodeURIComponent(stylebookSlug)}/review/${suffix}`
}

export async function getReviewModels(stylebookSlug: string): Promise<ReviewModels> {
  return stylebookJsonFetch<ReviewModels>(reviewPath(stylebookSlug, "models"), {
    cache: "no-store",
  })
}

export async function getReviewEstimate(
  stylebookSlug: string,
  modelConfigId: string,
): Promise<ReviewEstimate> {
  const query = new URLSearchParams({ model_config_id: modelConfigId })
  return stylebookJsonFetch<ReviewEstimate>(reviewPath(stylebookSlug, `estimate?${query}`), {
    cache: "no-store",
  })
}

export async function startReviewRun(
  stylebookSlug: string,
  modelConfigId: string,
): Promise<ReviewRun> {
  return stylebookJsonFetch<ReviewRun>(reviewPath(stylebookSlug, "runs"), {
    method: "POST",
    body: JSON.stringify({ confirm: true, model_config_id: modelConfigId }),
  })
}

export async function getLatestReviewRun(
  stylebookSlug: string,
  signal?: AbortSignal,
): Promise<ReviewRun | null> {
  return stylebookJsonFetch<ReviewRun | null>(reviewPath(stylebookSlug, "runs/latest"), {
    cache: "no-store",
    signal,
  })
}

export async function cancelReviewRun(stylebookSlug: string, runId: string): Promise<ReviewRun> {
  return stylebookJsonFetch<ReviewRun>(
    reviewPath(stylebookSlug, `runs/${encodeURIComponent(runId)}/cancel`),
    { method: "POST" },
  )
}

export async function getReviewQueues(
  stylebookSlug: string,
  project?: string,
  signal?: AbortSignal,
): Promise<{ queues: ReviewQueue[] }> {
  const suffix = project ? `?${new URLSearchParams({ project }).toString()}` : ""
  return stylebookJsonFetch<{ queues: ReviewQueue[] }>(
    `${reviewPath(stylebookSlug, "queues")}${suffix}`,
    { cache: "no-store", signal },
  )
}

/** Accept recommendations, sending at most one server request's worth at a time. */
export async function acceptRecommendations(
  stylebookSlug: string,
  items: RecommendationAcceptItem[],
): Promise<{ applied: number; skipped: number; failed: number }> {
  const totals = { applied: 0, skipped: 0, failed: 0 }
  for (let start = 0; start < items.length; start += MAX_ACCEPT_ITEMS_PER_REQUEST) {
    const chunk = items.slice(start, start + MAX_ACCEPT_ITEMS_PER_REQUEST)
    const response = await stylebookJsonFetch<RecommendationAcceptResponse>(
      reviewPath(stylebookSlug, "recommendations/accept"),
      { method: "POST", body: JSON.stringify({ items: chunk }) },
    )
    totals.applied += response.counts.applied
    totals.skipped += response.counts.noop
    totals.failed += response.counts.error
  }
  return totals
}
