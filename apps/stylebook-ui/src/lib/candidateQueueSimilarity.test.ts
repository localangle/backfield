import { describe, expect, it } from "vitest"
import {
  createRecommendationGroupsOnPage,
  normalizeLabelForCompare,
  pickCreateLinkNudge,
} from "@/lib/candidateQueueSimilarity"

function row(id: number, name: string, reviewGroup: number[] = []) {
  return {
    id,
    project_id: 1,
    project_slug: "news",
    project_name: "News",
    name,
    review_group: reviewGroup,
  }
}

describe("candidateQueueSimilarity", () => {
  it("normalizes labels for comparison", () => {
    expect(normalizeLabelForCompare("  Ronald  Acuña ")).toBe("ronald acuna")
  })

  it("lists each server create group once, sized across the whole queue", () => {
    const rows = [
      row(1, "Ronald Acuña", [1, 2, 9]),
      row(2, "Ronald Acuña", [9, 2, 1]),
      row(3, "Ronald Acuña"),
      row(4, "Mike Trout", [4, 5]),
    ]

    expect(createRecommendationGroupsOnPage(rows, (candidate) => candidate.name)).toEqual([
      { key: "1,2,9", displayName: "Ronald Acuña", count: 3 },
      { key: "4,5", displayName: "Mike Trout", count: 2 },
    ])
  })

  it("nudges toward the server's strong match only", () => {
    expect(
      pickCreateLinkNudge([
        { canonical_id: "a", label: "Ronald Acuna" },
        { canonical_id: "b", label: "Ronald Acuña Jr.", strong: true },
      ]),
    ).toEqual({ canonicalId: "b", label: "Ronald Acuña Jr." })
    expect(pickCreateLinkNudge([{ canonical_id: "a", label: "Ronald Acuña" }])).toBeNull()
  })
})
