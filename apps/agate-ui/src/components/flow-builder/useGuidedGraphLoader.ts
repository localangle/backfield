import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'

import { getGraph, getProject, type Graph, type Project } from '@/lib/api'
import { listOrgStylebooks } from '@/lib/core-api'
import { hydrateFromSpec, type FlowGraphModel } from '@/lib/flowGraphModel'
import {
  sanitizeModelStylebookRefs,
  type ShowGuidedFlowModal,
} from '@/components/flow-builder/guidedFlowModel'

export type LoadedGuidedGraph = {
  graph: Graph
  project: Project
  model: FlowGraphModel
}

async function withValidStylebookRefs(
  model: FlowGraphModel,
  organizationId: number | null | undefined,
): Promise<FlowGraphModel> {
  if (organizationId == null) return model
  try {
    const stylebooks = await listOrgStylebooks(organizationId)
    return sanitizeModelStylebookRefs(model, {
      validStylebookIds: new Set(stylebooks.map((sb) => sb.id)),
      defaultStylebookId: stylebooks.find((sb) => sb.is_default)?.id ?? null,
    })
  } catch (error) {
    console.warn('Could not sanitize stale Stylebook references on load:', error)
    return model
  }
}

/**
 * Loads an existing graph into the builder. Stale Stylebook references are replaced with
 * the organization default; an unreadable spec shows an error and returns home.
 */
export function useGuidedGraphLoader({
  graphId,
  showModal,
  setFlowProjectLoading,
  onLoaded,
}: {
  graphId: string | undefined
  showModal: ShowGuidedFlowModal
  setFlowProjectLoading: (loading: boolean) => void
  onLoaded: (loaded: LoadedGuidedGraph) => void
}): boolean {
  const navigate = useNavigate()
  const [graphLoading, setGraphLoading] = useState(false)

  useEffect(() => {
    if (!graphId) return
    let cancelled = false
    void (async () => {
      setGraphLoading(true)
      setFlowProjectLoading(true)
      try {
        const graph = await getGraph(graphId)
        if (cancelled) return
        const project = await getProject(graph.project_id)
        if (cancelled) return

        const hydrated = hydrateFromSpec(graph.spec)
        if (!hydrated.ok) {
          showModal({
            title: hydrated.title,
            description: hydrated.description,
            type: 'error',
            confirmText: 'OK',
            onConfirm: () => navigate('/'),
          })
          return
        }

        const model = await withValidStylebookRefs(hydrated.model, project.organization_id)
        onLoaded({ graph, project, model })
      } catch (error) {
        console.error('Failed to load graph:', error)
        if (!cancelled) navigate('/')
      } finally {
        if (!cancelled) {
          setGraphLoading(false)
          setFlowProjectLoading(false)
        }
      }
    })()
    return () => {
      cancelled = true
    }
  }, [graphId, navigate, showModal, setFlowProjectLoading, onLoaded])

  return graphLoading
}
