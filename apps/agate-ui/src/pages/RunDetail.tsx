import { useState, useEffect, useRef } from 'react'
import { Link, useParams, useNavigate } from 'react-router-dom'
import { useAppMessage } from '@/components/AppMessageProvider'
import { PageBreadcrumbs } from '@/components/PageBreadcrumbs'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import {
  getRunStatus,
  getRunProcessedItemsPage,
  getGraph,
  getProject,
  replayRun,
  cancelRun,
  rerunProcessedItem,
  getRunEstimatedAiCost,
  type Run,
  type Graph,
  type Project,
  type ProcessedItemSummary,
  type RunEstimatedAiCost,
} from '@/lib/api'
import { listMyWorkspaces, type WorkspaceWithProjects } from '@/lib/core-api'
import { formatDate, formatRunTitleDate } from '@/lib/utils'
import { getNodeStepDisplayName } from '@/lib/nodeUtils'
import { formatCurrencySummary } from '@/lib/formatRunEstimatedCost'
import { formatDurationMs } from '@/lib/formatDuration'
import {
  RUN_AGAIN_WARNING_TITLE,
  promptFlowRerun,
  reconciliationPolicyFromGraph,
  runAgainWarningBody,
  rerunWarningBody,
  rerunWarningTitle,
  shouldOfferUpdatedFlow,
} from '@/lib/rerunWarning'
import { buildRerunChoice } from '@/lib/rerunChoice'
import { isBatchFileSource, processedItemSourceLabel } from '@/lib/review/content/sourceDisplay'
import {
  isRunPreparingItems,
  PREPARING_ITEMS_SOURCE_LABEL,
} from '@/lib/runPreparingItems'
import {
  flowChangedSinceRun,
  graphSpecSnapshotJsonFromRun,
  resolveRunGraphSpecForDisplay,
  s3InputSourceForRun,
} from '@/lib/runGraphSpec'
import { mergeRunStatusPoll, runStatusPollFieldsChanged } from '@/lib/runStatusPoll'
import { runEmptyItemsCopy, s3BatchAlreadyProcessedCount } from '@/lib/runEmptyItemsCopy'
import { ArrowLeft, ArrowRight, ArrowUpDown, ChevronDown, ChevronUp, CheckCircle, XCircle, Clock, Loader2, AlertTriangle, FileText, Play, StopCircle, RotateCcw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  type ProcessedItemSortColumn,
  type ProcessedItemSortDirection,
} from '@/lib/processedItemTableSort'

