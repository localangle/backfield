import { useCallback, useEffect, useRef, useState } from "react"
import { Link, useLocation } from "react-router-dom"
import { Breadcrumbs } from "@/components/Breadcrumbs"
import { StylebookHomeTabs } from "@/components/StylebookHomeTabs"
import { useAppMessage } from "@/components/AppMessageProvider"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Building2, Loader2, MapPin, Play, Square, Users } from "lucide-react"
import { useProjectCatalogScope } from "@/lib/catalogNavigation"
import { useScopeBreadcrumbRoot } from "@/lib/breadcrumbs"
import { useSelectedStylebookLabel } from "@/lib/stylebookScopeContext"
import { useCanEditStylebook } from "@/lib/stylebookEditContext"
import { cleanupCheckConfigById } from "@/lib/cleanupChecks"
import {
  cleanupCheckStaleness,
  formatCleanupLastRun,
  formatCleanupStalenessLabel,
  type CleanupCheckStaleness,
} from "@/lib/cleanupHubLastRun"
import { TIER_LABELS } from "@/lib/reviewRecommendations"
import { StylebookApiError } from "@/lib/stylebook-api/client"
import {
  cancelReviewRun,
  getLatestReviewRun,
  getReviewEstimate,
  getReviewModels,
  getReviewQueues,
  startReviewRun,
  type ReviewEntity,
  type ReviewEstimate,
  type ReviewModelChoice,
  type ReviewPhase,
  type ReviewQueue,
  type ReviewRun,
} from "@/lib/stylebook-api/review"

const POLL_INTERVAL_MS = 2000

const PHASE_LABELS: Record<ReviewPhase, string> = {
  candidates: "Candidates",
  questionable: "Questionable records",
  duplicates: "Possible duplicates",
  mismatches: "Mismatched links",
  geography: "Geography",
}

const CANDIDATE_QUEUE_TITLES: Record<ReviewEntity, string> = {
  people: "People candidates",
  organizations: "Organization candidates",
  locations: "Location candidates",
}

const ENTITY_ICONS: Record<ReviewEntity, typeof Users> = {
  people: Users,
  organizations: Building2,
  locations: MapPin,
}

function isActive(run: ReviewRun | null): boolean {
  return run?.status === "queued" || run?.status === "running"
}

function formatDollars(amount: number): string {
  if (amount > 0 && amount < 0.01) return "less than $0.01"
  return `$${amount.toFixed(2)}`
}

function estimatedCostLabel(estimate: ReviewEstimate): string {
  if (estimate.model_calls === 0) return "No cost: nothing needs an AI answer right now."
  if (!estimate.price_known || estimate.estimated_cost_usd == null) {
    return "Pricing for this model isn't available, so the cost can't be estimated."
  }
  return `About ${formatDollars(estimate.estimated_cost_usd)}`
}

function actualCostLabel(run: ReviewRun): string | null {
  if (run.actual_cost == null) return null
  const amount = Number(run.actual_cost)
  return Number.isFinite(amount) ? formatDollars(amount) : null
}

function queueTitle(queue: ReviewQueue): string {
  if (queue.kind === "candidates") return CANDIDATE_QUEUE_TITLES[queue.entity]
  return cleanupCheckConfigById(queue.check_id ?? "")?.title ?? queue.id
}

function queueDescription(queue: ReviewQueue): string | null {
  if (queue.kind === "candidates") return "New names waiting to be linked or added."
  return cleanupCheckConfigById(queue.check_id ?? "")?.description ?? null
}

