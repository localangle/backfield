import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import type { Node } from 'reactflow'

import { createGraph, getGraph, updateGraph, type Project } from '@/lib/api'
import { listOrgStylebooks } from '@/lib/core-api'
import { modelToGraphSpec, type FlowGraphModel } from '@/lib/flowGraphModel'
import {
  buildGraphSaveBody,
  buildSaveModel,
  validateDraftSpec,
  type ShowGuidedFlowModal,
  type StylebookRefs,
} from '@/components/flow-builder/guidedFlowModel'

const RUN_INPUT_AUTO_SAVE_DELAY_MS = 1000

async function loadStylebookRefs(organizationId: number | null | undefined) {
  if (organizationId == null) return null
  try {
    const stylebooks = await listOrgStylebooks(organizationId)
    const refs: StylebookRefs = {
      validStylebookIds: new Set(stylebooks.map((sb) => sb.id)),
      defaultStylebookId: stylebooks.find((sb) => sb.is_default)?.id ?? null,
    }
    return refs
  } catch (error) {
    console.warn('Could not load Stylebooks before save:', error)
    return null
  }
}

function warnModal(title: string, description: string) {
  return { title, description, type: 'warning' as const, confirmText: 'OK', onConfirm: () => {} }
}

/**
 * Saving for the flow builder: the full save (create or update), the debounced auto-save of
 * run inputs on the run page, and saving the description from the header.
 */
export function useGuidedFlowSave({
  isRunVariant,
  existingGraphId,
  resolvedFlowProject,
  flowProjectLoading,
  inputNode,
  outputNode,
  scaffoldModel,
  graphDescription,
  setGraphDescription,
  publicRunEnabled,
  resolveGraphNameForSave,
  showModal,
  onSaved,
  onSaveComplete,
}: {
  isRunVariant: boolean
  existingGraphId: string | null
  resolvedFlowProject: Project | null
  flowProjectLoading: boolean
  inputNode: Node | null
  outputNode: Node | null
  scaffoldModel: FlowGraphModel | null
  graphDescription: string
  setGraphDescription: (description: string) => void
  publicRunEnabled: boolean
  resolveGraphNameForSave: () => string
  showModal: ShowGuidedFlowModal
  onSaved?: (graphId: string) => void
  onSaveComplete: () => void
}) {
  const navigate = useNavigate()
  const [saving, setSaving] = useState(false)
  const autoSaveTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  const clearPendingAutoSave = useCallback(() => {
    if (autoSaveTimeoutRef.current) {
      clearTimeout(autoSaveTimeoutRef.current)
      autoSaveTimeoutRef.current = null
    }
  }, [])

  useEffect(() => clearPendingAutoSave, [clearPendingAutoSave])

  const persistRunVariantGraphSpec = useCallback(async (): Promise<void> => {
    if (!isRunVariant || !existingGraphId || !resolvedFlowProject || !inputNode || !outputNode) {
      return
    }
    const draftSpec = modelToGraphSpec(buildSaveModel(inputNode, outputNode, scaffoldModel))
    if (!validateDraftSpec(draftSpec).ok) return
    await updateGraph(
      existingGraphId,
      buildGraphSaveBody({
        draftSpec,
        name: resolveGraphNameForSave(),
        description: graphDescription,
        publicRunEnabled,
        projectId: resolvedFlowProject.id,
        stylebookRefs: null,
      }),
    )
  }, [
    graphDescription,
    publicRunEnabled,
    existingGraphId,
    resolveGraphNameForSave,
    inputNode,
    isRunVariant,
    outputNode,
    resolvedFlowProject,
    scaffoldModel,
  ])

  const scheduleAutoSaveForRun = useCallback(() => {
    if (!isRunVariant || !existingGraphId) return
    clearPendingAutoSave()
    autoSaveTimeoutRef.current = setTimeout(() => {
      autoSaveTimeoutRef.current = null
      void persistRunVariantGraphSpec().catch((error) => {
        console.error('Failed to auto-save flow inputs:', error)
      })
    }, RUN_INPUT_AUTO_SAVE_DELAY_MS)
  }, [clearPendingAutoSave, existingGraphId, isRunVariant, persistRunVariantGraphSpec])

  const handleSave = useCallback(
    async (options?: { stayInEditMode?: boolean }): Promise<boolean> => {
      if (!inputNode || !outputNode) {
        showModal(
          warnModal(
            'Flow not ready to save',
            'Choose where content comes in and where results are saved before saving.',
          ),
        )
        return false
      }

      const draftSpec = modelToGraphSpec(buildSaveModel(inputNode, outputNode, scaffoldModel))
      const validation = validateDraftSpec(draftSpec)
      if (!validation.ok) {
        showModal({
          title: validation.title,
          description: validation.description,
          type: validation.severity,
          confirmText: 'OK',
          onConfirm: () => {},
        })
        return false
      }

      if (flowProjectLoading) {
        showModal(
          warnModal(
            'Still loading',
            'Project details for this flow are still loading. Try again in a moment.',
          ),
        )
        return false
      }

      if (!resolvedFlowProject) {
        showModal(
          warnModal(
            'No project for this flow',
            'Could not determine which project this flow belongs to. Open the flow from a project or try reloading the page.',
          ),
        )
        return false
      }

      try {
        setSaving(true)
        const stylebookRefs = await loadStylebookRefs(resolvedFlowProject.organization_id)
        const body = buildGraphSaveBody({
          draftSpec,
          name: resolveGraphNameForSave(),
          description: graphDescription,
          publicRunEnabled,
          projectId: resolvedFlowProject.id,
          stylebookRefs,
        })

        let savedGraphId: string
        if (existingGraphId) {
          await updateGraph(existingGraphId, body)
          if (options?.stayInEditMode) return true
          savedGraphId = existingGraphId
        } else {
          savedGraphId = (await createGraph(body)).id
        }
        if (onSaved) {
          onSaved(savedGraphId)
        } else {
          navigate(`/flow/${savedGraphId}`)
        }
        onSaveComplete()
        return true
      } catch (error) {
        console.error('Failed to save graph:', error)
        showModal({
          title: 'Save failed',
          description: 'Failed to save flow. Please check the console for details and try again.',
          type: 'error',
          confirmText: 'OK',
          onConfirm: () => {},
        })
        return false
      } finally {
        setSaving(false)
      }
    },
    [
      inputNode,
      outputNode,
      scaffoldModel,
      graphDescription,
      publicRunEnabled,
      resolveGraphNameForSave,
      existingGraphId,
      flowProjectLoading,
      resolvedFlowProject,
      navigate,
      showModal,
      onSaved,
      onSaveComplete,
    ],
  )

  const flushRunInputs = useCallback(async (): Promise<boolean> => {
    clearPendingAutoSave()
    return handleSave({ stayInEditMode: true })
  }, [clearPendingAutoSave, handleSave])

  const saveDescription = useCallback(
    async (nextDescription: string) => {
      setGraphDescription(nextDescription)
      if (!existingGraphId || !resolvedFlowProject) return
      const current = await getGraph(existingGraphId)
      await updateGraph(existingGraphId, {
        name: current.name,
        description: nextDescription,
        public_run_enabled: current.public_run_enabled,
        project_id: resolvedFlowProject.id,
        spec: current.spec,
      })
    },
    [existingGraphId, resolvedFlowProject, setGraphDescription],
  )

  return { saving, handleSave, scheduleAutoSaveForRun, flushRunInputs, saveDescription }
}