export default function RunDetail() {
  const { showConfirm, showConfirmChoice, showRerunChoice, showError } = useAppMessage()
  const { runId } = useParams<{ runId: string }>()
  const navigate = useNavigate()
  const [run, setRun] = useState<Run | null>(null)
  const [graph, setGraph] = useState<Graph | null>(null)
  const [project, setProject] = useState<Project | null>(null)
  const [projectWorkspace, setProjectWorkspace] = useState<WorkspaceWithProjects | null>(null)
  const [loading, setLoading] = useState(true)
  const [itemsLoading, setItemsLoading] = useState(false)
  const [processedItems, setProcessedItems] = useState<ProcessedItemSummary[]>([])
  const [processedItemsTotal, setProcessedItemsTotal] = useState(0)
  const [runningAgain, setRunningAgain] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [currentPage, setCurrentPage] = useState(1)
  const itemsPerPage = 100
  const [selectedItems, setSelectedItems] = useState<Set<number>>(new Set())
  const [rerunningItems, setRerunningItems] = useState<Set<number>>(new Set())
  const [aiCost, setAiCost] = useState<RunEstimatedAiCost | null>(null)
  const [sortColumn, setSortColumn] = useState<ProcessedItemSortColumn>('id')
  const [sortDirection, setSortDirection] = useState<ProcessedItemSortDirection>('asc')
  const [statusFilter, setStatusFilter] = useState<ProcessedItemSummary['status'] | ''>('')
  const processedItemsRef = useRef(processedItems)
  processedItemsRef.current = processedItems
  const latestRunIdRef = useRef(runId)
  latestRunIdRef.current = runId
  const runRef = useRef(run)
  runRef.current = run
  const graphRef = useRef(graph)
  graphRef.current = graph
  const costRequestRunId = useRef<string | null>(null)

  useEffect(() => {
    if (runId) {
      setAiCost(null)
      loadRunData()
      setCurrentPage(1) // Reset to first page when run changes
      setSelectedItems(new Set()) // Clear selection when run changes
      setSortColumn('id')
      setSortDirection('asc')
      setStatusFilter('')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- loadRunData only reads runId
  }, [runId])

  // Auto-refresh for flows with pending or running status (but only update if data changed)
  useEffect(() => {
    if (run && (run.status === 'pending' || run.status === 'running')) {
      // Add random jitter to prevent thundering herd
      const baseInterval = 5000 // 5 seconds base interval
      const jitter = Math.random() * 1000 // Random 0-1 second jitter
      const pollInterval = baseInterval + jitter

      const interval = setInterval(async () => {
        if (!runId) return
        // Skip work while the tab is hidden; resume on the next visible tick.
        if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
          return
        }

        try {
          // Poll without the pinned flow snapshot; keep the copy from initial load.
          const polled = await getRunStatus(runId, { includeGraphSpecSnapshot: false })
          const mergedRun = mergeRunStatusPoll(runRef.current, polled)
          const currentGraph = graphRef.current
          const [graphData] = await Promise.all([
            currentGraph && currentGraph.id === mergedRun.graph_id
              ? Promise.resolve(currentGraph)
              : getGraph(mergedRun.graph_id),
            loadProcessedItemsPage({
              page: currentPage,
              sortColumn,
              sortDirection,
              status: statusFilter || undefined,
              background: true,
            }),
          ])
          if (latestRunIdRef.current !== runId) return

          if (runStatusPollFieldsChanged(runRef.current, mergedRun)) {
            setRun(mergedRun)
          }
          // Same object when graph_id is unchanged — avoid stringifying the live flow.
          if (graphData !== graphRef.current) {
            setGraph(graphData)
          }
        } catch (error) {
          console.error('Failed to refresh run:', error)
        }
      }, pollInterval)
      return () => clearInterval(interval)
    }
    // Return empty cleanup function if no interval was created
    return () => {}
    // Restarting on every run or graph change would reset the timer each poll; ticks read refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [run?.status, runId, currentPage, sortColumn, sortDirection, statusFilter]) // Poll compact status and current page while active.

  useEffect(() => {
    if (!runId || !run || loading) return
    void loadProcessedItemsPage()
    // loadRunData fetches the first page, so this must not rerun when run or loading change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, currentPage, sortColumn, sortDirection, statusFilter])

  useEffect(() => {
    if (project?.workspace_id == null) {
      setProjectWorkspace(null)
      return
    }
    let cancelled = false
    ;(async () => {
      try {
        const rows = await listMyWorkspaces()
        if (cancelled) return
        setProjectWorkspace(rows.find((row) => row.id === project.workspace_id) ?? null)
      } catch {
        if (!cancelled) setProjectWorkspace(null)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [project?.workspace_id])

  async function loadProcessedItemsPage(options?: {
    page?: number
    sortColumn?: ProcessedItemSortColumn
    sortDirection?: ProcessedItemSortDirection
    status?: ProcessedItemSummary['status']
    background?: boolean
  }) {
    if (!runId) return

    const page = options?.page ?? currentPage
    const pageSortColumn = options?.sortColumn ?? sortColumn
    const pageSortDirection = options?.sortDirection ?? sortDirection
    const offset = (page - 1) * itemsPerPage
    const showLoadingState =
      !options?.background && processedItemsRef.current.length === 0
    if (showLoadingState) {
      setItemsLoading(true)
    }
    try {
      const pageData = await getRunProcessedItemsPage(runId, {
        limit: itemsPerPage,
        offset,
        sort: pageSortColumn,
        direction: pageSortDirection,
        status: options?.status ?? (statusFilter || undefined),
      })
      if (latestRunIdRef.current !== runId) return
      setProcessedItems((previous) =>
        processedItemsPageEqual(previous, pageData.items) ? previous : pageData.items,
      )
      setProcessedItemsTotal((previous) =>
        previous === pageData.total ? previous : pageData.total,
      )
    } finally {
      if (showLoadingState) {
        setItemsLoading(false)
      }
    }
  }

  async function loadEstimatedAiCost(forRunId: string) {
    costRequestRunId.current = forRunId
    try {
      const cost = await getRunEstimatedAiCost(forRunId)
      if (costRequestRunId.current !== forRunId) return
      setAiCost(cost)
    } catch {
      if (costRequestRunId.current === forRunId) setAiCost(null)
    }
  }

  async function loadRunData() {
    if (!runId) return
    const isSuperseded = () => latestRunIdRef.current !== runId

    try {
      setLoading(true)
      const runData = await getRunStatus(runId)
      const [graphData, projectData] = await Promise.all([
        getGraph(runData.graph_id),
        getProject(runData.project_id).catch(() => null),
        loadProcessedItemsPage({ page: 1 }),
      ])
      if (isSuperseded()) return
      setRun(runData)
      setGraph(graphData)
      setProject(projectData)
      void loadEstimatedAiCost(runId)
    } catch (error) {
      if (isSuperseded()) return
      console.error('Failed to load run data:', error)
    } finally {
      if (!isSuperseded()) setLoading(false)
    }
  }

  async function handleRunAgain() {
    if (!run || !graph || !runId) return

    const snapshotJson = graphSpecSnapshotJsonFromRun(run)
    const { spec: runTimeSpec } = resolveRunGraphSpecForDisplay(snapshotJson, graph?.spec)
    const originalPolicy = reconciliationPolicyFromGraph({ spec: runTimeSpec ?? undefined })
    const updatedPolicy = reconciliationPolicyFromGraph(graph)
    const flowChanged = flowChangedSinceRun(
      snapshotJson,
      graph.spec ? JSON.stringify(graph.spec) : null,
      run.flow_changed_since_run,
    )
    const offerUpdatedFlow = shouldOfferUpdatedFlow(flowChanged)
    const decision = await promptFlowRerun({
      flowChanged,
      title: RUN_AGAIN_WARNING_TITLE,
      unchangedConfirmLabel: 'Replay run',
      description: runAgainWarningBody({
        flowName: graph.name,
        policy: originalPolicy,
        offerUpdatedFlow,
      }),
      originalPolicy,
      updatedPolicy,
      showConfirm,
      showConfirmChoice,
      showRerunChoice,
      rerunChoice: buildRerunChoice({
        title: RUN_AGAIN_WARNING_TITLE,
        scope: { kind: 'replay_run' },
        flowName: graph.name,
        runStartedAt: run.created_at,
        originalSpec: runTimeSpec,
        currentSpec: graph.spec,
        originalPolicy,
        updatedPolicy,
      }),
    })
    if (!decision) return

    try {
      setRunningAgain(true)
      const newRun = await replayRun(runId, { useCurrentFlow: decision === 'updated' })
      navigate(`/runs/${newRun.id}`)
    } catch (error) {
      console.error('Failed to replay run:', error)
      showError('Failed to replay run. Please try again.')
    } finally {
      setRunningAgain(false)
    }
  }

  async function handleCancelRun() {
    if (!run || !runId) return

    const ok = await showConfirm(
      'Are you sure you want to cancel this run? This will stop all pending and running items.',
      {
        title: 'Stop run',
        confirmLabel: 'Stop run',
        destructive: true,
      },
    )
    if (!ok) return

    try {
      setCancelling(true)
      await cancelRun(runId)
      await loadRunData() // Refresh the run data
    } catch (error) {
      console.error('Failed to cancel run:', error)
      showError('Failed to cancel run. Please try again.')
    } finally {
      setCancelling(false)
    }
  }

  function handleSortColumn(column: ProcessedItemSortColumn) {
    setCurrentPage(1)
    if (sortColumn === column) {
      setSortDirection((direction) => (direction === 'asc' ? 'desc' : 'asc'))
      return
    }
    setSortColumn(column)
    setSortDirection('asc')
  }

  function handleSelectItem(itemId: number, checked: boolean) {
    setSelectedItems(prev => {
      const next = new Set(prev)
      if (checked) {
        next.add(itemId)
      } else {
        next.delete(itemId)
      }
      return next
    })
  }

  function handleSelectAll() {
    const pageItemIds = processedItems
      .filter((item) => item.status !== 'pending' && item.status !== 'running' && item.status !== 'skipped')
      .map(item => item.id)
    setSelectedItems(prev => new Set([...prev, ...pageItemIds]))
  }

  function handleDeselectAll() {
    setSelectedItems(new Set())
  }

  function handleSelectFailed() {
    const failedItemIds = new Set(
      processedItems
        .filter(item => item.status === 'failed' || item.status === 'timed_out')
        .map(item => item.id)
    )
    setSelectedItems(prev => new Set([...prev, ...failedItemIds]))
  }

  async function handleBulkRerun() {
    if (!runId || selectedItems.size === 0) return

    const count = selectedItems.size
    const snapshotJson = run ? graphSpecSnapshotJsonFromRun(run) : null
    const { spec: runTimeSpec } = resolveRunGraphSpecForDisplay(snapshotJson, graph?.spec)
    const originalPolicy = reconciliationPolicyFromGraph({ spec: runTimeSpec ?? undefined })
    const updatedPolicy = reconciliationPolicyFromGraph(graph)
    const flowChanged = flowChangedSinceRun(
      snapshotJson,
      graph?.spec ? JSON.stringify(graph.spec) : null,
      run?.flow_changed_since_run,
    )
    const offerUpdatedFlow = shouldOfferUpdatedFlow(flowChanged)
    const decision = await promptFlowRerun({
      flowChanged,
      title: rerunWarningTitle(count),
      unchangedConfirmLabel: count === 1 ? 'Rerun' : `Rerun ${count} items`,
      description: rerunWarningBody(count, {
        flowName: graph?.name,
        policy: originalPolicy,
        offerUpdatedFlow,
      }),
      originalPolicy,
      updatedPolicy,
      showConfirm,
      showConfirmChoice,
      showRerunChoice,
      rerunChoice: buildRerunChoice({
        title: rerunWarningTitle(count),
        scope: { kind: 'items', count },
        flowName: graph?.name,
        runStartedAt: run?.created_at,
        originalSpec: runTimeSpec,
        currentSpec: graph?.spec,
        originalPolicy,
        updatedPolicy,
      }),
    })
    if (!decision) return

    const itemIds = Array.from(selectedItems)
    setRerunningItems(new Set(itemIds))

    try {
      // Rerun all selected items in parallel
      await Promise.all(
        itemIds.map(itemId =>
          rerunProcessedItem(runId, itemId, { useCurrentFlow: decision === 'updated' }),
        ),
      )
      
      // Clear selection and refresh data
      setSelectedItems(new Set())
      await loadRunData()
    } catch (error) {
      console.error('Failed to rerun items:', error)
      showError('Failed to rerun some items. Please check the console for details.')
    } finally {
      setRerunningItems(new Set())
    }
  }

  const getStatusColor = (status: string) => {
    switch (status) {
      case 'running':
        return 'bg-yellow-100 text-yellow-800 border-yellow-200'
      case 'succeeded':
        return 'bg-green-100 text-green-800 border-green-200'
      case 'failed':
        return 'bg-red-100 text-red-800 border-red-200'
      case 'timed_out':
        return 'bg-orange-100 text-orange-800 border-orange-200'
      case 'skipped':
        return 'bg-slate-100 text-slate-700 border-slate-200'
      case 'needs_attention':
        return 'bg-amber-100 text-amber-900 border-amber-200'
      default:
        return 'bg-gray-100 text-gray-800 border-gray-200'
    }
  }

  const getStatusIcon = (status: string) => {
    switch (status) {
      case 'running':
        return <Loader2 className="h-4 w-4 animate-spin" />
      case 'succeeded':
        return <CheckCircle className="h-4 w-4" />
      case 'failed':
        return <XCircle className="h-4 w-4" />
      case 'timed_out':
        return <AlertTriangle className="h-4 w-4" />
      case 'skipped':
        return <AlertTriangle className="h-4 w-4" />
      case 'needs_attention':
        return <AlertTriangle className="h-4 w-4" />
      default:
        return <Clock className="h-4 w-4" />
    }
  }

  const summarizePreviewText = (value: unknown, maxWords = 6): string | null => {
    if (typeof value !== 'string') return null
    const normalized = value.replace(/\s+/g, ' ').trim()
    if (!normalized) return null
    const words = normalized.split(' ')
    if (words.length <= maxWords) return normalized
    return `${words.slice(0, maxWords).join(' ')}…`
  }

  const syntheticInputPreview = (() => {
    const nodes = graph?.spec?.nodes ?? []
    for (const node of nodes) {
      if (node.type !== 'TextInput' && node.type !== 'JSONInput') continue
      const params =
        node.params && typeof node.params === 'object'
          ? (node.params as Record<string, unknown>)
          : {}
      for (const key of ['text', 'body', 'content', 'article_text', 'input_text', 'headline', 'title']) {
        const preview = summarizePreviewText(params[key])
        if (preview) return preview
      }
    }
    return null
  })()

  const snapshotJson = run ? graphSpecSnapshotJsonFromRun(run) : null
  const { source: s3InputSource, usedSnapshot: s3FromRunSnapshot } = s3InputSourceForRun(
    snapshotJson,
    graph?.spec,
  )
  const flowChangedSinceRunStart =
    run &&
    flowChangedSinceRun(snapshotJson, graph?.spec ? JSON.stringify(graph.spec) : null, run.flow_changed_since_run)

  if (loading) {
    return (
      <div className="flex items-center justify-center py-12">
        <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
      </div>
    )
  }

  if (!run) {
    return (
      <div className="flex items-center justify-center py-12">
        <div className="text-center">
          <AlertTriangle className="h-12 w-12 text-muted-foreground mx-auto mb-4" />
          <h2 className="text-xl font-semibold mb-2">Run Not Found</h2>
          <p className="text-muted-foreground mb-4">
            The run you're looking for doesn't exist or has been deleted.
          </p>
          <Button onClick={() => navigate('/')}>
            <ArrowLeft className="mr-2 h-4 w-4" />
            Back to Home
          </Button>
        </div>
      </div>
    )
  }

  const shortRunId = run.id.split('-')[0]
  const flowName = graph?.name || `Flow ${run.graph_id}`

  const hasRunningItems = run.pending_items > 0 || run.running_items > 0

  // Check if the flow has an APIInput node (API-triggered flows)
  const hasAPIInput = graph?.spec?.nodes?.some((node: any) => node.type === 'APIInput') || false

  // Pagination calculations
  const syntheticRunItems: ProcessedItemSummary[] =
    processedItems.length === 0 && processedItemsTotal === 0 && run.total_items === 1
      ? [
          {
            id: 1,
            run_id: run.id,
            synthetic: true,
            source_file: null,
            input_preview: syntheticInputPreview,
            status:
              run.status === 'pending'
                ? 'pending'
                : run.status === 'running'
                  ? 'running'
                  : run.status === 'completed'
                    ? 'succeeded'
                    : 'failed',
            error: null,
            created_at: run.created_at,
            updated_at: run.updated_at,
            started_at: null,
            duration_ms: null,
            output_s3_bucket: null,
            output_s3_key: null,
            input_article_id: null,
            input_headline: null,
            current_node_types: null,
            is_array_splitter_item: false,
            estimated_ai_cost: run.estimated_ai_cost_total ?? 0,
            estimated_ai_cost_incomplete: run.estimated_ai_cost_total_incomplete,
            estimated_ai_cost_currency: 'USD',
          },
        ]
      : []
  const displayedItems = processedItems.length > 0 ? processedItems : syntheticRunItems
  const totalItems = processedItemsTotal || run.total_items || displayedItems.length
  const totalPages = Math.ceil(totalItems / itemsPerPage)
  const startIndex = (currentPage - 1) * itemsPerPage
  const endIndex = startIndex + displayedItems.length
  const paginatedItems = displayedItems
  const preparingItems = isRunPreparingItems(run)
  const alreadyProcessedCount = s3BatchAlreadyProcessedCount(run.s3_batch)
  const emptyItemsCopy = runEmptyItemsCopy(run)

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
        <div className="min-w-0 space-y-3">
          <PageBreadcrumbs
            items={[
              { label: 'Workspaces', to: '/' },
              ...(projectWorkspace
                ? [
                    {
                      label: projectWorkspace.name,
                      to: `/workspace/${encodeURIComponent(projectWorkspace.slug)}`,
                    },
                  ]
                : []),
              ...(project
                ? [
                    {
                      label: project.name,
                      to: `/project/${encodeURIComponent(project.slug)}`,
                    },
                  ]
                : []),
              { label: 'Run' },
            ]}
          />
          <div className="min-w-0">
            <h1 className="text-2xl font-bold leading-tight sm:text-3xl">
              Run • {formatRunTitleDate(run.created_at)}
            </h1>
            <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
              Flow:{' '}
              <Link
                to={`/flow/${encodeURIComponent(run.graph_id)}`}
                className="font-medium text-primary hover:underline"
              >
                {flowName}
              </Link>
              {flowChangedSinceRunStart ? (
                <span className="inline-flex items-center rounded border border-amber-200 bg-amber-50 px-2 py-0.5 text-xs text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/40 dark:text-amber-100">
                  Flow changed since this run
                </span>
              ) : null}
            </p>
            {s3InputSource ? (
              <p className="mt-1 text-sm text-muted-foreground">
                S3 source{s3FromRunSnapshot ? ' at run time' : ''}:{' '}
                <span className="font-mono text-xs" title={s3InputSource.uri}>
                  {s3InputSource.uri}
                </span>
              </p>
            ) : null}
            <p className="mt-1 text-xs text-muted-foreground">
              Run ID {shortRunId}
            </p>
          </div>
        </div>
        <div className="flex w-full flex-wrap items-center gap-2 lg:w-auto lg:justify-end">
          {(run.status === 'pending' || run.status === 'running') && (
            <Button 
              onClick={handleCancelRun} 
              disabled={cancelling}
              variant="destructive"
              className="flex items-center gap-2"
            >
              {cancelling ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <StopCircle className="h-4 w-4" />
              )}
              {cancelling ? 'Cancelling...' : 'Stop Run'}
            </Button>
          )}
          {hasAPIInput ? (
            <div 
              title="API-triggered flows cannot be replayed manually. Use the API endpoint to trigger a new run."
              className="inline-block"
            >
              <Button 
                onClick={handleRunAgain} 
                disabled={true}
                className="flex items-center gap-2"
              >
                <Play className="h-4 w-4" />
                Replay run
              </Button>
            </div>
          ) : (
            <Button 
              onClick={handleRunAgain} 
              disabled={runningAgain || run.status === 'running' || run.status === 'pending'}
              className="flex items-center gap-2"
            >
              {runningAgain ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Play className="h-4 w-4" />
              )}
              {runningAgain ? 'Replaying...' : 'Replay run'}
            </Button>
          )}
        </div>
      </div>

      {/* Run Summary */}
      <Card>
        <CardHeader>
          <CardTitle>Run Summary</CardTitle>
          <CardDescription>
            Created {formatDate(run.created_at)}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
            <div className="text-center p-4 bg-muted rounded-lg">
              <div className="text-2xl font-bold">{run.total_items}</div>
              <div className="text-xs text-muted-foreground mt-1">Total Items</div>
            </div>
            {run.pending_items > 0 && (
              <div className="text-center p-4 bg-gray-50 rounded-lg">
                <div className="text-2xl font-bold text-gray-600">{run.pending_items}</div>
                <div className="text-xs text-muted-foreground mt-1">Pending</div>
              </div>
            )}
            {run.running_items > 0 && (
              <div className="text-center p-4 bg-yellow-50 rounded-lg">
                <div className="text-2xl font-bold text-yellow-600">{run.running_items}</div>
                <div className="text-xs text-muted-foreground mt-1">Running</div>
              </div>
            )}
            <div className="text-center p-4 bg-green-50 rounded-lg">
              <div className="text-2xl font-bold text-green-600">{run.succeeded_items}</div>
              <div className="text-xs text-muted-foreground mt-1">Succeeded</div>
            </div>
            {alreadyProcessedCount > 0 && (
              <div className="text-center p-4 bg-slate-50 rounded-lg">
                <div className="text-2xl font-bold text-slate-700">{alreadyProcessedCount}</div>
                <div className="text-xs text-muted-foreground mt-1">Already processed</div>
              </div>
            )}
            {run.failed_items > 0 && (
              <div className="text-center p-4 bg-red-50 rounded-lg">
                <div className="text-2xl font-bold text-red-600">{run.failed_items}</div>
                <div className="text-xs text-muted-foreground mt-1">Failed</div>
              </div>
            )}
            {run.needs_attention_items > 0 && (
              <div className="text-center p-4 bg-amber-50 rounded-lg">
                <div className="text-2xl font-bold text-amber-700">{run.needs_attention_items}</div>
                <div className="text-xs text-muted-foreground mt-1">Needs attention</div>
              </div>
            )}
          </div>
        </CardContent>
      </Card>

      {aiCost && (aiCost.attempt_count > 0 || aiCost.geocoder_degraded) ? (
        <Card>
          <CardHeader>
            <CardTitle>Estimated AI usage cost</CardTitle>
            <CardDescription>
              Based on tracked model calls for this run (totals are approximate).
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {aiCost.attempt_count > 0 ? (
              <div className="text-2xl font-semibold">
                {formatCurrencySummary(Number(aiCost.estimated_total), aiCost.currency || 'USD')}
              </div>
            ) : null}
            {aiCost.incomplete_estimate ? (
              <p className="text-sm text-amber-700 dark:text-amber-400">
                Some usage data was missing, so this total may be incomplete.
              </p>
            ) : null}
            {aiCost.geocoder_degraded ? (
              <div className="text-sm text-amber-700 dark:text-amber-400 space-y-1">
                <p>
                  Location lookup had trouble with a configured provider during this run.
                  Results may have used a backup source.
                </p>
                {aiCost.geocoder_provider_health?.length ? (
                  <ul className="list-disc pl-5 space-y-1">
                    {aiCost.geocoder_provider_health.map((row) => {
                      const parts: string[] = []
                      if (row.auth_error > 0) {
                        parts.push(
                          `${row.auth_error} sign-in ${row.auth_error === 1 ? 'failure' : 'failures'}`,
                        )
                      }
                      if (row.rate_limit > 0) {
                        parts.push(
                          `${row.rate_limit} rate-limit ${row.rate_limit === 1 ? 'hit' : 'hits'}`,
                        )
                      }
                      if (row.http_error > 0) {
                        parts.push(
                          `${row.http_error} other ${row.http_error === 1 ? 'error' : 'errors'}`,
                        )
                      }
                      if (!parts.length) return null
                      const label =
                        row.provider === 'pelias'
                          ? 'Primary address search'
                          : row.provider === 'geocodio'
                            ? 'Backup address search'
                            : row.provider === 'overpass'
                              ? 'Map data lookup'
                              : 'Location lookup'
                      return (
                        <li key={row.provider}>
                          {label}: {parts.join(', ')}
                        </li>
                      )
                    })}
                  </ul>
                ) : null}
              </div>
            ) : null}
            {aiCost.node_breakdown?.length ? (
              <div className="text-sm text-muted-foreground">
                <div className="font-medium text-foreground mb-1">By step</div>
                <ul className="list-disc pl-5 space-y-1">
                  {aiCost.node_breakdown.map((row) => (
                    <li key={String(row.node_id)}>
                      {getNodeStepDisplayName(graph?.spec?.nodes, row.node_id, {
                        nodeType: row.node_type,
                      })}
                      {': '}
                      {formatCurrencySummary(Number(row.estimated_total), aiCost.currency || 'USD')}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </CardContent>
        </Card>
      ) : null}

      {/* Processed Items Table */}
      {totalItems > 0 && (
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between">
              <div>
                <CardTitle>Processed Items</CardTitle>
              </div>
              <div className="flex items-center gap-2">
                {selectedItems.size > 0 && (
                  <>
                    <span className="text-sm text-muted-foreground">
                      {selectedItems.size} selected
                    </span>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={handleDeselectAll}
                    >
                      Clear Selection
                    </Button>
                    <Button
                      variant="default"
                      size="sm"
                      onClick={handleBulkRerun}
                      disabled={rerunningItems.size > 0}
                    >
                      {rerunningItems.size > 0 ? (
                        <>
                          <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                          Rerunning...
                        </>
                      ) : (
                        <>
                          <RotateCcw className="mr-2 h-4 w-4" />
                          Rerun Selected ({selectedItems.size})
                        </>
                      )}
                    </Button>
                  </>
                )}
                <Button
                  variant="outline"
                  size="sm"
                  onClick={handleSelectFailed}
                  disabled={run.failed_items === 0 || processedItems.length === 0}
                >
                  Select failed on page
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={handleSelectAll}
                  disabled={processedItems.length === 0}
                >
                  Select page
                </Button>
                <select
                  aria-label="Filter stories by status"
                  className="h-9 rounded-md border border-input bg-transparent px-3 text-sm"
                  value={statusFilter}
                  onChange={(event) => {
                    const next = event.target.value as ProcessedItemSummary['status'] | ''
                    setStatusFilter(next)
                    setCurrentPage(1)
                    setSelectedItems(new Set())
                  }}
                >
                  <option value="">All statuses</option>
                  <option value="needs_attention">Needs attention</option>
                  <option value="succeeded">Succeeded</option>
                  <option value="failed">Failed</option>
                  <option value="running">Running</option>
                  <option value="pending">Pending</option>
                  <option value="skipped">Skipped</option>
                </select>
              </div>
            </div>
          </CardHeader>
          <CardContent>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-[50px]">
                    <Checkbox
                      checked={paginatedItems.length > 0 && paginatedItems.every(item => selectedItems.has(item.id))}
                      onCheckedChange={(checked) => {
                        const pageItemIds = paginatedItems.map(item => item.id)
                        if (checked) {
                          setSelectedItems(prev => new Set([...prev, ...pageItemIds]))
                        } else {
                          setSelectedItems(prev => {
                            const next = new Set(prev)
                            pageItemIds.forEach(id => next.delete(id))
                            return next
                          })
                        }
                      }}
                    />
                  </TableHead>
                  <TableHead className="w-[80px]">
                    <SortableTableHeadButton
                      label="ID"
                      column="id"
                      activeColumn={sortColumn}
                      direction={sortDirection}
                      onSort={handleSortColumn}
                    />
                  </TableHead>
                  <TableHead className="w-[250px]">
                    <SortableTableHeadButton
                      label="Source"
                      column="source"
                      activeColumn={sortColumn}
                      direction={sortDirection}
                      onSort={handleSortColumn}
                    />
                  </TableHead>
                  <TableHead className="w-[120px]">
                    <SortableTableHeadButton
                      label="Status"
                      column="status"
                      activeColumn={sortColumn}
                      direction={sortDirection}
                      onSort={handleSortColumn}
                    />
                  </TableHead>
                  <TableHead className="w-[110px] text-right">
                    <SortableTableHeadButton
                      label="Processing"
                      column="duration"
                      activeColumn={sortColumn}
                      direction={sortDirection}
                      onSort={handleSortColumn}
                      align="right"
                    />
                  </TableHead>
                  <TableHead className="w-[130px] text-right">
                    <SortableTableHeadButton
                      label="Est. cost"
                      column="estimated_cost"
                      activeColumn={sortColumn}
                      direction={sortDirection}
                      onSort={handleSortColumn}
                      align="right"
                    />
                  </TableHead>
                  <TableHead className="w-[180px]">
                    <SortableTableHeadButton
                      label="Created"
                      column="created_at"
                      activeColumn={sortColumn}
                      direction={sortDirection}
                      onSort={handleSortColumn}
                    />
                  </TableHead>
                  <TableHead className="w-[100px]">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {itemsLoading && paginatedItems.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={8} className="py-8 text-center text-sm text-muted-foreground">
                      Loading items…
                    </TableCell>
                  </TableRow>
                ) : paginatedItems.map((item) => (
                  <TableRow 
                    key={item.id}
                    className={`cursor-pointer hover:bg-muted/[0.07] ${selectedItems.has(item.id) ? 'bg-muted' : ''}`}
                    onClick={() => navigate(`/runs/${runId}/items/${item.id}`)}
                  >
                    <TableCell onClick={(e) => e.stopPropagation()}>
                      <Checkbox
                        checked={selectedItems.has(item.id)}
                        onCheckedChange={(checked) => handleSelectItem(item.id, checked as boolean)}
                        disabled={
                          item.status === 'pending' ||
                          item.status === 'running' ||
                          item.status === 'skipped'
                        }
                      />
                    </TableCell>
                    <TableCell className="font-mono text-xs">#{item.id}</TableCell>
                    <TableCell className="text-sm max-w-[250px]">
                      {isBatchFileSource(item.source_file) ? (
                        <div className="flex items-center gap-2 max-w-full">
                          <FileText className="h-4 w-4 text-muted-foreground flex-shrink-0" />
                          <span className="font-mono text-xs truncate" title={item.source_file!}>
                            {processedItemSourceLabel(item)}
                          </span>
                        </div>
                      ) : item.input_article_id ? (
                        <div className="flex flex-col gap-1 max-w-full">
                          <div className="flex items-center gap-2">
                            <FileText className="h-4 w-4 text-muted-foreground flex-shrink-0" />
                            <span className="text-xs font-medium">DB Input</span>
                          </div>
                          {item.input_headline && (
                            <span className="text-xs text-muted-foreground truncate" title={item.input_headline}>
                              {item.input_headline.length > 40 ? `${item.input_headline.substring(0, 40)}...` : item.input_headline}
                            </span>
                          )}
                          <span className="text-xs font-mono text-muted-foreground">
                            Article ID: {item.input_article_id}
                          </span>
                        </div>
                      ) : (
                        <div className="flex flex-col gap-1 max-w-full">
                          {(() => {
                            const preview =
                              processedItemSourceLabel(item) ||
                              (item.synthetic ? syntheticInputPreview : null)
                            return (
                              <span
                                className={`text-xs font-medium leading-snug ${
                                  preview ? 'text-foreground' : 'text-muted-foreground'
                                }`}
                                title={preview ?? undefined}
                              >
                                {preview ||
                                  (preparingItems
                                    ? PREPARING_ITEMS_SOURCE_LABEL
                                    : item.is_array_splitter_item
                                      ? 'Array input'
                                      : 'Manual input')}
                              </span>
                            )
                          })()}
                          {item.input_headline && (
                            <span className="text-xs text-muted-foreground truncate" title={item.input_headline}>
                              {item.input_headline.length > 40 ? `${item.input_headline.substring(0, 40)}...` : item.input_headline}
                            </span>
                          )}
                        </div>
                      )}
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-col gap-1">
                        <Badge variant="outline" className={`${getStatusColor(item.status)} w-fit`}>
                          {getStatusIcon(item.status)}
                          <span className="ml-1">
                            {item.status === 'needs_attention'
                              ? 'Needs attention'
                              : item.status === 'timed_out'
                                ? 'Timed out'
                                : item.status.charAt(0).toUpperCase() + item.status.slice(1)}
                          </span>
                        </Badge>
                        {item.status === 'running' && item.current_node_types && item.current_node_types.length > 0 && (
                          <span className="text-xs text-muted-foreground">
                            Executing: {item.current_node_types.join(', ')}
                          </span>
                        )}
                      </div>
                    </TableCell>
                    <TableCell className="text-sm text-right tabular-nums">
                      {item.status === 'running'
                        ? 'Running…'
                        : item.duration_ms != null
                          ? formatDurationMs(item.duration_ms)
                          : '—'}
                    </TableCell>
                    <TableCell className="text-sm text-right tabular-nums">
                      <span className="inline-flex items-center justify-end gap-1">
                        {(item.estimated_ai_cost !== undefined && item.estimated_ai_cost !== null) ||
                        item.estimated_ai_cost_incomplete ? (
                          <>
                            {formatCurrencySummary(
                              Number(item.estimated_ai_cost ?? 0),
                              item.estimated_ai_cost_currency || 'USD',
                            )}
                            {item.estimated_ai_cost_incomplete ? (
                              <span
                                className="text-amber-700 dark:text-amber-400"
                                title="Some usage or pricing data was missing"
                              >
                                *
                              </span>
                            ) : null}
                          </>
                        ) : (
                          <span className="text-muted-foreground">—</span>
                        )}
                      </span>
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {formatDate(item.created_at)}
                    </TableCell>
                    <TableCell>
                      <div className="flex justify-end">
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={(e) => {
                            e.stopPropagation()
                            navigate(`/runs/${runId}/items/${item.id}`)
                          }}
                        >
                          View
                          <ArrowRight className="ml-2 h-4 w-4" />
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            
            {/* Pagination Controls */}
            {totalPages > 1 && (
              <div className="flex items-center justify-between pt-4 border-t">
                <div className="text-sm text-muted-foreground">
                  Showing {startIndex + 1}-{Math.min(endIndex, totalItems)} of {totalItems} items
                </div>
                <div className="flex items-center gap-2">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setCurrentPage(p => Math.max(1, p - 1))}
                    disabled={currentPage === 1}
                  >
                    Previous
                  </Button>
                  <div className="text-sm">
                    Page {currentPage} of {totalPages}
                  </div>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setCurrentPage(p => Math.min(totalPages, p + 1))}
                    disabled={currentPage === totalPages}
                  >
                    Next
                  </Button>
                </div>
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {/* No Items Message */}
      {run.total_items === 0 && !preparingItems && (
        <Card>
          <CardContent className="py-12">
            <div className="text-center">
              <AlertTriangle className="h-12 w-12 text-muted-foreground mx-auto mb-4" />
              <h3 className="text-lg font-semibold mb-2">{emptyItemsCopy.title}</h3>
              <p className="text-muted-foreground max-w-xl mx-auto">
                {emptyItemsCopy.description}
              </p>
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  )
}

function processedItemsPageEqual(
  left: ProcessedItemSummary[],
  right: ProcessedItemSummary[],
): boolean {
  if (left.length !== right.length) return false
  for (let index = 0; index < left.length; index += 1) {
    const previous = left[index]
    const next = right[index]
    if (
      previous.id !== next.id ||
      previous.status !== next.status ||
      previous.updated_at !== next.updated_at ||
      previous.duration_ms !== next.duration_ms ||
      previous.estimated_ai_cost !== next.estimated_ai_cost ||
      previous.estimated_ai_cost_incomplete !== next.estimated_ai_cost_incomplete ||
      previous.input_headline !== next.input_headline ||
      previous.source_file !== next.source_file ||
      JSON.stringify(previous.current_node_types) !== JSON.stringify(next.current_node_types)
    ) {
      return false
    }
  }
  return true
}

type SortableTableHeadButtonProps = {
  label: string
  column: ProcessedItemSortColumn
  activeColumn: ProcessedItemSortColumn
  direction: ProcessedItemSortDirection
  onSort: (column: ProcessedItemSortColumn) => void
  align?: 'left' | 'right'
}

function SortableTableHeadButton({
  label,
  column,
  activeColumn,
  direction,
  onSort,
  align = 'left',
}: SortableTableHeadButtonProps) {
  const active = activeColumn === column
  return (
    <button
      type="button"
      className={`inline-flex items-center gap-1 font-medium hover:text-foreground ${
        align === 'right' ? 'ml-auto' : ''
      } ${active ? 'text-foreground' : 'text-muted-foreground'}`}
      onClick={() => onSort(column)}
    >
      {label}
      {active ? (
        direction === 'asc' ? (
          <ChevronUp className="h-4 w-4" aria-hidden />
        ) : (
          <ChevronDown className="h-4 w-4" aria-hidden />
        )
      ) : (
        <ArrowUpDown className="h-3.5 w-3.5 opacity-50" aria-hidden />
      )}
    </button>
  )
}
