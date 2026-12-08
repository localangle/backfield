import type { CandidateQueueSuggestionLabels } from "@/lib/entityConfigs/candidateQueueTypes"
import type { Recommendation } from "@/lib/stylebook-api/review"

export type SuggestedRowAction = "link" | "create_new" | "defer" | null

type CandidateWithSuggestion = {
  recommendation?: Recommendation | null
  canonical_suggestion?: { suggested_action?: string | null } | null
}

/** Row action from the candidate's recommendation (or its raw suggestion on older rows). */
export function suggestedRowAction(candidate: CandidateWithSuggestion): SuggestedRowAction {
  const action = candidate.recommendation?.action
  if (action === "link") return "link"
  if (action === "create") return "create_new"
  if (action === "defer") return "defer"
  const raw = candidate.canonical_suggestion?.suggested_action
  if (raw === "link_existing") return "link"
  if (raw === "materialize_new") return "create_new"
  if (raw === "defer") return "defer"
  return null
}

export function suggestedActionShortLabel(
  candidate: CandidateWithSuggestion,
  labels: CandidateQueueSuggestionLabels,
): string | null {
  const sug = suggestedRowAction(candidate)
  if (sug === "link") return labels.link
  if (sug === "create_new") return labels.create_new
  if (sug === "defer") return labels.defer
  return null
}
