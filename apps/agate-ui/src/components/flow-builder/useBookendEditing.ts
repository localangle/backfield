import { useCallback, useState, type Dispatch, type SetStateAction } from 'react'
import type { Node } from 'reactflow'

import { getInputBookendDefaultData, getOutputBookendDefaultData } from '@/lib/flowBuilderDefaults'
import type { FlowBuilderStep } from '@/lib/flowBuilderSteps'
import {
  applyLayoutToModel,
  canReplaceInputBookend,
  canReplaceOutputBookend,
  clearMiddleNodes,
  createFlowGraphModel,
  replaceInputBookend,
  replaceOutputBookend,
  type FlowGraphModel,
} from '@/lib/flowGraphModel'
import { INPUT_BOOKEND_TYPES, OUTPUT_BOOKEND_TYPES } from '@/lib/flowValidation'
import {
  clearCompletedStepsFrom,
  nextNodeId,
  type ShowGuidedFlowModal,
} from '@/components/flow-builder/guidedFlowModel'

export type BookendKind = 'input' | 'output'

/**
 * Choosing, swapping, and clearing the flow's source (input) and destination (output).
 * Once the flow has steps, a swap keeps them when the new type is compatible; before that,
 * choosing a bookend resets the steps that depend on it.
 */
export function useBookendEditing({
  inputNode,
  outputNode,
  scaffoldModel,
  setInputNode,
  setOutputNode,
  setScaffoldModel,
  setSelectedNodeId,
  setConfigureGateActive,
  setActiveStep,
  setCompletedSteps,
  dismissActiveNodePanel,
  showModal,
}: {
  inputNode: Node | null
  outputNode: Node | null
  scaffoldModel: FlowGraphModel | null
  setInputNode: Dispatch<SetStateAction<Node | null>>
  setOutputNode: Dispatch<SetStateAction<Node | null>>
  setScaffoldModel: Dispatch<SetStateAction<FlowGraphModel | null>>
  setSelectedNodeId: (nodeId: string | null) => void
  setConfigureGateActive: (active: boolean) => void
  setActiveStep: (step: FlowBuilderStep) => void
  setCompletedSteps: Dispatch<SetStateAction<Set<FlowBuilderStep>>>
  dismissActiveNodePanel: () => void
  showModal: ShowGuidedFlowModal
}) {
  const [bookendSwapOpen, setBookendSwapOpen] = useState(false)
  const [bookendSwapKind, setBookendSwapKind] = useState<BookendKind>('input')

  const applyBookendSwap = useCallback(
    (kind: BookendKind, type: string, options?: { activeStepAfter?: FlowBuilderStep }) => {
      const isInput = kind === 'input'
      const allowedTypes = isInput ? INPUT_BOOKEND_TYPES : OUTPUT_BOOKEND_TYPES
      if (!(allowedTypes as readonly string[]).includes(type)) return

      const currentBookend = isInput ? inputNode : outputNode
      const otherBookend = isInput ? outputNode : inputNode
      const setCurrentBookend = isInput ? setInputNode : setOutputNode

      const id = currentBookend?.id ?? nextNodeId()
      const data = (
        isInput ? getInputBookendDefaultData(type) : getOutputBookendDefaultData(type)
      ) as Record<string, unknown>
      const node: Node = { id, type, data, position: currentBookend?.position ?? { x: 0, y: 0 } }

      if (scaffoldModel && inputNode && outputNode) {
        if (currentBookend?.type === type) {
          setSelectedNodeId(id)
          return
        }
        const check = isInput
          ? canReplaceInputBookend(scaffoldModel, type)
          : canReplaceOutputBookend(scaffoldModel, type)
        if (!check.ok) {
          showModal({
            title: isInput ? 'Cannot change source' : 'Cannot change destination',
            description: check.reason,
            type: 'warning',
            confirmText: 'OK',
            onConfirm: () => {},
          })
          return
        }
        setCurrentBookend(node)
        setScaffoldModel((current) =>
          current
            ? applyLayoutToModel(
                isInput
                  ? replaceInputBookend(current, { type, data })
                  : replaceOutputBookend(current, { type, data }),
                { relayoutBookends: false },
              )
            : current,
        )
        setSelectedNodeId(id)
        setConfigureGateActive(true)
        if (options?.activeStepAfter) setActiveStep(options.activeStepAfter)
        return
      }

      setCurrentBookend(node)
      setSelectedNodeId(id)
      setConfigureGateActive(true)
      setActiveStep(kind)

      if (!otherBookend) {
        setScaffoldModel(null)
        setCompletedSteps(clearCompletedStepsFrom(kind))
        return
      }

      const newBookend = { id, type, data }
      const existingBookend = {
        id: otherBookend.id,
        type: otherBookend.type ?? (isInput ? 'Output' : 'TextInput'),
        data: otherBookend.data as Record<string, unknown>,
      }
      const inputBookend = isInput ? newBookend : existingBookend
      const outputBookend = isInput ? existingBookend : newBookend
      setScaffoldModel((current) =>
        applyLayoutToModel(
          clearMiddleNodes({
            ...(current ?? createFlowGraphModel(inputBookend, outputBookend)),
            inputNode: inputBookend,
            outputNode: outputBookend,
          }),
          { relayoutBookends: true },
        ),
      )
      if (isInput) {
        setCompletedSteps((prev) => new Set(prev).add('input'))
      }
    },
    [
      inputNode,
      outputNode,
      scaffoldModel,
      setActiveStep,
      setCompletedSteps,
      setConfigureGateActive,
      setInputNode,
      setOutputNode,
      setScaffoldModel,
      setSelectedNodeId,
      showModal,
    ],
  )

  const handleBookendSwapSelect = useCallback(
    (type: string) => {
      applyBookendSwap(bookendSwapKind, type, { activeStepAfter: 'scaffold' })
    },
    [applyBookendSwap, bookendSwapKind],
  )

  /** Clear the chosen bookend (the input clears both) and reopen its step and later ones. */
  const resetBookend = useCallback(
    (kind: BookendKind) => {
      if (kind === 'input') setInputNode(null)
      setOutputNode(null)
      setScaffoldModel(null)
      dismissActiveNodePanel()
      setCompletedSteps(clearCompletedStepsFrom(kind))
    },
    [dismissActiveNodePanel, setCompletedSteps, setInputNode, setOutputNode, setScaffoldModel],
  )

  /** Swap a bookend from the canvas: a type dialog once the flow has steps, else start over. */
  const changeBookend = useCallback(
    (kind: BookendKind) => {
      if (inputNode && outputNode && scaffoldModel) {
        setBookendSwapKind(kind)
        setBookendSwapOpen(true)
        return
      }
      resetBookend(kind)
      setActiveStep(kind)
    },
    [inputNode, outputNode, scaffoldModel, resetBookend, setActiveStep],
  )

  return {
    applyBookendSwap,
    resetBookend,
    changeBookend,
    bookendSwapOpen,
    setBookendSwapOpen,
    bookendSwapKind,
    handleBookendSwapSelect,
  }
}
