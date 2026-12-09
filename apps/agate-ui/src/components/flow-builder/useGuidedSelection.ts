import { useMemo } from 'react'
import type { Node } from 'reactflow'

import type { FlowBuilderStep } from '@/lib/flowBuilderSteps'
import { getInvalidFlowNodeIds, type FlowGraphModel } from '@/lib/flowGraphModel'
import { resolveGuidedSelectedNode } from '@/components/flow-builder/guidedFlowModel'

const INVALID_CONNECTION_MESSAGE =
  'The upstream node is incompatible with this node type. Add a compatible node or delete this node to continue.'

/** Derives the selected node and what kind of node it is from the builder state. */
export function useGuidedSelection({
  selectedNodeId,
  activeStep,
  inputNode,
  outputNode,
  scaffoldModel,
}: {
  selectedNodeId: string | null
  activeStep: FlowBuilderStep
  inputNode: Node | null
  outputNode: Node | null
  scaffoldModel: FlowGraphModel | null
}) {
  const selectedNode = useMemo(() => {
    if (!selectedNodeId) return null
    return resolveGuidedSelectedNode(selectedNodeId, activeStep, inputNode, outputNode, scaffoldModel)
  }, [activeStep, selectedNodeId, inputNode, outputNode, scaffoldModel])

  const isMiddleSelected =
    selectedNodeId != null &&
    scaffoldModel?.middleNodes.some((n) => n.id === selectedNodeId) === true

  const isBookendSelected =
    selectedNodeId != null &&
    (selectedNodeId === inputNode?.id ||
      selectedNodeId === outputNode?.id ||
      selectedNodeId === scaffoldModel?.inputNode.id ||
      selectedNodeId === scaffoldModel?.outputNode.id)

  const invalidNodeIds = useMemo(
    () => (scaffoldModel ? getInvalidFlowNodeIds(scaffoldModel) : new Set<string>()),
    [scaffoldModel],
  )
  const invalidConnectionMessage =
    selectedNodeId != null && invalidNodeIds.has(selectedNodeId)
      ? INVALID_CONNECTION_MESSAGE
      : null

  return { selectedNode, isMiddleSelected, isBookendSelected, invalidConnectionMessage }
}
