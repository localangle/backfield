import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react"
import { useProjectCatalogScope } from "@/lib/catalogNavigation"
import { candidateReviewProjectSlug } from "@/lib/stylebook-api/stylebookCandidates"
import {
  createRecommendationGroupsOnPage,
  pickCreateLinkNudge,
} from "@/lib/candidateQueueSimilarity"
import { suggestedRowAction } from "@/lib/candidateQueueSuggestions"
import { useCandidateQueueToasts } from "@/lib/useCandidateQueueToasts"
import { useCandidateQueueInlineNote } from "@/lib/useCandidateQueueInlineNote"
import {
  CandidateQueueRequestGate,
  validCandidateTypeFilter,
} from "@/lib/candidateQueueState"
import type {
  CandidateQueuePageConfig,
  CandidateQueueStatus,
  QueueCandidateBase,
} from "@/lib/entityConfigs/candidateQueueTypes"
import {
  acceptOutcomeMessage,
  candidateAcceptItem,
  candidateBulkAcceptItems,
  type BulkAcceptTier,
} from "@/lib/reviewRecommendations"
import {
  acceptRecommendations,
  getReviewQueues,
  type TierCounts,
} from "@/lib/stylebook-api/review"

export const REVIEW_QUEUE_PAGE_SIZE = 100
const BULK_ACCEPT_PAGE_SIZE = 200

