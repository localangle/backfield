/** Label helpers for Stylebook candidate queues and the create-dialog link prompt. */

import type { QueueCandidateBase } from "@/lib/entityConfigs/candidateQueueTypes"
import { matchFoldKey } from "@/lib/matchNormalize"

export function normalizeLabelForCompare(value: string): string {
  return matchFoldKey(value)
}

function diceBigramCoefficient(a: string, b: string): number {
  if (a.length < 2 || b.length < 2) return 0
  const bigrams = (s: string) => {
    const arr: string[] = []
    for (let i = 0; i < s.length - 1; i++) arr.push(s.slice(i, i + 2))
    return arr
  }
  const A = bigrams(a)
  const B = bigrams(b)
  const counts = new Map<string, number>()
  for (const g of A) counts.set(g, (counts.get(g) ?? 0) + 1)
  let inter = 0
  for (const g of B) {
    const n = counts.get(g) ?? 0
    if (n > 0) {
      inter++
      counts.set(g, n - 1)
    }
  }
  return (2 * inter) / (A.length + B.length)
}

function similarityRankScore(label: string, needleRaw: string): number {
  const name = normalizeLabelForCompare(label)
  const needle = normalizeLabelForCompare(needleRaw)
  if (!name || !needle) return 0
  if (name === needle) return 1_000_000
  if (name.startsWith(needle) || needle.startsWith(name)) return 500_000
  if (name.includes(needle) || needle.includes(name)) return 200_000
  const ta = new Set(name.split(/[\s,]+/).filter(Boolean))
  const tb = new Set(needle.split(/[\s,]+/).filter(Boolean))
  let inter = 0
  for (const t of ta) if (tb.has(t)) inter++
  const union = ta.size + tb.size - inter
  const jaccard = union === 0 ? 0 : inter / union
  return jaccard * 10_000 + diceBigramCoefficient(name, needle) * 1000
}

/** Rank queue rows by how closely their display label matches a search needle. */
export function rankCandidatesByLabelSimilarity<T>(
  rows: T[],
  needle: string,
  getLabel: (row: T) => string,
): T[] {
  const scored = rows.map((row) => ({
    row,
    s: similarityRankScore(getLabel(row), needle),
  }))
  scored.sort((a, b) => {
    if (b.s !== a.s) return b.s - a.s
    return normalizeLabelForCompare(getLabel(a.row)).localeCompare(
      normalizeLabelForCompare(getLabel(b.row)),
    )
  })
  return scored.map((x) => x.row)
}

export type SimilarCanonicalPick = {
  canonicalId: string
  label: string
}

/**
 * Existing record to offer instead of creating a new one: the server's best match when it is
 * strong enough to link without asking, using the same rules as automatic matching.
 */
export function pickCreateLinkNudge(
  suggestions: ReadonlyArray<{ canonical_id: string; label: string; strong?: boolean }>,
): SimilarCanonicalPick | null {
  const strong = suggestions.find((suggestion) => suggestion.strong)
  return strong ? { canonicalId: strong.canonical_id, label: strong.label } : null
}

export type CreateRecommendationGroup = {
  /** Sorted member ids; identifies the group. */
  key: string
  displayName: string
  /** Open candidates in the group across the whole queue, not only this page. */
  count: number
}

/** Groups of open candidates the server recommends turning into one new record. */
export function createRecommendationGroupsOnPage<T extends QueueCandidateBase>(
  candidates: T[],
  getDisplayName: (candidate: T) => string,
): CreateRecommendationGroup[] {
  const groups = new Map<string, CreateRecommendationGroup>()
  for (const candidate of candidates) {
    const members = candidate.review_group ?? []
    if (members.length < 2) continue
    const key = [...members].sort((a, b) => a - b).join(",")
    if (groups.has(key)) continue
    groups.set(key, {
      key,
      displayName: getDisplayName(candidate).trim(),
      count: members.length,
    })
  }
  return [...groups.values()].sort(
    (a, b) =>
      b.count - a.count ||
      normalizeLabelForCompare(a.displayName).localeCompare(
        normalizeLabelForCompare(b.displayName),
      ),
  )
}
