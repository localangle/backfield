import { useCallback, useEffect, useMemo, useState } from 'react'

import { getProject, listProjects, type Project } from '@/lib/api'
import {
  fetchProjectEffectiveAiModels,
  listMyWorkspaces,
  type WorkspaceWithProjects,
} from '@/lib/core-api'

/**
 * Project context for the flow builder: the flow's project and workspace, the project's AI
 * model capabilities, and the graph context handed to node panels. New flows resolve the
 * project from the ``project`` query param; existing flows set it when the graph loads.
 */
export function useGuidedFlowProject({
  routeGraphId,
  searchParams,
  publicRunEnabled,
  setPublicRunEnabled,
}: {
  routeGraphId: string | undefined
  searchParams: URLSearchParams
  publicRunEnabled: boolean
  setPublicRunEnabled: (enabled: boolean) => void
}) {
  const [resolvedFlowProject, setResolvedFlowProject] = useState<Project | null>(null)
  const [flowWorkspace, setFlowWorkspace] = useState<WorkspaceWithProjects | null>(null)
  const [flowProjectLoading, setFlowProjectLoading] = useState(false)
  const [projectModelCapabilities, setProjectModelCapabilities] = useState<
    Record<string, boolean> | undefined
  >(undefined)
  const flowProjectId = resolvedFlowProject?.id ?? null

  useEffect(() => {
    if (routeGraphId) return
    let cancelled = false
    void (async () => {
      setFlowProjectLoading(true)
      try {
        const list = await listProjects()
        if (cancelled) return
        const q = searchParams.get('project')
        const pick =
          (q &&
            (list.find((p) => p.slug === q) ?? list.find((p) => p.id.toString() === q))) ??
          list.find((p) => p.slug === 'general') ??
          list[0] ??
          null
        if (!pick) {
          setResolvedFlowProject(null)
          return
        }
        const full = await getProject(pick.id)
        if (!cancelled) setResolvedFlowProject(full)
      } catch (error) {
        console.error('Failed to resolve flow project:', error)
        if (!cancelled) setResolvedFlowProject(null)
      } finally {
        if (!cancelled) setFlowProjectLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [searchParams, routeGraphId])

  useEffect(() => {
    if (resolvedFlowProject?.workspace_id == null) {
      setFlowWorkspace(null)
      return
    }
    let cancelled = false
    void listMyWorkspaces()
      .then((rows) => {
        if (!cancelled) {
          setFlowWorkspace(rows.find((row) => row.id === resolvedFlowProject.workspace_id) ?? null)
        }
      })
      .catch(() => {
        if (!cancelled) setFlowWorkspace(null)
      })
    return () => {
      cancelled = true
    }
  }, [resolvedFlowProject?.workspace_id])

  const fetchProjectAiModels = useCallback(
    async (capabilities: string[]) => {
      if (flowProjectId == null) return []
      const rows = await fetchProjectEffectiveAiModels(flowProjectId, capabilities)
      return rows.map((r) => ({
        label:
          typeof r.name === 'string' && r.name.trim() !== ''
            ? r.name.trim()
            : String(r.provider_model_id ?? ''),
        providerModelId: r.provider_model_id,
        configId: r.id,
      }))
    },
    [flowProjectId],
  )

  useEffect(() => {
    if (flowProjectId == null) {
      setProjectModelCapabilities(undefined)
      return
    }
    let cancelled = false
    void Promise.all([
      fetchProjectAiModels(['embedding']),
      fetchProjectAiModels(['text', 'json']),
      fetchProjectAiModels(['decision']),
    ])
      .then(([embeddingRows, generativeRows, decisionRows]) => {
        if (!cancelled) {
          setProjectModelCapabilities({
            embedding: embeddingRows.length > 0,
            generative: generativeRows.length > 0,
            decision: decisionRows.length > 0,
          })
        }
      })
      .catch(() => {
        if (!cancelled) {
          setProjectModelCapabilities({
            embedding: false,
            generative: false,
            decision: false,
          })
        }
      })
    return () => {
      cancelled = true
    }
  }, [flowProjectId, fetchProjectAiModels])

  const graphContext = useMemo(() => {
    if (flowProjectLoading) {
      return {
        organizationId: null as number | null,
        projectId: null as number | null,
        flowProjectLoading: true,
      }
    }
    const p = resolvedFlowProject
    if (!p) {
      return {
        organizationId: null as number | null,
        projectId: null as number | null,
        flowProjectLoading: false,
      }
    }
    return {
      organizationId: p.organization_id ?? null,
      projectId: p.id ?? null,
      flowProjectLoading: false,
      fetchProjectAiModels: flowProjectId != null ? fetchProjectAiModels : undefined,
      publicRunEnabled,
      onPublicRunEnabledChange: setPublicRunEnabled,
    }
  }, [
    resolvedFlowProject,
    flowProjectLoading,
    flowProjectId,
    fetchProjectAiModels,
    publicRunEnabled,
    setPublicRunEnabled,
  ])

  return {
    resolvedFlowProject,
    setResolvedFlowProject,
    flowWorkspace,
    flowProjectLoading,
    setFlowProjectLoading,
    projectModelCapabilities,
    graphContext,
  }
}