export function useCandidateQueuePage<TCandidate extends QueueCandidateBase>(
  config: CandidateQueuePageConfig<TCandidate>,
) {
  const {
    projectFilterSlug: projectSlug,
    stylebookSlug,
  } = useProjectCatalogScope()

  const [projects, setProjects] = useState<
    Array<{ project_id: number; project_slug: string; project_name: string; count: number }>
  >([])
  const [projectsLoading, setProjectsLoading] = useState(false)
  const reviewProjectSlug = useMemo(
    () => candidateReviewProjectSlug(projectSlug, projects),
    [projectSlug, projects],
  )
  const projectDisplayName = useMemo(() => {
    const row = projects.find((p) => p.project_slug === reviewProjectSlug)
    const name = row?.project_name?.trim()
    return name || "All accessible projects"
  }, [projects, reviewProjectSlug])

  const [loading, setLoading] = useState(false)
  const [listTotal, setListTotal] = useState(0)
  const [listPage, setListPage] = useState(1)
  const [listHasNext, setListHasNext] = useState(false)
  const [listHasPrev, setListHasPrev] = useState(false)
  const [listFetchGen, setListFetchGen] = useState(0)
  const filterKeySeenRef = useRef<string | null>(null)
  const [candidates, setCandidates] = useState<TCandidate[]>([])
  const [status, setStatus] = useState<CandidateQueueStatus>("open")
  const [query, setQuery] = useState("")
  const [debouncedQuery, setDebouncedQuery] = useState("")
  const [typeFilter, setTypeFilter] = useState<string>("all")
  const filterKey = useMemo(() => {
    const base = `${projectSlug}|${stylebookSlug}|${status}|${debouncedQuery}`
    return config.typeFilter ? `${base}|${typeFilter}` : base
  }, [projectSlug, stylebookSlug, status, debouncedQuery, typeFilter, config.typeFilter])
  const listRequestScopeKey = `${filterKey}|${listPage}`
  const requestGate = useMemo(() => new CandidateQueueRequestGate(), [])
  const typeRequestScopeKey = `${stylebookSlug}|${projectSlug}|${status}`
  const typeRequestGate = useMemo(() => new CandidateQueueRequestGate(), [])
  useLayoutEffect(() => {
    requestGate.setScope(listRequestScopeKey)
  }, [listRequestScopeKey, requestGate])
  useLayoutEffect(() => {
    typeRequestGate.setScope(typeRequestScopeKey)
  }, [typeRequestGate, typeRequestScopeKey])
  const [types, setTypes] = useState<string[]>([])
  const [acceptingId, setAcceptingId] = useState<number | null>(null)
  const [deferringId, setDeferringId] = useState<number | null>(null)
  const [linkModalId, setLinkModalId] = useState<number | null>(null)
  const [linkModalInitialCanonicalId, setLinkModalInitialCanonicalId] = useState<string | null>(
    null,
  )
  const [linkModalSearchQuery, setLinkModalSearchQuery] = useState<string | null>(null)
  const [expandedId, setExpandedId] = useState<number | null>(null)
  const [contextById, setContextById] = useState<
    Record<number, Awaited<ReturnType<typeof config.api.getContext>>>
  >({})
  const [contextLoadingId, setContextLoadingId] = useState<number | null>(null)
  const [createModalId, setCreateModalId] = useState<number | null>(null)
  const [createDraft, setCreateDraft] = useState<Record<string, unknown>>({})
  const [error, setError] = useState<string | null>(null)
  const [createLinkNudge, setCreateLinkNudge] = useState<{
    canonicalId: string
    label: string
  } | null>(null)
  const [linkingSuggestedId, setLinkingSuggestedId] = useState<number | null>(null)
  const [clearingRecommendationId, setClearingRecommendationId] = useState<number | null>(null)

  const listTotalPages = useMemo(
    () => Math.max(1, Math.ceil(listTotal / REVIEW_QUEUE_PAGE_SIZE)),
    [listTotal],
  )

  const orderedTypeFilterOptions = useMemo(
    () => (config.typeFilter ? config.typeFilter.labelTypeOptions(types) : []),
    [config.typeFilter, types],
  )

  const getCandidateCreateDisplayName = useCallback(
    (candidate: TCandidate): string => {
      const draft = config.createDialog.initDraft(candidate)
      const fromDraft = config.createDialog.getDraftLabelForNudge(draft).trim()
      return fromDraft || (candidate.suggested_name ?? "").trim()
    },
    [config.createDialog],
  )

  const createGroupsOnPage = useMemo(
    () => createRecommendationGroupsOnPage(candidates, getCandidateCreateDisplayName),
    [candidates, getCandidateCreateDisplayName],
  )

  const createModalCandidate = useMemo(
    () => (createModalId === null ? undefined : candidates.find((x) => x.id === createModalId)),
    [candidates, createModalId],
  )

  useEffect(() => {
    if (!stylebookSlug) {
      filterKeySeenRef.current = null
      return
    }
    if (filterKeySeenRef.current === null) {
      filterKeySeenRef.current = filterKey
      return
    }
    if (filterKeySeenRef.current === filterKey) return
    filterKeySeenRef.current = filterKey
    setListFetchGen((g) => g + 1)
    setListPage(1)
  }, [filterKey, stylebookSlug])

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedQuery(query), 250)
    return () => window.clearTimeout(t)
  }, [query])

  useEffect(() => {
    if (!config.api.listTypes || !stylebookSlug) {
      setTypes([])
      setTypeFilter("all")
      return
    }
    const requestToken = typeRequestGate.begin(typeRequestScopeKey)
    if (!requestToken) return
    let cancelled = false
    void (async () => {
      try {
        const res = await config.api.listTypes!(
          stylebookSlug,
          projectSlug || undefined,
          status,
        )
        if (cancelled || !typeRequestGate.isCurrent(requestToken)) return
        setTypes(res.types)
        setTypeFilter((current) => validCandidateTypeFilter(current, res.types))
      } catch {
        if (!cancelled && typeRequestGate.isCurrent(requestToken)) {
          setTypes([])
          setTypeFilter("all")
        }
      }
    })()
    return () => {
      cancelled = true
    }
  }, [
    config.api,
    projectSlug,
    status,
    stylebookSlug,
    typeRequestGate,
    typeRequestScopeKey,
  ])

  const refreshListQuiet = useCallback(async () => {
    if (!stylebookSlug) return
    const requestToken = requestGate.begin(listRequestScopeKey)
    if (!requestToken) return
    setError(null)
    const type_filter = config.typeFilter && typeFilter !== "all" ? typeFilter : undefined
    const q = debouncedQuery.trim() || undefined
    const offset = (listPage - 1) * REVIEW_QUEUE_PAGE_SIZE
    try {
      const res = await config.api.list(stylebookSlug, projectSlug || undefined, status, {
        limit: REVIEW_QUEUE_PAGE_SIZE,
        offset,
        type_filter,
        q,
      })
      if (!requestGate.isCurrent(requestToken)) return
      setListTotal(res.total)
      setCandidates(res.candidates)
      setListHasNext(res.has_next)
      setListHasPrev(res.has_prev)
      if (res.candidates.length === 0 && res.total > 0 && offset >= REVIEW_QUEUE_PAGE_SIZE) {
        setListPage((p) => Math.max(1, p - 1))
      }
    } catch (e) {
      if (!requestGate.isCurrent(requestToken)) return
      setError(e instanceof Error ? e.message : "Request failed")
    } finally {
      if (requestGate.isCurrent(requestToken)) setLoading(false)
    }
  }, [stylebookSlug, projectSlug, status, debouncedQuery, typeFilter, listPage, config.api, config.typeFilter, listRequestScopeKey, requestGate])

  const fetchOpenCandidatesForLabel = useCallback(
    async (label: string) => {
      if (!stylebookSlug) return []
      const res = await config.api.list(stylebookSlug, projectSlug || undefined, "open", {
        limit: 100,
        offset: 0,
        q: label,
      })
      return res.candidates
    },
    [stylebookSlug, projectSlug, config.api],
  )

  const queueToasts = useCandidateQueueToasts<TCandidate>({
    projectSlug: stylebookSlug,
    fetchOpenCandidatesForLabel,
    getCandidateLabel: (c) => c.suggested_name ?? "",
    mapFollowupRow: config.mapFollowupRow,
    linkCandidateToCanonical: async (c, canonicalId) => {
      await config.api.linkToCanonical(c.id, c.project_slug, canonicalId, stylebookSlug)
    },
    onAfterToastLink: refreshListQuiet,
  })

  const saveCandidateNote = useCallback(
    async (candidateId: number, note: string | null) => {
      const candidate = candidates.find((row) => row.id === candidateId)
      if (!candidate) return
      setError(null)
      try {
        await config.api.updateNote(candidate.project_slug, candidateId, note, stylebookSlug)
        setContextById((prev) => {
          const existing = prev[candidateId]
          if (!existing) return prev
          return { ...prev, [candidateId]: { ...existing, note } }
        })
        await refreshListQuiet()
      } catch (e) {
        setError(e instanceof Error ? e.message : "Failed to save note")
      }
    },
    [candidates, stylebookSlug, refreshListQuiet, config.api],
  )

  const candidateNotes = useCandidateQueueInlineNote({ onSave: saveCandidateNote })

  useEffect(() => {
    if (!stylebookSlug) return
    const requestToken = requestGate.begin(listRequestScopeKey)
    if (!requestToken) return
    let cancelled = false
    void (async () => {
      setLoading(true)
      setError(null)
      const type_filter = config.typeFilter && typeFilter !== "all" ? typeFilter : undefined
      const q = debouncedQuery.trim() || undefined
      const offset = (listPage - 1) * REVIEW_QUEUE_PAGE_SIZE
      try {
        setProjectsLoading(true)
        const [res, counts] = await Promise.all([
          config.api.list(stylebookSlug, projectSlug || undefined, status, {
            limit: REVIEW_QUEUE_PAGE_SIZE,
            offset,
            type_filter,
            q,
          }),
          config.api.count(stylebookSlug, undefined, status, {}),
        ])
        if (cancelled || !requestGate.isCurrent(requestToken)) return
        setProjects(counts.projects)
        setListTotal(res.total)
        setCandidates(res.candidates)
        setListHasNext(res.has_next)
        setListHasPrev(res.has_prev)
        if (
          !cancelled &&
          res.candidates.length === 0 &&
          res.total > 0 &&
          offset >= REVIEW_QUEUE_PAGE_SIZE
        ) {
          setListPage((p) => Math.max(1, p - 1))
        }
      } catch (e) {
        if (cancelled || !requestGate.isCurrent(requestToken)) return
        setError(e instanceof Error ? e.message : "Request failed")
        setListTotal(0)
        setCandidates([])
        setListHasNext(false)
        setListHasPrev(false)
      } finally {
        if (!cancelled && requestGate.isCurrent(requestToken)) {
          setLoading(false)
          setProjectsLoading(false)
        }
      }
    })()
    return () => {
      cancelled = true
    }
  }, [stylebookSlug, projectSlug, status, debouncedQuery, typeFilter, listPage, listFetchGen, config.api, config.typeFilter, listRequestScopeKey, requestGate])

  const refreshCreateLinkNudge = useCallback(
    async (candidateId: number, draftLabel: string) => {
      const candidate = candidates.find((row) => row.id === candidateId)
      if (!candidate) return
      const draft = draftLabel.trim()
      if (!draft) {
        setCreateLinkNudge(null)
        return
      }
      try {
        const res = await config.api.getSuggestedCanonicals(candidate.project_slug, candidateId, 16)
        const nudge = pickCreateLinkNudge(res.suggestions)
        setCreateLinkNudge(
          nudge ? { canonicalId: nudge.canonicalId, label: nudge.label } : null,
        )
      } catch {
        setCreateLinkNudge(null)
      }
    },
    [candidates, config.api],
  )

  useEffect(() => {
    if (createModalId === null) return
    let cancelled = false
    const draft = config.createDialog.getDraftLabelForNudge(createDraft).trim()
    if (!draft) {
      setCreateLinkNudge(null)
      return
    }
    setCreateLinkNudge(null)
    const t = window.setTimeout(() => {
      void (async () => {
        if (!cancelled) await refreshCreateLinkNudge(createModalId, draft)
      })()
    }, 280)
    return () => {
      cancelled = true
      window.clearTimeout(t)
    }
  }, [createModalId, createDraft, refreshCreateLinkNudge, config.createDialog])

  const openCreateModal = useCallback(
    (candidate: TCandidate) => {
      setCreateModalId(candidate.id)
      setCreateDraft(config.createDialog.initDraft(candidate))
      setCreateLinkNudge(null)
    },
    [config.createDialog],
  )

  const closeCreateModal = useCallback(() => {
    setCreateModalId(null)
    setCreateDraft({})
    setCreateLinkNudge(null)
  }, [])

  const submitCreateFromModal = useCallback(async () => {
    if (createModalId === null || !createModalCandidate) return
    const validationError = config.createDialog.validate(createDraft)
    if (validationError) {
      setError(validationError)
      return
    }
    setAcceptingId(createModalId)
    setError(null)
    try {
      const body = config.createDialog.buildAcceptBody(createDraft, createModalCandidate)
      const acceptRes = await config.api.acceptCreateNew(
        createModalCandidate.project_slug,
        createModalId,
        body,
        stylebookSlug,
      )
      await refreshListQuiet()
      closeCreateModal()
      const cid = acceptRes.canonicalId.trim()
      if (!cid) {
        setError(config.createDialog.acceptMissingIdError)
        return
      }
      const label = config.createDialog.getDraftLabelForNudge(createDraft).trim()
      queueToasts.created.show({ canonicalLabel: label, canonicalId: cid })
    } catch (e) {
      setError(e instanceof Error ? e.message : "Accept failed")
    } finally {
      setAcceptingId(null)
    }
  }, [
    createModalId,
    createModalCandidate,
    createDraft,
    config.createDialog,
    config.api,
    refreshListQuiet,
    closeCreateModal,
    queueToasts.created,
  ])

  const applySuggestedAction = useCallback(
    async (candidate: TCandidate): Promise<boolean> => {
      const action = suggestedRowAction(candidate)
      if (!action) return false

      if (action === "link") {
        const cid = config.api.getSuggestedCanonicalId(candidate)
        if (!cid) return false
        setLinkingSuggestedId(candidate.id)
        setError(null)
        try {
          await config.api.linkToCanonical(
            candidate.id,
            candidate.project_slug,
            cid,
            stylebookSlug,
          )
          let canonLabel = cid
          try {
            canonLabel = await config.api.getCanonicalLabel(
              cid,
              stylebookSlug,
              candidate.project_slug,
            )
          } catch {
            // ignore; fall back to id
          }
          queueToasts.linked.show({
            canonicalId: cid,
            canonicalLabel: canonLabel,
            candidateLabel:
              (candidate.suggested_name ?? "").trim() ||
              config.copy.candidateFallbackLabel(candidate.id),
          })
          return true
        } catch (e) {
          setError(e instanceof Error ? e.message : "Link failed")
          return false
        } finally {
          setLinkingSuggestedId(null)
        }
      }

      if (action === "defer") {
        setDeferringId(candidate.id)
        setError(null)
        try {
          await config.api.defer(candidate.project_slug, candidate.id, stylebookSlug)
          return true
        } catch (e) {
          setError(e instanceof Error ? e.message : "Defer failed")
          return false
        } finally {
          setDeferringId(null)
        }
      }

      const draft = config.createDialog.initDraft(candidate)
      const validationError = config.createDialog.validate(draft)
      if (validationError) return false

      setAcceptingId(candidate.id)
      setError(null)
      try {
        const body = config.createDialog.buildAcceptBody(draft, candidate)
        const acceptRes = await config.api.acceptCreateNew(
          candidate.project_slug,
          candidate.id,
          body,
          stylebookSlug,
        )
        const cid = acceptRes.canonicalId.trim()
        if (!cid) {
          setError(config.createDialog.acceptMissingIdError)
          return false
        }
        const label = config.createDialog.getDraftLabelForNudge(draft).trim()
        queueToasts.created.show({ canonicalLabel: label, canonicalId: cid })
        return true
      } catch (e) {
        setError(e instanceof Error ? e.message : "Accept failed")
        return false
      } finally {
        setAcceptingId(null)
      }
    },
    [
      stylebookSlug,
      config.api,
      config.createDialog,
      config.copy,
      queueToasts.linked,
      queueToasts.created,
    ],
  )

  const linkCandidateToSuggestedCanonical = useCallback(
    async (candidate: TCandidate) => {
      await applySuggestedAction(candidate)
      await refreshListQuiet()
    },
    [applySuggestedAction, refreshListQuiet],
  )

  const handleDefer = useCallback(
    async (candidate: TCandidate) => {
      setDeferringId(candidate.id)
      setError(null)
      try {
        await config.api.defer(candidate.project_slug, candidate.id, stylebookSlug)
        await refreshListQuiet()
      } catch (e) {
        setError(e instanceof Error ? e.message : "Defer failed")
      } finally {
        setDeferringId(null)
      }
    },
    [stylebookSlug, config.api, refreshListQuiet],
  )

  const handleClearRecommendation = useCallback(
    async (candidate: TCandidate) => {
      setClearingRecommendationId(candidate.id)
      setError(null)
      try {
        await config.api.clearRecommendation(candidate.project_slug, candidate.id, stylebookSlug)
        await refreshListQuiet()
      } catch (e) {
        setError(e instanceof Error ? e.message : "Failed to clear recommendation")
      } finally {
        setClearingRecommendationId(null)
      }
    },
    [stylebookSlug, config.api, refreshListQuiet],
  )

  const [queueTiers, setQueueTiers] = useState<TierCounts | null>(null)
  const [acceptingRecommendationId, setAcceptingRecommendationId] = useState<number | null>(null)
  const [bulkAcceptTier, setBulkAcceptTier] = useState<BulkAcceptTier | null>(null)

  const refreshQueueTiers = useCallback(async () => {
    if (!stylebookSlug) return
    try {
      const { queues } = await getReviewQueues(stylebookSlug, projectSlug || undefined)
      const queue = queues.find((row) => row.id === `candidates-${config.entitySlug}`)
      setQueueTiers(queue?.counts.tiers ?? null)
    } catch {
      setQueueTiers(null)
    }
  }, [stylebookSlug, projectSlug, config.entitySlug])

  useEffect(() => {
    if (status === "open") void refreshQueueTiers()
  }, [status, refreshQueueTiers])

  const finishAccept = useCallback(
    async (totals: { applied: number; skipped: number; failed: number }) => {
      setError(acceptOutcomeMessage(totals))
      await refreshListQuiet()
      void refreshQueueTiers()
    },
    [refreshListQuiet, refreshQueueTiers],
  )

  const acceptRecommendation = useCallback(
    async (candidate: TCandidate, options: { allowChanged?: boolean } = {}) => {
      const item = candidateAcceptItem(config.entitySlug, candidate, options)
      if (!stylebookSlug || !item) return
      setAcceptingRecommendationId(candidate.id)
      setError(null)
      try {
        await finishAccept(await acceptRecommendations(stylebookSlug, [item]))
      } catch (e) {
        setError(e instanceof Error ? e.message : "Failed to accept the recommendation")
      } finally {
        setAcceptingRecommendationId(null)
      }
    },
    [stylebookSlug, config.entitySlug, finishAccept],
  )

  const acceptAllInTier = useCallback(
    async (tier: BulkAcceptTier) => {
      if (!stylebookSlug) return
      setBulkAcceptTier(tier)
      setError(null)
      try {
        const rows: TCandidate[] = []
        let offset = 0
        let hasNext = true
        while (hasNext) {
          const page = await config.api.list(stylebookSlug, projectSlug || undefined, "open", {
            limit: BULK_ACCEPT_PAGE_SIZE,
            offset,
          })
          rows.push(...page.candidates)
          hasNext = page.has_next
          offset += BULK_ACCEPT_PAGE_SIZE
        }
        const items = candidateBulkAcceptItems(config.entitySlug, rows, tier)
        if (items.length > 0) {
          await finishAccept(await acceptRecommendations(stylebookSlug, items))
        }
      } catch (e) {
        setError(e instanceof Error ? e.message : "Failed to accept recommendations")
      } finally {
        setBulkAcceptTier(null)
      }
    },
    [stylebookSlug, projectSlug, config.api, config.entitySlug, finishAccept],
  )

  const toggleExpanded = useCallback(
    async (candidate: TCandidate) => {
      const next = expandedId === candidate.id ? null : candidate.id
      setExpandedId(next)
      if (next === null) return
      if (contextById[next]) return
      setContextLoadingId(next)
      try {
        const ctx = await config.api.getContext(candidate.project_slug, next, 3)
        setContextById((prev) => ({ ...prev, [next]: ctx }))
      } catch (e) {
        setError(e instanceof Error ? e.message : "Failed to load context")
      } finally {
        setContextLoadingId(null)
      }
    },
    [expandedId, contextById, config.api],
  )

  const openLinkModal = useCallback(
    (candidate: TCandidate) => {
      const extras = config.onOpenLinkModal?.(candidate) ?? {
        initialCanonicalId: null as string | null,
        initialSearchQuery: null as string | null | undefined,
      }
      setLinkModalId(candidate.id)
      setLinkModalInitialCanonicalId(extras.initialCanonicalId ?? null)
      setLinkModalSearchQuery(extras.initialSearchQuery ?? null)
    },
    [config],
  )

  const closeLinkModal = useCallback(() => {
    setLinkModalId(null)
    setLinkModalInitialCanonicalId(null)
    setLinkModalSearchQuery(null)
  }, [])

  const openLinkFromNudge = useCallback(() => {
    if (createModalId === null || !createLinkNudge) return
    setLinkModalId(createModalId)
    setLinkModalInitialCanonicalId(createLinkNudge.canonicalId)
    setLinkModalSearchQuery(null)
    closeCreateModal()
  }, [createModalId, createLinkNudge, closeCreateModal])

  const patchCreateDraft = useCallback((patch: Record<string, unknown>) => {
    setCreateDraft((prev) => ({ ...prev, ...patch }))
  }, [])

  return {
    projectSlug,
    reviewProjectSlug,
    stylebookSlug,
    projects,
    projectsLoading,
    projectDisplayName,
    loading,
    listTotal,
    listPage,
    setListPage,
    listHasNext,
    listHasPrev,
    listTotalPages,
    candidates,
    createGroupsOnPage,
    getCandidateCreateDisplayName,
    status,
    setStatus,
    query,
    setQuery,
    typeFilter,
    setTypeFilter,
    orderedTypeFilterOptions,
    acceptingId,
    deferringId,
    linkingSuggestedId,
    clearingRecommendationId,
    acceptingRecommendationId,
    bulkAcceptTier,
    queueTiers,
    linkModalId,
    linkModalInitialCanonicalId,
    linkModalSearchQuery,
    expandedId,
    contextById,
    contextLoadingId,
    createModalId,
    createDraft,
    createModalCandidate,
    createLinkNudge,
    error,
    queueToasts,
    candidateNotes,
    toggleExpanded,
    handleDefer,
    handleClearRecommendation,
    acceptRecommendation,
    acceptAllInTier,
    linkCandidateToSuggestedCanonical,
    openCreateModal,
    closeCreateModal,
    submitCreateFromModal,
    openLinkModal,
    closeLinkModal,
    openLinkFromNudge,
    patchCreateDraft,
    refreshListQuiet,
  }
}
