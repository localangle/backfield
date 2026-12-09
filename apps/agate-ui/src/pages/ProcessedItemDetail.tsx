import { useState, useEffect, useCallback, useRef, useMemo } from 'react'
import { Link, useParams, useNavigate, useSearchParams, useLocation } from 'react-router-dom'
import { useAppMessage } from '@/components/AppMessageProvider'
import { PageBreadcrumbs } from '@/components/PageBreadcrumbs'
import { ProcessedItemInformationCard } from '@/components/ProcessedItemInformationCard'
import { ProcessedItemVerificationSection } from '@/components/ProcessedItemVerificationSection'
import { ProcessedItemPeopleVerificationSection } from '@/components/ProcessedItemPeopleVerificationSection'
import { ProcessedItemMetaVerificationSection } from '@/components/ProcessedItemMetaVerificationSection'
import { ProcessedItemOrganizationsVerificationSection } from '@/components/ProcessedItemOrganizationsVerificationSection'
import ProcessedItemImagesSection from '@/components/ProcessedItemImagesSection'
import { ProcessedItemCustomRecordsSection } from '@/components/ProcessedItemCustomRecordsSection'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { getRun, getGraph, getProcessedItem, getProject, rerunProcessedItem, syncProcessedItemS3Output, type Run, type Graph, type ProcessedItem, type Project } from '@/lib/api'
import { s3OutputUploadsFromItemOutput, s3ObjectPublicHttpsUrl } from '@/lib/review/content/s3OutputSync'
import { listMyWorkspaces, type WorkspaceWithProjects } from '@/lib/core-api'
import { getVisualizationsForItem, type VisualizationDescriptor } from '@/lib/visualizations'
import { processedItemDisplayTitle } from '@/lib/review/content/displayTitle'
import { reviewStylebookSlug } from '@/lib/projectStylebook'
import {
  PROCESSED_ITEM_DETAIL_TABS,
  isProcessedItemDetailTab,
  parseProcessedItemDetailTab,
  readProcessedItemTabFromLocation,
  type ProcessedItemDetailTab,
} from '@/lib/review/content/detailTab'
import {
  RERUN_WARNING_TITLE,
  promptFlowRerun,
  reconciliationPolicyFromGraph,
  rerunWarningBody,
  shouldOfferUpdatedFlow,
} from '@/lib/rerunWarning'
import { buildRerunChoice } from '@/lib/rerunChoice'
import {
  flowChangedSinceRun,
  graphSpecSnapshotJsonFromRun,
  resolveRunGraphSpecForDisplay,
} from '@/lib/runGraphSpec'
import { isProcessedItemReviewLocked } from '@/lib/review/processedItemReviewLock'
import {
  Download,
  CheckCircle,
  XCircle,
  Loader2,
  AlertTriangle,
  FileText,
  ExternalLink,
  RotateCcw,
  RefreshCw,
} from 'lucide-react'
import JsonView from '@uiw/react-json-view'

type JsonOutputView = 'reviewed' | 'original'

function guardContinuedAnyway(output: Record<string, unknown> | null | undefined): boolean {
  if (!output) return false
  const nodeOutput = output.processing_guard
  if (!nodeOutput || typeof nodeOutput !== 'object') return false
  const nested = (nodeOutput as Record<string, unknown>).processing_guard
  const summary =
    nested && typeof nested === 'object' ? (nested as Record<string, unknown>) : (nodeOutput as Record<string, unknown>)
  return summary.continued_anyway === true
}

const PROCESSED_ITEM_TAB_LABELS: Record<ProcessedItemDetailTab, string> = {
  info: 'Info',
  places: 'Places',
  people: 'People',
  organizations: 'Organizations',
  images: 'Images',
  meta: 'Meta',
  custom: 'Custom',
  json: 'JSON',
}

