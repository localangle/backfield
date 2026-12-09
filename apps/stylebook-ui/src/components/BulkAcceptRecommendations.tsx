import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { BULK_ACCEPT_TIERS, TIER_LABELS, type BulkAcceptTier } from "@/lib/reviewRecommendations"
import type { TierCounts } from "@/lib/stylebook-api/review"

type BulkAcceptRecommendationsProps = {
  /** Unchanged recommendations per tier across the whole list, not just this page. */
  counts: TierCounts | null
  acceptingTier: BulkAcceptTier | null
  onAccept: (tier: BulkAcceptTier) => void
}

/** "Accept all confident" / "Accept all likely" for one list. */
export function BulkAcceptRecommendations({
  counts,
  acceptingTier,
  onAccept,
}: BulkAcceptRecommendationsProps) {
  if (!counts) return null
  const tiers = BULK_ACCEPT_TIERS.filter((tier) => counts[tier] > 0)
  if (tiers.length === 0) return null
  return (
    <div className="flex flex-wrap items-center gap-2">
      {tiers.map((tier) => (
        <Button
          key={tier}
          type="button"
          size="sm"
          variant={tier === "confident" ? "default" : "outline"}
          disabled={acceptingTier !== null}
          onClick={() => onAccept(tier)}
        >
          {acceptingTier === tier ? (
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          ) : null}
          <span className={acceptingTier === tier ? "ml-1.5" : undefined}>
            Accept all {TIER_LABELS[tier].toLowerCase()} ({counts[tier].toLocaleString()})
          </span>
        </Button>
      ))}
      <span className="text-xs text-muted-foreground">
        Skips anything that changed after the review.
      </span>
    </div>
  )
}