export default function Cleanup() {
  const { showError } = useAppMessage()
  const canEdit = useCanEditStylebook()
  const {
    stylebookSlug,
    catalogBasePath,
    catalogScopeSuffix,
    projectFilterSlug,
    projectScopeSlug,
  } = useProjectCatalogScope()
  const candidateProjectSlug = projectFilterSlug || projectScopeSlug || undefined
  const crumbRoot = useScopeBreadcrumbRoot()
  const selectedStylebookLabel = useSelectedStylebookLabel()
  const location = useLocation()
  const [queues, setQueues] = useState<ReviewQueue[]>([])
  const [queuesLoading, setQueuesLoading] = useState(true)
  const [latestRun, setLatestRun] = useState<ReviewRun | null>(null)
  const [estimate, setEstimate] = useState<ReviewEstimate | null>(null)
  const [estimateOpen, setEstimateOpen] = useState(false)
  const [estimateLoading, setEstimateLoading] = useState(false)
  const [models, setModels] = useState<ReviewModelChoice[] | null>(null)
  const [modelId, setModelId] = useState<string | null>(null)
  const estimateSeqRef = useRef(0)
  const [starting, setStarting] = useState(false)
  const [stopping, setStopping] = useState(false)
  const loadSeqRef = useRef(0)

  const loadQueues = useCallback(
    async (signal?: AbortSignal) => {
      if (!stylebookSlug) return
      const seq = ++loadSeqRef.current
      try {
        const response = await getReviewQueues(stylebookSlug, candidateProjectSlug, signal)
        if (seq === loadSeqRef.current) setQueues(response.queues)
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") return
        showError(error instanceof Error ? error.message : "Failed to load review lists")
      } finally {
        if (seq === loadSeqRef.current) setQueuesLoading(false)
      }
    },
    [stylebookSlug, candidateProjectSlug, showError],
  )

  useEffect(() => {
    if (!stylebookSlug) return
    const controller = new AbortController()
    setQueuesLoading(true)
    void loadQueues(controller.signal)
    void getLatestReviewRun(stylebookSlug, controller.signal)
      .then(setLatestRun)
      .catch(() => undefined)
    return () => controller.abort()
  }, [stylebookSlug, loadQueues, location.key])

  const runActive = isActive(latestRun)
  const activePhase = latestRun?.phase ?? null

  useEffect(() => {
    if (!stylebookSlug || !runActive) return
    const handle = window.setInterval(() => {
      void getLatestReviewRun(stylebookSlug)
        .then(setLatestRun)
        .catch(() => undefined)
    }, POLL_INTERVAL_MS)
    return () => window.clearInterval(handle)
  }, [stylebookSlug, runActive])

  // Counts change as each phase finishes and once more when the review ends.
  const progressKey = latestRun ? `${latestRun.id}:${latestRun.status}:${activePhase}` : null
  const lastProgressKeyRef = useRef<string | null>(null)
  useEffect(() => {
    const previous = lastProgressKeyRef.current
    lastProgressKeyRef.current = progressKey
    if (previous === null || progressKey === null || previous === progressKey) return
    void loadQueues()
  }, [progressKey, loadQueues])

  const loadEstimate = useCallback(
    async (nextModelId: string) => {
      if (!stylebookSlug) return
      const seq = ++estimateSeqRef.current
      setModelId(nextModelId)
      setEstimate(null)
      setEstimateLoading(true)
      try {
        const next = await getReviewEstimate(stylebookSlug, nextModelId)
        if (seq === estimateSeqRef.current) setEstimate(next)
      } catch (error) {
        if (seq === estimateSeqRef.current) {
          showError(error instanceof Error ? error.message : "Failed to estimate the review")
        }
      } finally {
        if (seq === estimateSeqRef.current) setEstimateLoading(false)
      }
    },
    [stylebookSlug, showError],
  )

  const openEstimate = useCallback(async () => {
    if (!stylebookSlug) return
    estimateSeqRef.current += 1
    setEstimate(null)
    setModels(null)
    setModelId(null)
    setEstimateOpen(true)
    setEstimateLoading(true)
    try {
      const choices = await getReviewModels(stylebookSlug)
      setModels(choices.models)
      if (choices.selected_model_config_id) {
        await loadEstimate(choices.selected_model_config_id)
      } else {
        setEstimateLoading(false)
      }
    } catch (error) {
      setEstimateOpen(false)
      setEstimateLoading(false)
      showError(error instanceof Error ? error.message : "Failed to load AI models")
    }
  }, [stylebookSlug, showError, loadEstimate])

  const startReview = useCallback(async () => {
    if (!stylebookSlug || !modelId) return
    setStarting(true)
    try {
      setLatestRun(await startReviewRun(stylebookSlug, modelId))
      setEstimateOpen(false)
    } catch (error) {
      if (error instanceof StylebookApiError && error.status === 409) {
        setEstimateOpen(false)
        setLatestRun(await getLatestReviewRun(stylebookSlug).catch(() => null))
        showError("A review is already running for this Stylebook.")
        return
      }
      showError(error instanceof Error ? error.message : "Failed to start the review")
    } finally {
      setStarting(false)
    }
  }, [stylebookSlug, modelId, showError])

  const stopReview = useCallback(async () => {
    if (!stylebookSlug || !latestRun) return
    setStopping(true)
    try {
      setLatestRun(await cancelReviewRun(stylebookSlug, latestRun.id))
    } catch (error) {
      showError(error instanceof Error ? error.message : "Failed to stop the review")
    } finally {
      setStopping(false)
    }
  }, [stylebookSlug, latestRun, showError])

  const queueHref = (queue: ReviewQueue): string =>
    queue.kind === "candidates"
      ? `${catalogBasePath}/${queue.entity}/candidates${catalogScopeSuffix}`
      : `${catalogBasePath}/cleanup/${queue.check_id}${catalogScopeSuffix}`

  return (
    <div className="space-y-6">
      <div>
        <Breadcrumbs items={[{ label: crumbRoot.label }]} className="mb-3" />
        <h1 className="text-3xl font-bold">{selectedStylebookLabel}</h1>
        <p className="text-muted-foreground mt-2 max-w-3xl">
          A review works through new candidates and every record in this Stylebook, then
          recommends what to do with each issue it finds. Accept recommendations in bulk or one at
          a time from each list below.
        </p>
      </div>

      <StylebookHomeTabs />

      <ReviewStatusPanel
        run={latestRun}
        canEdit={canEdit}
        stopping={stopping}
        onRun={() => void openEstimate()}
        onStop={() => void stopReview()}
      />

      <div className="rounded-lg border overflow-hidden">
        <table className="w-full table-fixed text-sm">
          <colgroup>
            <col style={{ width: "4%" }} />
            <col style={{ width: "44%" }} />
            <col style={{ width: "10%" }} />
            <col style={{ width: "10%" }} />
            <col style={{ width: "22%" }} />
            <col style={{ width: "10%" }} />
          </colgroup>
          <thead className="bg-muted/50 text-left">
            <tr>
              <th className="px-4 py-3 font-medium" aria-label="Type" />
              <th className="px-4 py-3 font-medium">List</th>
              <th className="px-4 py-3 font-medium text-right">Open</th>
              <th className="px-4 py-3 font-medium text-right">Changed</th>
              <th className="px-4 py-3 font-medium">Recommendations</th>
              <th className="px-4 py-3 font-medium text-right">
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {queuesLoading && queues.length === 0 ? (
              <tr className="border-t">
                <td colSpan={6} className="px-4 py-8 text-center text-muted-foreground">
                  <span className="inline-flex items-center gap-2">
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                    Loading review lists…
                  </span>
                </td>
              </tr>
            ) : (
              queues.map((queue) => (
                <ReviewQueueRow
                  key={queue.id}
                  queue={queue}
                  href={queueHref(queue)}
                  running={runActive && activePhase === queue.phase}
                />
              ))
            )}
          </tbody>
        </table>
      </div>

      <Dialog
        open={estimateOpen}
        onOpenChange={(open) => {
          if (!starting) setEstimateOpen(open)
        }}
      >
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Run a review?</DialogTitle>
            <DialogDescription>
              The review asks an AI model only about questions it hasn't answered before.
            </DialogDescription>
          </DialogHeader>
          {models === null ? (
            <div className="flex items-center gap-2 py-4 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
              Loading AI models…
            </div>
          ) : models.length === 0 ? (
            <p className="py-2 text-sm text-muted-foreground">
              No AI models are set up for this organization. Add one in Settings → AI models,
              then run the review again.
            </p>
          ) : (
            <div className="space-y-4">
              <ReviewModelPicker
                models={models}
                value={modelId}
                disabled={starting}
                onChange={(next) => void loadEstimate(next)}
              />
              {modelId === null ? (
                <p className="text-sm text-muted-foreground">
                  Choose a model to see what the review will cost.
                </p>
              ) : estimateLoading || !estimate ? (
                <div className="flex items-center gap-2 text-sm text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                  Estimating…
                </div>
              ) : (
                <ReviewEstimateDetails estimate={estimate} />
              )}
            </div>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={starting}
              onClick={() => setEstimateOpen(false)}
            >
              Cancel
            </Button>
            <Button
              type="button"
              disabled={starting || estimateLoading || !estimate || !modelId}
              onClick={() => void startReview()}
            >
              {starting ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : null}
              <span className={starting ? "ml-1.5" : undefined}>Start review</span>
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

function ReviewModelPicker({
  models,
  value,
  disabled,
  onChange,
}: {
  models: ReviewModelChoice[]
  value: string | null
  disabled: boolean
  onChange: (modelId: string) => void
}) {
  return (
    <div className="space-y-1.5">
      <Label htmlFor="review-model">AI model</Label>
      <Select value={value ?? undefined} onValueChange={onChange} disabled={disabled}>
        <SelectTrigger id="review-model">
          <SelectValue placeholder="Choose a model…" />
        </SelectTrigger>
        <SelectContent>
          {models.map((model) => (
            <SelectItem key={model.id} value={model.id}>
              {model.name === model.provider_model_id
                ? model.name
                : `${model.name} (${model.provider_model_id})`}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <p className="text-xs text-muted-foreground">
        Later reviews of this Stylebook start with the model you choose.
      </p>
    </div>
  )
}

function ReviewEstimateDetails({ estimate }: { estimate: ReviewEstimate }) {
  return (
    <div className="space-y-3 text-sm">
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        <dt className="text-muted-foreground">AI requests</dt>
        <dd>About {estimate.model_calls.toLocaleString()}</dd>
        <dt className="text-muted-foreground">Estimated cost</dt>
        <dd>{estimatedCostLabel(estimate)}</dd>
      </dl>
      <ul className="space-y-0.5 text-muted-foreground">
        {estimate.phases.map((phase) => (
          <li key={phase.phase}>
            {PHASE_LABELS[phase.phase]}: {phase.questions.toLocaleString()} to check,{" "}
            {phase.model_calls.toLocaleString()} AI{" "}
            {phase.model_calls === 1 ? "request" : "requests"}
          </li>
        ))}
      </ul>
      {estimate.requires_confirmation ? (
        <p className="rounded-md border border-amber-600/40 bg-amber-50 px-3 py-2 text-amber-800">
          This is a large review. Make sure the cost is expected before starting.
        </p>
      ) : null}
    </div>
  )
}

const STATUS_LABELS: Record<ReviewRun["status"], string> = {
  queued: "Starting",
  running: "Running",
  succeeded: "Finished",
  failed: "Failed",
  cancelled: "Stopped",
}

function ReviewStatusPanel({
  run,
  canEdit,
  stopping,
  onRun,
  onStop,
}: {
  run: ReviewRun | null
  canEdit: boolean
  stopping: boolean
  onRun: () => void
  onStop: () => void
}) {
  const active = isActive(run)
  const finishedAt = run?.finished_at ?? undefined
  const cost = run ? actualCostLabel(run) : null
  return (
    <div className="rounded-lg border p-4 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-1">
          <div className="font-medium">
            {run ? `Last review: ${STATUS_LABELS[run.status]}` : "No review has run yet"}
          </div>
          {!active && run ? (
            <div className="text-sm text-muted-foreground space-y-0.5">
              {finishedAt ? <div>{formatCleanupLastRun(finishedAt)}</div> : null}
              <ReviewStalenessIndicator
                staleness={cleanupCheckStaleness(finishedAt)}
                label={formatCleanupStalenessLabel(finishedAt)}
              />
              <div>
                {run.model_call_count.toLocaleString()} AI{" "}
                {run.model_call_count === 1 ? "request" : "requests"}
                {cost ? `, ${cost}` : ""}
              </div>
              {run.status === "failed" && run.error_message ? (
                <div className="text-destructive">{run.error_message}</div>
              ) : null}
            </div>
          ) : null}
        </div>
        {canEdit ? (
          active ? (
            <Button type="button" variant="outline" disabled={stopping} onClick={onStop}>
              {stopping ? (
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
              ) : (
                <Square className="h-3.5 w-3.5" aria-hidden />
              )}
              <span className="ml-1.5">Stop review</span>
            </Button>
          ) : (
            <Button type="button" onClick={onRun}>
              <Play className="h-4 w-4" aria-hidden />
              <span className="ml-1.5">Run review</span>
            </Button>
          )
        ) : null}
      </div>
      {active && run ? <ReviewPhaseProgress run={run} /> : null}
    </div>
  )
}

function ReviewPhaseProgress({ run }: { run: ReviewRun }) {
  return (
    <ol className="grid gap-2 sm:grid-cols-5 text-sm">
      {(Object.keys(PHASE_LABELS) as ReviewPhase[]).map((phase) => {
        const progress = run.progress.phases[phase]
        const status = progress?.status ?? "pending"
        return (
          <li key={phase} className="rounded-md border px-3 py-2">
            <div className="font-medium">{PHASE_LABELS[phase]}</div>
            <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
              {status === "running" ? (
                <Loader2 className="h-3 w-3 animate-spin" aria-hidden />
              ) : null}
              {status === "done"
                ? "Done"
                : status === "failed"
                  ? "Had a problem"
                  : status === "running"
                    ? progress && progress.total > 0
                      ? `${progress.done.toLocaleString()} of ${progress.total.toLocaleString()}`
                      : "Working"
                    : "Waiting"}
            </div>
          </li>
        )
      })}
    </ol>
  )
}

function ReviewQueueRow({
  queue,
  href,
  running,
}: {
  queue: ReviewQueue
  href: string
  running: boolean
}) {
  const Icon = ENTITY_ICONS[queue.entity]
  const title = queueTitle(queue)
  const description = queueDescription(queue)
  const neverRun = queue.kind === "check" && queue.status === "never_run"
  const { open, changed, tiers } = queue.counts
  return (
    <tr className="border-t hover:bg-muted/30 align-top">
      <td className="px-4 py-3 text-muted-foreground">
        <Icon className="h-4 w-4" aria-hidden />
      </td>
      <td className="px-4 py-3 min-w-0">
        {open > 0 ? (
          <Link to={href} className="font-medium text-primary hover:underline block truncate">
            {title}
          </Link>
        ) : (
          <span className="font-medium block truncate">{title}</span>
        )}
        {description ? (
          <p className="text-muted-foreground mt-1 line-clamp-2">{description}</p>
        ) : null}
        {queue.status === "failed" && queue.error_message ? (
          <p className="text-destructive mt-1 text-xs line-clamp-2">{queue.error_message}</p>
        ) : null}
      </td>
      <td className="px-4 py-3 text-right tabular-nums">
        {running ? (
          <Loader2 className="ml-auto h-4 w-4 animate-spin text-muted-foreground" aria-hidden />
        ) : neverRun ? (
          <span className="text-muted-foreground">—</span>
        ) : (
          <span className={open > 0 ? "font-semibold text-orange-600" : "text-muted-foreground"}>
            {open.toLocaleString()}
          </span>
        )}
      </td>
      <td className="px-4 py-3 text-right tabular-nums text-muted-foreground">
        {changed > 0 ? changed.toLocaleString() : "—"}
      </td>
      <td className="px-4 py-3 text-xs text-muted-foreground">
        {tiers.confident + tiers.likely + tiers.needs_review > 0 ? (
          <div className="space-y-0.5">
            {(["confident", "likely", "needs_review"] as const)
              .filter((tier) => tiers[tier] > 0)
              .map((tier) => (
                <div key={tier}>
                  {TIER_LABELS[tier]}: {tiers[tier].toLocaleString()}
                </div>
              ))}
          </div>
        ) : (
          "—"
        )}
      </td>
      <td className="px-4 py-3 text-right">
        <Button type="button" variant="ghost" size="sm" asChild>
          <Link to={href}>Open</Link>
        </Button>
      </td>
    </tr>
  )
}

const STALENESS_STYLES: Record<CleanupCheckStaleness, { dotClass: string; textClass: string }> = {
  fresh: { dotClass: "bg-green-500", textClass: "text-green-700" },
  aging: { dotClass: "bg-yellow-500", textClass: "text-yellow-700" },
  stale: { dotClass: "bg-red-500", textClass: "text-red-700" },
  never: { dotClass: "bg-red-500", textClass: "text-red-700" },
}

function ReviewStalenessIndicator({
  staleness,
  label,
}: {
  staleness: CleanupCheckStaleness
  label: string
}) {
  const { dotClass, textClass } = STALENESS_STYLES[staleness]
  return (
    <div className="flex items-center gap-1.5">
      <span className={`inline-block h-2 w-2 shrink-0 rounded-full ${dotClass}`} aria-hidden />
      <span className={`text-xs ${textClass}`}>{label}</span>
    </div>
  )
}
