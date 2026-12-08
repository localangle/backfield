/** Labels and accept-request helpers shared by candidate queues and review result pages. */

import type {
  CandidateReviewFields,
  CheckResultReview,
  Recommendation,
  RecommendationAcceptItem,
  RecommendationAction,
  RecommendationSource,
  RecommendationTier,
  ReviewEntity,
} from "@/lib/stylebook-api/review"

export type BulkAcceptTier = Exclude<RecommendationTier, "needs_review">

export const BULK_ACCEPT_TIERS: readonly BulkAcceptTier[] = ["confident", "likely"]

export const TIER_LABELS: Record<RecommendationTier, string> = {
  confident: "Confident",
  likely: "Likely",
  needs_review: "Needs review",
}

export const SOURCE_LABELS: Record<RecommendationSource, string> = {
  review_run: "From review",
  ingest: "From processing",
  cleanup_tool: "From a connected tool",
}

/** Actions the server can carry out; the rest describe an issue for a person to decide. */
const ACCEPTABLE_ACTIONS: ReadonlySet<RecommendationAction> = new Set([
  "link",
  "create",
  "defer",
  "merge",
  "split",
  "keep_separate",
])

export function canAcceptRecommendation(
  recommendation: Recommendation | null | undefined,
): recommendation is Recommendation & { fingerprint: string } {
  return (
    recommendation != null &&
    ACCEPTABLE_ACTIONS.has(recommendation.action) &&
    Boolean(recommendation.fingerprint)
  )
}

/** Bulk accept skips anything whose records changed after the review. */
export function acceptableInBulk(
  recommendation: Recommendation | null | undefined,
  changedSinceReview: boolean | undefined,
  tier: BulkAcceptTier,
): recommendation is Recommendation & { fingerprint: string } {
  return (
    canAcceptRecommendation(recommendation) && !changedSinceReview && recommendation.tier === tier
  )
}

/** Accept item for one candidate; group members ride along so a new record is made once. */
export function candidateAcceptItem(
  entity: ReviewEntity,
  candidate: { id: number } & CandidateReviewFields,
  options: { allowChanged?: boolean } = {},
): RecommendationAcceptItem | null {
  if (!canAcceptRecommendation(candidate.recommendation)) return null
  const fingerprint = candidate.recommendation.fingerprint
  const group = candidate.review_group ?? []
  return {
    item_id: `candidate-${candidate.id}`,
    kind: "candidate",
    entity,
    candidate_id: candidate.id,
    group_candidate_ids: group.filter((id) => id !== candidate.id),
    fingerprint,
    allow_changed: options.allowChanged ?? false,
  }
}

/** One accept item per candidate or per group of candidates sharing a new record. */
export function candidateBulkAcceptItems(
  entity: ReviewEntity,
  candidates: Array<{ id: number } & CandidateReviewFields>,
  tier: BulkAcceptTier,
): RecommendationAcceptItem[] {
  const covered = new Set<number>()
  const items: RecommendationAcceptItem[] = []
  for (const candidate of candidates) {
    if (covered.has(candidate.id)) continue
    if (!acceptableInBulk(candidate.recommendation, candidate.changed_since_review, tier)) continue
    const item = candidateAcceptItem(entity, candidate)
    if (!item) continue
    covered.add(candidate.id)
    for (const id of item.group_candidate_ids ?? []) covered.add(id)
    items.push(item)
  }
  return items
}

export function checkResultAcceptItem(
  review: CheckResultReview,
  options: { allowChanged?: boolean } = {},
): RecommendationAcceptItem | null {
  if (!canAcceptRecommendation(review.recommendation)) return null
  const fingerprint = review.recommendation.fingerprint
  return {
    item_id: `result-${review.result_id}`,
    kind: "check_result",
    result_id: review.result_id,
    fingerprint,
    allow_changed: options.allowChanged ?? false,
  }
}

export function checkBulkAcceptItems(
  reviews: Record<string, CheckResultReview>,
  tier: BulkAcceptTier,
): RecommendationAcceptItem[] {
  return Object.values(reviews).flatMap((review) => {
    if (!acceptableInBulk(review.recommendation, review.changed_since_review, tier)) return []
    const item = checkResultAcceptItem(review)
    return item ? [item] : []
  })
}

/** Plain-language result of an accept request. */
export function acceptOutcomeMessage(totals: {
  applied: number
  skipped: number
  failed: number
}): string | null {
  if (totals.skipped === 0 && totals.failed === 0) return null
  const parts = [`Accepted ${totals.applied}.`]
  if (totals.skipped > 0) {
    parts.push(
      `${totals.skipped} ${totals.skipped === 1 ? "was" : "were"} skipped because the records changed or were already handled.`,
    )
  }
  if (totals.failed > 0) parts.push(`${totals.failed} could not be accepted.`)
  return parts.join(" ")
}

/** What accepting a check result's recommendation does, in plain words. */
export function describeCheckRecommendation(
  recommendation: Recommendation,
  labelFor: (canonicalId: string) => string | undefined,
): string {
  switch (recommendation.action) {
    case "merge": {
      if (recommendation.groups.length === 1) {
        const group = recommendation.groups[0]
        const keeper = labelFor(group.keeper_id ?? group.member_ids[0])
        return keeper ? `Merge into “${keeper}”` : "Merge these records"
      }
      return `Merge into ${recommendation.groups.length} records`
    }
    case "split":
      return "Merge some of these and keep the rest separate"
    case "keep_separate":
      return "Keep these separate"
    case "flag":
      return "Needs a closer look"
    case "keep":
      return "Looks fine as is"
    default:
      return "Needs your decision"
  }
}