export default function ProcessedItemDetail() {
  const { showError, showConfirm, showConfirmChoice, showRerunChoice, showMessage } = useAppMessage()
  const { runId, itemId } = useParams<{ runId: string; itemId: string }>()
  const navigate = useNavigate()
  const location = useLocation()
  const [searchParams] = useSearchParams()
  const verificationDirtyRef = useRef(false)
  /** Set once a rerun reaches pending/running; gates clearing ``rerunRequested``. */
  const rerunSawInFlightRef = useRef(false)
  /** True after the first successful item load; avoids full-page spinner on soft reloads. */
  const hasLoadedItemRef = useRef(false)
  const itemLoadIdRef = useRef(0)
  const [reviewDirty, setReviewDirty] = useState(false)
  const [run, setRun] = useState<Run | null>(null)
  const [graph, setGraph] = useState<Graph | null>(null)
  const [item, setItem] = useState<ProcessedItem | null>(null)
  const [loading, setLoading] = useState(true)
  const [tabContentLoading, setTabContentLoading] = useState(false)
  const [rerunning, setRerunning] = useState(false)
  /** True after the user confirms rerun until the item leaves pending/running. */
  const [rerunRequested, setRerunRequested] = useState(false)
  const [visualizations, setVisualizations] = useState<VisualizationDescriptor[]>([])
  const [catalogProject, setCatalogProject] = useState<Project | null>(null)
  const [projectWorkspace, setProjectWorkspace] = useState<WorkspaceWithProjects | null>(null)
  const [jsonOutputView, setJsonOutputView] = useState<JsonOutputView>('reviewed')
  const [s3Syncing, setS3Syncing] = useState(false)

  const hasReviewedOutput = Boolean(
    item?.reviewed_output &&
      typeof item.reviewed_output === 'object' &&
      Object.keys(item.reviewed_output).length > 0,
  )

  useEffect(() => {
    if (hasReviewedOutput) {
      setJsonOutputView('reviewed')
    } else {
      setJsonOutputView('original')
    }
  }, [item?.id, item?.overlay_version, hasReviewedOutput])

  const handleVerificationDirtyChange = useCallback((dirty: boolean) => {
    verificationDirtyRef.current = dirty
    setReviewDirty(dirty)
  }, [])

  const itemSynthetic = item?.synthetic ?? false
  const activeTab = useMemo(
    () =>
      parseProcessedItemDetailTab(readProcessedItemTabFromLocation(searchParams), {
        synthetic: itemSynthetic,
      }),
    [searchParams, itemSynthetic],
  )

  // Promote ``#tab`` links to ``?tab=`` so the URL stays shareable with one source of truth.
  useEffect(() => {
    const fromQuery = searchParams.get('tab')?.trim()
    if (fromQuery) return
    const hash = location.hash.replace(/^#/, '').trim()
    if (!hash) return
    const tab = parseProcessedItemDetailTab(hash, { synthetic: itemSynthetic })
    // Use the real browser pathname: ``Routes`` in App.tsx rewrites ``useLocation().pathname``
    // to drop ``/org/{slug}``, and navigating with that scoped path triggers an org redirect
    // remount (full-page loading flash) on every tab change.
    navigate(
      {
        pathname: window.location.pathname,
        search: `?tab=${encodeURIComponent(tab)}`,
      },
      { replace: true },
    )
  }, [location.hash, searchParams, itemSynthetic, navigate])

  const handleTabChange = useCallback(
    async (next: string) => {
      if (!isProcessedItemDetailTab(next) || next === activeTab) return
      if (verificationDirtyRef.current) {
        const leave = await showConfirm(
          'Save your changes before leaving, or stay on this page to keep editing.',
          {
            title: 'Unsaved changes',
            confirmLabel: 'Leave without saving',
            cancelLabel: 'Stay',
            destructive: true,
          },
        )
        if (!leave) return
      }
      navigate(
        {
          pathname: window.location.pathname,
          search: `?tab=${encodeURIComponent(next)}`,
        },
        { replace: true },
      )
    },
    [activeTab, navigate, showConfirm],
  )

  useEffect(() => {
    hasLoadedItemRef.current = false
    setItem(null)
    setLoading(true)
    setTabContentLoading(false)
    if (runId && itemId) {
      void loadItemData()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- loadItemData only reads runId and itemId
  }, [runId, itemId])

  useEffect(() => {
    if (!run?.project_id) {
      setCatalogProject(null)
      return
    }
    let cancelled = false
    void getProject(run.project_id)
      .then((p) => {
        if (!cancelled) setCatalogProject(p)
      })
      .catch(() => {
        if (!cancelled) setCatalogProject(null)
      })
    return () => {
      cancelled = true
    }
  }, [run?.project_id])

  useEffect(() => {
    if (catalogProject?.workspace_id == null) {
      setProjectWorkspace(null)
      return
    }
    let cancelled = false
    ;(async () => {
      try {
        const rows = await listMyWorkspaces()
        if (cancelled) return
        setProjectWorkspace(rows.find((row) => row.id === catalogProject.workspace_id) ?? null)
      } catch {
        if (!cancelled) setProjectWorkspace(null)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [catalogProject?.workspace_id])

  const breadcrumbItems = useMemo(() => {
    const items: { label: string; to?: string }[] = [{ label: 'Workspaces', to: '/' }]
    if (projectWorkspace) {
      items.push({
        label: projectWorkspace.name,
        to: `/workspace/${encodeURIComponent(projectWorkspace.slug)}`,
      })
    }
    if (catalogProject) {
      items.push({
        label: catalogProject.name,
        to: `/project/${encodeURIComponent(catalogProject.slug)}`,
      })
    }
    if (runId) {
      items.push({
        label: 'Run',
        to: `/runs/${runId}`,
      })
    }
    return items
  }, [projectWorkspace, catalogProject, runId])

  // Auto-refresh for pending or running items (but only update if data changed)
  useEffect(() => {
    if (item && !item.synthetic && (item.status === 'pending' || item.status === 'running')) {
      // Add random jitter to prevent thundering herd
      const baseInterval = 5000 // 5 seconds base interval
      const jitter = Math.random() * 1000 // Random 0-1 second jitter
      const pollInterval = baseInterval + jitter
      
      const interval = setInterval(async () => {
        if (!runId || !itemId) return
        
        try {
          const [runData, itemData] = await Promise.all([
            getRun(runId),
            getProcessedItem(runId, parseInt(itemId, 10)),
          ])
          
          // Only update state if data has actually changed
          if (JSON.stringify(runData) !== JSON.stringify(run)) {
            setRun(runData)
          }
          if (JSON.stringify(itemData) !== JSON.stringify(item)) {
            setItem(itemData)
          }
        } catch (error) {
          console.error('Failed to refresh item:', error)
        }
      }, pollInterval)
      return () => clearInterval(interval)
    }
    return () => {}
  }, [item, run, runId, itemId])

  useEffect(() => {
    if (!rerunRequested || !item) return
    if (item.status === 'pending' || item.status === 'running') {
      rerunSawInFlightRef.current = true
      return
    }
    const finished =
      item.status === 'succeeded' ||
      item.status === 'failed' ||
      item.status === 'timed_out' ||
      item.status === 'skipped' ||
      item.status === 'needs_attention'
    if (finished && rerunSawInFlightRef.current) {
      setRerunRequested(false)
      rerunSawInFlightRef.current = false
    }
  }, [item?.status, item?.id, rerunRequested, item])

  const rerunBusy = rerunning || rerunRequested
  const reviewLocked = item ? isProcessedItemReviewLocked(item, rerunBusy) : false

  async function loadItemData() {
    if (!runId || !itemId) return
    const loadId = ++itemLoadIdRef.current
    const isSuperseded = () => itemLoadIdRef.current !== loadId

    const parsedItemId = parseInt(itemId, 10)
    if (Number.isNaN(parsedItemId)) {
      setItem(null)
      hasLoadedItemRef.current = false
      setLoading(false)
      setTabContentLoading(false)
      return
    }

    const softReload = hasLoadedItemRef.current
    try {
      if (softReload) {
        setTabContentLoading(true)
      } else {
        setLoading(true)
      }
      const runData = await getRun(runId)
      const graphData = await getGraph(runData.graph_id)
      if (isSuperseded()) return
      setRun(runData)
      setGraph(graphData)

      try {
        const itemData = await getProcessedItem(runId, parsedItemId)
        if (isSuperseded()) return
        setItem(itemData)
        hasLoadedItemRef.current = true
      } catch {
        if (isSuperseded()) return
        const syn = runData.items?.find((i) => i.id === parsedItemId && i.synthetic)
        if (syn) {
          const outs = runData.node_outputs ?? {}
          setItem({
            id: syn.id,
            run_id: runId,
            synthetic: true,
            source_file: null,
            input: {},
            output: Object.keys(outs).length ? outs : null,
            node_outputs: outs,
            node_logs: null,
            status:
              syn.status === 'succeeded'
                ? 'succeeded'
                : syn.status === 'failed'
                  ? 'failed'
                  : syn.status === 'timed_out'
                    ? 'timed_out'
                    : 'failed',
            error: syn.error,
            created_at: syn.created_at,
            updated_at: syn.updated_at,
            estimated_ai_cost: syn.estimated_ai_cost,
            estimated_ai_cost_incomplete: syn.estimated_ai_cost_incomplete,
            estimated_ai_cost_currency: syn.estimated_ai_cost_currency,
          })
          hasLoadedItemRef.current = true
        } else {
          setItem(null)
          hasLoadedItemRef.current = false
        }
      }
    } catch (error) {
      if (isSuperseded()) return
      console.error('Failed to load item data:', error)
      setItem(null)
      hasLoadedItemRef.current = false
    } finally {
      if (!isSuperseded()) {
        setLoading(false)
        setTabContentLoading(false)
      }
    }
  }

  const jsonDisplayOutput = useMemo(() => {
    if (!item?.output) return null
    if (jsonOutputView === 'reviewed' && item.reviewed_output) {
      return item.reviewed_output
    }
    return item.output
  }, [item?.output, item?.reviewed_output, jsonOutputView])

  const s3OutputUploads = useMemo(
    () => s3OutputUploadsFromItemOutput(item?.output ?? null),
    [item?.output],
  )

  const handleS3Sync = useCallback(async () => {
    if (!runId || !itemId || s3OutputUploads.length === 0) return
    const fileList = s3OutputUploads
      .map((u) => s3ObjectPublicHttpsUrl(u.bucket, u.key))
      .join(', ')
    const ok = await showConfirm(
      `This will overwrite the existing file in cloud storage (${fileList}) with the current output data, including any changes made in review. This cannot be undone.`,
      {
        title: 'Sync to cloud',
        confirmLabel: 'Overwrite file',
        destructive: true,
      },
    )
    if (!ok) return
    setS3Syncing(true)
    try {
      await syncProcessedItemS3Output(runId, Number(itemId))
      showMessage('Sync started. The file in cloud storage will be overwritten shortly.', {
        title: 'Sync to cloud',
      })
    } catch (error) {
      showError(error instanceof Error ? error.message : 'Failed to start the cloud sync.')
    } finally {
      setS3Syncing(false)
    }
  }, [runId, itemId, s3OutputUploads, showConfirm, showMessage, showError])

  const downloadJsonOutput = useCallback(
    (view: JsonOutputView) => {
      const payload =
        view === 'reviewed' && item?.reviewed_output ? item.reviewed_output : item?.output
      if (!payload) return

      const dataStr = JSON.stringify(payload, null, 2)
      const dataBlob = new Blob([dataStr], { type: 'application/json' })
      const url = URL.createObjectURL(dataBlob)
      const link = document.createElement('a')
      link.href = url
      link.download =
        view === 'reviewed'
          ? `run-${runId}-item-${itemId}-reviewed-output.json`
          : `run-${runId}-item-${itemId}-output.json`
      document.body.appendChild(link)
      link.click()
      document.body.removeChild(link)
      URL.revokeObjectURL(url)
    },
    [item?.output, item?.reviewed_output, runId, itemId],
  )

  const formatJson = (data: any) => {
    try {
      return JSON.stringify(data, null, 2)
    } catch {
      return String(data)
    }
  }

  // Sanitize data for JSON viewer by removing/truncating large geometry objects
  const sanitizeForJsonView = (data: any, depth = 0): any => {
    if (depth > 20) return '[Max depth reached]' // Prevent infinite recursion
    
    if (data === null || data === undefined) {
      return data
    }
    
    if (typeof data !== 'object') {
      return data
    }
    
    if (Array.isArray(data)) {
      // For boundaries/geometry arrays, check if they're large GeoJSON geometries
      if (depth > 0 && data.length > 0) {
        const firstItem = data[0]
        // Check if this looks like a GeoJSON geometry array
        if (firstItem && typeof firstItem === 'object' && ('type' in firstItem || Array.isArray(firstItem))) {
          // Estimate size by checking nested array depth and length
          const estimateSize = (arr: any[], maxDepth = 3): number => {
            if (maxDepth === 0) return arr.length
            return arr.reduce((sum, item) => {
              if (Array.isArray(item)) {
                return sum + estimateSize(item, maxDepth - 1)
              }
              return sum + 1
            }, 0)
          }
          
          const estimatedSize = estimateSize(data)
          if (estimatedSize > 100) {
            const geomType = (firstItem as any)?.type || 'geometry'
            return {
              _truncated: true,
              type: geomType,
              count: data.length,
              note: `Large geometry array with ~${estimatedSize} coordinate points - truncated for display`,
              preview: Array.isArray(firstItem) ? `[coordinates: ${firstItem.length} points...]` : `[${geomType} geometry...]`
            }
          }
        }
      }
      
      // Check if this is a large coordinate array
      if (depth > 2 && data.length > 100) {
        return `[Array with ${data.length} items - truncated for display]`
      }
      
      return data.map((item, idx) => {
        // Truncate very large arrays
        if (idx >= 50 && data.length > 50) {
          return `[... ${data.length - 50} more items]`
        }
        return sanitizeForJsonView(item, depth + 1)
      }).slice(0, 50)
    }
    
    // Handle objects
    const sanitized: any = {}
    for (const [key, value] of Object.entries(data)) {
      if (key === '__outputKeysByNodeId' || key.startsWith('__')) {
        continue
      }
      // Remove or truncate large geometry fields
      if (key === 'boundaries' || key === 'geometry') {
        if (Array.isArray(value) && value.length > 0) {
          const firstItem = value[0]
          if (firstItem && typeof firstItem === 'object') {
            // Check if it's a GeoJSON geometry object
            if ('type' in firstItem && ('coordinates' in firstItem || 'geometries' in firstItem)) {
              sanitized[key] = {
                _truncated: true,
                type: firstItem.type || 'unknown',
                count: value.length,
                note: `Large geometry array (${value.length} feature${value.length !== 1 ? 's' : ''}) - truncated for display`,
                bbox: firstItem.bbox || null
              }
            } else {
              // Might be nested coordinate arrays
              sanitized[key] = {
                _truncated: true,
                count: value.length,
                note: `Large coordinate array - truncated for display`
              }
            }
          } else {
            sanitized[key] = `[Array with ${value.length} items - geometry data truncated]`
          }
        } else if (value && typeof value === 'object' && 'type' in value) {
          // Single geometry object - check if it has large coordinates
          const hasLargeCoords = 'coordinates' in value && 
            Array.isArray(value.coordinates) && 
            JSON.stringify(value.coordinates).length > 5000
          
          if (hasLargeCoords) {
            sanitized[key] = {
              _truncated: true,
              type: value.type || 'unknown',
              note: `Large geometry with extensive coordinate data - truncated for display`,
              bbox: (value as { bbox?: unknown }).bbox || null,
            }
          } else {
            sanitized[key] = value
          }
        } else {
          sanitized[key] = value
        }
      } else {
        sanitized[key] = sanitizeForJsonView(value, depth + 1)
      }
    }
    
    return sanitized
  }

  const getS3Url = (item: ProcessedItem): string | null => {
    if (!item.output) return null
    
    const s3Bucket = item.output.s3_bucket
    const s3Key = item.output.s3_key
    
    if (s3Bucket && s3Key) {
      return `https://${s3Bucket}.s3.amazonaws.com/${s3Key}`
    }
    
    return null
  }

  // Load visualizations asynchronously
  useEffect(() => {
    if (!item || !graph) {
      setVisualizations([])
      return
    }
    
    getVisualizationsForItem({ item, graph }).then(setVisualizations).catch((error) => {
      console.error('Failed to load visualizations:', error)
      setVisualizations([])
    })
  }, [item, graph])

  if (loading && !item) {
    return (
      <div className="flex items-center justify-center py-12">
        <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
      </div>
    )
  }

  if (!item) {
    return (
      <div className="space-y-6">
        <PageBreadcrumbs items={[...breadcrumbItems, { label: 'Item' }]} />
        <div className="flex items-center justify-center py-12">
          <div className="text-center">
            <AlertTriangle className="mx-auto mb-4 h-12 w-12 text-muted-foreground" />
            <h2 className="mb-2 text-xl font-semibold">Processed Item Not Found</h2>
            <p className="text-muted-foreground">
              The processed item you're looking for doesn't exist or has been deleted.
            </p>
          </div>
        </div>
      </div>
    )
  }

  const pageTitle = processedItemDisplayTitle(item)

  const confirmAndRerun = async (continuePastGuard: boolean) => {
    if (!runId || !itemId) return
    const snapshotJson = run ? graphSpecSnapshotJsonFromRun(run) : null
    const { spec: runTimeSpec } = resolveRunGraphSpecForDisplay(snapshotJson, graph?.spec)
    const originalPolicy = reconciliationPolicyFromGraph({
      spec: runTimeSpec ?? undefined,
    })
    const updatedPolicy = reconciliationPolicyFromGraph(graph)
    const flowChanged = flowChangedSinceRun(
      snapshotJson,
      graph?.spec ? JSON.stringify(graph.spec) : null,
      run?.flow_changed_since_run,
    )
    const offerUpdatedFlow = shouldOfferUpdatedFlow(flowChanged)
    const reviewWarning = rerunWarningBody(1, {
      flowName: graph?.name,
      policy: originalPolicy,
      offerUpdatedFlow,
    })
    const decision = await promptFlowRerun({
      flowChanged,
      title: continuePastGuard ? 'Process anyway?' : RERUN_WARNING_TITLE,
      unchangedConfirmLabel: continuePastGuard ? 'Process anyway' : 'Rerun',
      description: continuePastGuard
        ? `This story is outside the limits set on Processing Guard. This attempt will keep going, which may take longer and cost more. Later runs still use those limits. ${reviewWarning}`
        : reviewWarning,
      originalPolicy,
      updatedPolicy,
      showConfirm,
      showConfirmChoice,
      showRerunChoice,
      rerunChoice: buildRerunChoice({
        title: continuePastGuard ? 'Process anyway?' : RERUN_WARNING_TITLE,
        scope: { kind: 'items', count: 1 },
        flowName: graph?.name,
        runStartedAt: run?.created_at,
        originalSpec: runTimeSpec,
        currentSpec: graph?.spec,
        originalPolicy,
        updatedPolicy,
        note: continuePastGuard
          ? 'This story is outside the limits set on Processing Guard. This attempt will keep going, which may take longer and cost more. Later runs still use those limits.'
          : undefined,
      }),
    })
    if (!decision) return
    rerunSawInFlightRef.current = false
    setRerunRequested(true)
    try {
      setRerunning(true)
      const rerunRes = await rerunProcessedItem(runId, parseInt(itemId, 10), {
        useCurrentFlow: decision === 'updated',
        continuePastProcessingGuard: continuePastGuard,
      })
      if (rerunRes.status === 'pending' || rerunRes.status === 'running') {
        rerunSawInFlightRef.current = true
        setItem((prev) =>
          prev
            ? {
                ...prev,
                status: rerunRes.status as ProcessedItem['status'],
                output: null,
                reviewed_output: null,
                overlay: null,
                error: null,
              }
            : prev,
        )
      }
      await loadItemData()
    } catch (e) {
      setRerunRequested(false)
      rerunSawInFlightRef.current = false
      console.error('Failed to rerun item:', e)
      const detail =
        e instanceof Error && e.message.startsWith('API error:')
          ? e.message.replace(/^API error: \d+ - /, '').trim()
          : null
      showError(
        detail && detail.length < 200
          ? detail
          : 'Failed to rerun item. Please try again.',
      )
    } finally {
      setRerunning(false)
    }
  }

  return (
    <div className="space-y-6">
      {item.synthetic && (
        <Alert>
          <AlertDescription>
            This run completed as a single graph execution (for example Text Input or JSON Input). There is
            no separate batch item in the database; the node outputs below are the full run result.
          </AlertDescription>
        </Alert>
      )}
      {/* Header */}
      <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
        <div className="min-w-0 space-y-3">
          <PageBreadcrumbs items={[...breadcrumbItems, { label: 'Item' }]} />
          <div className="min-w-0">
            <h1 className="text-2xl font-bold leading-tight sm:text-3xl">{pageTitle}</h1>
            {run?.graph_id ? (
              <p className="mt-1 text-sm text-muted-foreground">
                Flow:{' '}
                <Link
                  to={`/flow/${encodeURIComponent(run.graph_id)}`}
                  className="font-medium text-primary hover:underline"
                >
                  {graph?.name || `Flow ${run.graph_id}`}
                </Link>
              </p>
            ) : null}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {item.status === 'succeeded' && item.output && getS3Url(item) && (
            <Button
              variant="outline"
              onClick={() => window.open(getS3Url(item)!, '_blank')}
            >
              <ExternalLink className="mr-2 h-4 w-4" />
              View on S3
            </Button>
          )}
          {!item.synthetic && item.status === 'needs_attention' ? (
            <Button
              variant="outline"
              disabled={rerunBusy}
              onClick={() => void confirmAndRerun(true)}
            >
              Process anyway
            </Button>
          ) : null}
          {!item.synthetic && (
            <Button
              variant="default"
              disabled={
                rerunBusy || item.status === 'pending' || item.status === 'running'
              }
              onClick={() => void confirmAndRerun(false)}
            >
              {rerunBusy ? (
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              ) : (
                <RotateCcw className="mr-2 h-4 w-4" />
              )}
              {rerunBusy ? 'Rerunning...' : 'Rerun Item'}
            </Button>
          )}
        </div>
      </div>

      {reviewLocked ? (
        <Alert>
          <AlertDescription className="flex items-center gap-2">
            <Loader2 className="h-4 w-4 shrink-0 animate-spin" aria-hidden />
            This item is being rerun. Review editing is paused until processing finishes.
          </AlertDescription>
        </Alert>
      ) : null}

      <Tabs value={activeTab} onValueChange={(v) => void handleTabChange(v)} className="space-y-4">
        <TabsList className="w-full h-auto flex flex-wrap justify-start gap-1 p-1">
          {PROCESSED_ITEM_DETAIL_TABS.map((tab) => (
            <TabsTrigger key={tab} value={tab}>
              {PROCESSED_ITEM_TAB_LABELS[tab]}
            </TabsTrigger>
          ))}
        </TabsList>

        {tabContentLoading ? (
          <div className="flex items-center justify-center py-12">
            <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
          </div>
        ) : (
          <>
        <TabsContent value="info" className="space-y-4">
          <ProcessedItemInformationCard
            runId={runId!}
            item={item}
            onItemUpdated={(next) => setItem({ ...next, synthetic: item.synthetic })}
            reviewDirty={reviewDirty}
            reviewLocked={reviewLocked}
          />
          {guardContinuedAnyway(item.output) ? (
            <Card>
              <CardHeader>
                <CardTitle className="text-base">Processed anyway</CardTitle>
              </CardHeader>
              <CardContent className="text-sm text-muted-foreground">
                <p>
                  Processing Guard limits were exceeded. This story was processed anyway. Later runs
                  still use those limits.
                </p>
              </CardContent>
            </Card>
          ) : null}
          {item.status === 'needs_attention' ? (
            <Card className="border-amber-200">
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-amber-900">
                  <AlertTriangle className="h-5 w-5" />
                  Needs attention
                </CardTitle>
              </CardHeader>
              <CardContent className="text-sm text-muted-foreground">
                <p>
                  The Processing Guard stopped the processing of this item, based on the settings
                  established on the node.
                </p>
              </CardContent>
            </Card>
          ) : null}

      {/* Error Display */}
      {item.error && (
        <Card className="border-destructive">
          <CardHeader>
            <CardTitle className="text-destructive flex items-center gap-2">
              <XCircle className="h-5 w-5" />
              Error
            </CardTitle>
          </CardHeader>
          <CardContent>
            <pre className="text-sm text-destructive whitespace-pre-wrap font-mono bg-destructive/10 p-4 rounded">
              {item.error}
            </pre>
          </CardContent>
        </Card>
      )}

          {visualizations.length > 0 && visualizations.map((viz: VisualizationDescriptor, vizIndex: number) => {
              const VisualizationComponent = viz.component
              // Use node-specific output if available, otherwise fall back to item.output
              const output = viz.nodeOutput ?? item?.output ?? {}
              const vizKey = viz.id || `${viz.nodeId}-${vizIndex}`
              return (
                <VisualizationComponent
                  key={vizKey}
                  nodeId={viz.nodeId}
                  nodeLabel={viz.description || viz.title}
                  output={output}
                />
              )
            })}
        </TabsContent>

        <TabsContent value="places" className="space-y-4">
          {!item.synthetic ? (
            <ProcessedItemVerificationSection
              runId={runId!}
              item={item}
              graph={graph}
              onItemUpdated={(next) => setItem({ ...next, synthetic: false })}
              onVerificationDirtyChange={handleVerificationDirtyChange}
              catalogStylebookSlug={reviewStylebookSlug(catalogProject)}
              catalogProjectSlug={catalogProject?.slug ?? null}
              reviewLocked={reviewLocked}
            />
          ) : (
            <Card>
              <CardContent className="py-10 text-center text-sm text-muted-foreground">
                Place review is available for batch stories. This run used a single input and has no
                separate story item.
              </CardContent>
            </Card>
          )}
        </TabsContent>

        <TabsContent value="people" className="space-y-4">
          {!item.synthetic ? (
            <ProcessedItemPeopleVerificationSection
              runId={runId!}
              item={item}
              graph={graph}
              onItemUpdated={(next) => setItem({ ...next, synthetic: false })}
              onVerificationDirtyChange={handleVerificationDirtyChange}
              catalogStylebookSlug={reviewStylebookSlug(catalogProject)}
              catalogProjectSlug={catalogProject?.slug ?? null}
              reviewLocked={reviewLocked}
            />
          ) : (
            <Card>
              <CardContent className="py-10 text-center text-sm text-muted-foreground">
                People review is available for batch stories. This run used a single input and has
                no separate story item.
              </CardContent>
            </Card>
          )}
        </TabsContent>

        <TabsContent value="organizations" className="space-y-4">
          {!item.synthetic ? (
            <ProcessedItemOrganizationsVerificationSection
              runId={runId!}
              item={item}
              graph={graph}
              onItemUpdated={(next) => setItem({ ...next, synthetic: false })}
              onVerificationDirtyChange={handleVerificationDirtyChange}
              catalogStylebookSlug={reviewStylebookSlug(catalogProject)}
              catalogProjectSlug={catalogProject?.slug ?? null}
              reviewLocked={reviewLocked}
            />
          ) : (
            <Card>
              <CardContent className="py-10 text-center text-sm text-muted-foreground">
                Organizations review is available for batch stories. This run used a single input and
                has no separate story item.
              </CardContent>
            </Card>
          )}
        </TabsContent>

        {(
          [
            ['images', 'Images'],
          ] as const
        ).map(([value]) => (
          <TabsContent key={value} value={value} className="space-y-4">
            {item && !item.synthetic ? (
              <ProcessedItemImagesSection item={item} />
            ) : (
              <Card>
                <CardContent className="py-10 text-center text-sm text-muted-foreground">
                  Images review is available for batch stories. This run used a single input and
                  has no separate story item.
                </CardContent>
              </Card>
            )}
          </TabsContent>
        ))}

        <TabsContent value="meta" className="space-y-4">
          {item && !item.synthetic ? (
            <ProcessedItemMetaVerificationSection
              runId={runId!}
              item={item}
              onItemUpdated={(next) => setItem({ ...next, synthetic: false })}
              onVerificationDirtyChange={handleVerificationDirtyChange}
              reviewLocked={reviewLocked}
            />
          ) : (
            <Card>
              <CardContent className="py-10 text-center text-sm text-muted-foreground">
                Meta review is available for batch stories. This run used a single input and has no
                separate story item.
              </CardContent>
            </Card>
          )}
        </TabsContent>

        <TabsContent value="custom" className="space-y-4">
          {item && !item.synthetic ? (
            <ProcessedItemCustomRecordsSection
              runId={runId!}
              item={item}
              onItemUpdated={(next) => setItem({ ...next, synthetic: false })}
              onVerificationDirtyChange={handleVerificationDirtyChange}
              reviewLocked={reviewLocked}
            />
          ) : (
            <Card>
              <CardContent className="py-10 text-center text-sm text-muted-foreground">
                Custom records review is available for batch stories. This run used a single input
                and has no separate story item.
              </CardContent>
            </Card>
          )}
        </TabsContent>

        <TabsContent value="json" className="space-y-4">
          {item.output && Object.keys(item.output).length > 0 ? (
            <Card>
              <CardHeader className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
                <div className="min-w-0 space-y-2">
                  <CardTitle>Output Data</CardTitle>
                  {hasReviewedOutput ? (
                    <p className="text-sm text-muted-foreground">
                      Reviewed output includes changes made through the review interface.
                    </p>
                  ) : null}
                  {s3OutputUploads.map((upload) => {
                    const fileUrl = s3ObjectPublicHttpsUrl(upload.bucket, upload.key)
                    return (
                      <div
                        key={`${upload.bucket}/${upload.key}`}
                        className="space-y-1 text-sm text-muted-foreground"
                      >
                        <p>Saved to cloud storage</p>
                        <a
                          href={fileUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-start gap-1.5 font-mono text-xs text-primary hover:underline break-all"
                        >
                          <span>{fileUrl}</span>
                          <ExternalLink className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
                          <span className="sr-only"> (opens in a new tab)</span>
                        </a>
                        {upload.syncedAt ? (
                          <p className="text-xs">
                            Last synced {new Date(upload.syncedAt).toLocaleString()}
                          </p>
                        ) : null}
                        {upload.syncError ? (
                          <p className="text-xs text-destructive">
                            Last sync failed: {upload.syncError}
                          </p>
                        ) : null}
                      </div>
                    )
                  })}
                </div>
                {item.status === 'succeeded' && item.output ? (
                  <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
                    {hasReviewedOutput ? (
                      <div
                        className="flex h-9 rounded-md border p-0.5"
                        role="group"
                        aria-label="Output data version"
                      >
                        <Button
                          type="button"
                          variant={jsonOutputView === 'reviewed' ? 'default' : 'ghost'}
                          size="sm"
                          className="h-full px-3"
                          onClick={() => setJsonOutputView('reviewed')}
                        >
                          Reviewed
                        </Button>
                        <Button
                          type="button"
                          variant={jsonOutputView === 'original' ? 'default' : 'ghost'}
                          size="sm"
                          className="h-full px-3"
                          onClick={() => setJsonOutputView('original')}
                        >
                          Original
                        </Button>
                      </div>
                    ) : null}
                    {!item.synthetic && s3OutputUploads.length > 0 ? (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        className="h-9"
                        onClick={handleS3Sync}
                        disabled={s3Syncing}
                      >
                        {s3Syncing ? (
                          <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                        ) : (
                          <RefreshCw className="mr-2 h-4 w-4" />
                        )}
                        Sync to cloud
                      </Button>
                    ) : null}
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="h-9"
                      onClick={() => downloadJsonOutput(jsonOutputView)}
                    >
                      <Download className="mr-2 h-4 w-4" />
                      Download
                    </Button>
                  </div>
                ) : null}
              </CardHeader>
              <CardContent>
                <div className="rounded border overflow-auto max-h-[600px] [&_*]:break-words">
                  <JsonView
                    value={sanitizeForJsonView(jsonDisplayOutput ?? item.output)}
                    style={{
                      backgroundColor: 'transparent',
                      fontSize: '0.875rem',
                    }}
                    collapsed={false}
                    displayDataTypes={false}
                    displayObjectSize={false}
                  />
                </div>
              </CardContent>
            </Card>
          ) : (
            <Card>
              <CardContent className="py-12">
                <div className="text-center">
                  {item.status === 'running' || item.status === 'pending' ? (
                    <>
                      <Loader2 className="h-12 w-12 text-muted-foreground mx-auto mb-4 animate-spin" />
                      <h3 className="text-lg font-semibold mb-2">Awaiting Output</h3>
                      <p className="text-muted-foreground">
                        Output will appear here once processing finishes.
                      </p>
                    </>
                  ) : item.status === 'needs_attention' ? (
                    <>
                      <AlertTriangle className="h-12 w-12 text-amber-600 mx-auto mb-4" />
                      <h3 className="text-lg font-semibold mb-2">Needs attention</h3>
                      <p className="text-muted-foreground">
                        The Processing Guard stopped the processing of this item, based on the settings established on the node.
                      </p>
                    </>
                  ) : (
                    <>
                      <CheckCircle className="h-12 w-12 text-green-500 mx-auto mb-4" />
                      <h3 className="text-lg font-semibold mb-2">No Output Generated</h3>
                      <p className="text-muted-foreground">
                        This item completed without producing final JSON output.
                      </p>
                    </>
                  )}
                </div>
              </CardContent>
            </Card>
          )}
        </TabsContent>
          </>
        )}
      </Tabs>
    </div>
  )
}

