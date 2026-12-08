import { AlertTriangle, Check, Loader2 } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { SOURCE_LABELS, TIER_LABELS } from "@/lib/reviewRecommendations"
import type { Recommendation, RecommendationTier } from "@/lib/stylebook-api/review"

const TIER_BADGE_CLASS: Record<RecommendationTier, string> = {
  confident: "border-green-600/40 bg-green-50 text-green-800",
  likely: "border-sky-600/40 bg-sky-50 text-sky-800",
  needs_review: "border-amber-600/40 bg-amber-50 text-amber-800",
}

type RecommendationSummaryProps = {
  recommendation: Recommendation
  /** What accepting will do, in plain words (for example "Link to Jane Doe"). */
  description: string
  changedSinceReview?: boolean
  accepting?: boolean
  /** Omit when the viewer cannot edit; the recommendation still shows. */
  onAccept?: () => void
  className?: string
}

/** One recommendation: tier, where it came from, what it does, and an accept action. */
export function RecommendationSummary({
  recommendation,
  description,
  changedSinceReview = false,
  accepting = false,
  onAccept,
  className,
}: RecommendationSummaryProps) {
  const tier: RecommendationTier = changedSinceReview ? "needs_review" : recommendation.tier
  return (
    <div className={cn("flex flex-col gap-1 min-w-0", className)}>
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant="outline" className={cn("font-normal", TIER_BADGE_CLASS[tier])}>
          {TIER_LABELS[tier]}
        </Badge>
        <span className="text-sm">{description}</span>
        <span className="text-xs text-muted-foreground">{SOURCE_LABELS[recommendation.source]}</span>
        {onAccept ? (
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-7 px-2"
            disabled={accepting}
            onClick={onAccept}
          >
            {accepting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
            ) : (
              <Check className="h-3.5 w-3.5" aria-hidden />
            )}
            <span className="ml-1">Accept</span>
          </Button>
        ) : null}
      </div>
      {changedSinceReview ? (
        <p className="flex items-center gap-1 text-xs text-amber-700">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden />
          These records changed after the review. Check before accepting.
        </p>
      ) : null}
      {recommendation.rationale ? (
        <p className="text-xs text-muted-foreground line-clamp-2">{recommendation.rationale}</p>
      ) : null}
    </div>
  )
}
