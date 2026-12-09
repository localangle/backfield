import { useCallback, useMemo, useRef, useState, type Dispatch, type SetStateAction } from 'react'

import type { AddNodeChooserAnchorRect } from '@/components/flow-builder/AddNodeChooser'
import { getMiddleNodeDefaultData } from '@/lib/flowBuilderDefaults'
import { getBranchAncestry, getNodeById, type FlowGraphModel } from '@/lib/flowGraphModel'
import { getCompatibleInsertNodes, getCompatibleNextNodes } from '@/lib/nodeCompatibility'
import {
  capturePreAddLayout,
  insertNewMiddleNode,
  nextNodeId,
  type AddNodeInsertionEdge,
  type PreAddLayoutSnapshot,
} from '@/components/flow-builder/guidedFlowModel'

const NO_COMPATIBLE_NODES: ReturnType<typeof getCompatibleNextNodes> = {
  enabled: [],
  disabled: [],
}

function copyAnchorRect(anchorRect: AddNodeChooserAnchorRect): AddNodeChooserAnchorRect {
  return {
    top: anchorRect.top,
    right: anchorRect.right,
    bottom: anchorRect.bottom,
    left: anchorRect.left,
  }
}

/**
 * The add-node chooser on the scaffold step: where the new node goes (after a parent or
 * into an edge), which node types fit there, and inserting the chosen type. The layout is
 * captured before each add so cancelling the new node can restore it.
 */
export function useAddNodeInsertion({
  scaffoldModel,
  setScaffoldModel,
  configureGateActive,
  projectModelCapabilities,
  onNodeAdded,
}: {
  scaffoldModel: FlowGraphModel | null
  setScaffoldModel: Dispatch<SetStateAction<FlowGraphModel | null>>
  configureGateActive: boolean
  projectModelCapabilities: Record<string, boolean> | undefined
  onNodeAdded: (nodeId: string) => void
}) {
  const [addChooserOpen, setAddChooserOpen] = useState(false)
  const [addFromParentId, setAddFromParentId] = useState<string | null>(null)
  const [addIntoEdge, setAddIntoEdge] = useState<AddNodeInsertionEdge | null>(null)
  const [addChooserAnchor, setAddChooserAnchor] = useState<AddNodeChooserAnchorRect | null>(null)
  const preAddLayoutSnapshotRef = useRef<PreAddLayoutSnapshot | null>(null)

  const closeAddChooser = useCallback(() => {
    setAddChooserOpen(false)
    setAddChooserAnchor(null)
    setAddFromParentId(null)
    setAddIntoEdge(null)
  }, [])

  const handleAddChooserOpenChange = useCallback(
    (open: boolean) => {
      if (open) {
        setAddChooserOpen(true)
      } else {
        closeAddChooser()
      }
    },
    [closeAddChooser],
  )

  const handleAddNodeClick = useCallback(
    (parentNodeId: string, anchorRect: AddNodeChooserAnchorRect) => {
      if (configureGateActive) return
      setAddFromParentId(parentNodeId)
      setAddIntoEdge(null)
      setAddChooserAnchor(copyAnchorRect(anchorRect))
      setAddChooserOpen(true)
    },
    [configureGateActive],
  )

  const handleAddEdgeClick = useCallback(
    (sourceId: string, targetId: string, anchorRect: AddNodeChooserAnchorRect) => {
      if (configureGateActive) return
      setAddFromParentId(null)
      setAddIntoEdge({ sourceId, targetId })
      setAddChooserAnchor(copyAnchorRect(anchorRect))
      setAddChooserOpen(true)
    },
    [configureGateActive],
  )

  const existingNodeTypes = useMemo(() => {
    if (!scaffoldModel) return [] as string[]
    return [
      scaffoldModel.inputNode.type,
      scaffoldModel.outputNode.type,
      ...scaffoldModel.middleNodes.map((node) => node.type),
    ].filter((type): type is string => typeof type === 'string' && type.length > 0)
  }, [scaffoldModel])

  const addNodeCompatibility = useMemo(() => {
    if (!scaffoldModel) return NO_COMPATIBLE_NODES
    const compatibilityOptions = { projectModelCapabilities, existingNodeTypes }
    if (addIntoEdge) {
      const source = getNodeById(scaffoldModel, addIntoEdge.sourceId)
      const target = getNodeById(scaffoldModel, addIntoEdge.targetId)
      if (!source?.type || !target?.type) return NO_COMPATIBLE_NODES
      return getCompatibleInsertNodes(
        source.type,
        target.type,
        getBranchAncestry(scaffoldModel, addIntoEdge.sourceId),
        compatibilityOptions,
      )
    }
    if (!addFromParentId) return NO_COMPATIBLE_NODES
    const parent = getNodeById(scaffoldModel, addFromParentId)
    if (!parent?.type) return NO_COMPATIBLE_NODES
    return getCompatibleNextNodes(
      parent.type,
      getBranchAncestry(scaffoldModel, addFromParentId),
      compatibilityOptions,
    )
  }, [addFromParentId, addIntoEdge, existingNodeTypes, scaffoldModel, projectModelCapabilities])

  const handleAddNodeTypeSelect = useCallback(
    (type: string) => {
      if (!scaffoldModel) return
      preAddLayoutSnapshotRef.current = capturePreAddLayout(scaffoldModel)
      const newNode = { id: nextNodeId(), type, data: getMiddleNodeDefaultData(type) }
      const target = { addIntoEdge, addFromParentId }
      setScaffoldModel((model) =>
        model ? (insertNewMiddleNode(model, newNode, target) ?? model) : model,
      )
      onNodeAdded(newNode.id)
      closeAddChooser()
    },
    [addFromParentId, addIntoEdge, closeAddChooser, onNodeAdded, scaffoldModel, setScaffoldModel],
  )

  /** Return and clear the layout captured before the most recent add. */
  const takePreAddLayout = useCallback((): PreAddLayoutSnapshot | null => {
    const snapshot = preAddLayoutSnapshotRef.current
    preAddLayoutSnapshotRef.current = null
    return snapshot
  }, [])

  return {
    addChooserOpen,
    addChooserAnchor,
    addNodeCompatibility,
    closeAddChooser,
    handleAddChooserOpenChange,
    handleAddNodeClick,
    handleAddEdgeClick,
    handleAddNodeTypeSelect,
    takePreAddLayout,
  }
}
