import { useCallback, useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from 'react'

import { useAppMessage } from '@/components/AppMessageProvider'
import { GUIDED_NODE_EXIT_MS } from '@/components/flow-builder/GuidedFlowCanvas'
import { deleteMiddleNode, type FlowGraphModel } from '@/lib/flowGraphModel'
import { nodeMetadata } from '@/nodes/registry'

/**
 * Removing a middle node after confirmation. The node plays its exit animation first and is
 * dropped from the model once the animation finishes.
 */
export function useMiddleNodeDeletion({
  scaffoldModel,
  setScaffoldModel,
  onDeleteStart,
  forgetPanelNode,
}: {
  scaffoldModel: FlowGraphModel | null
  setScaffoldModel: Dispatch<SetStateAction<FlowGraphModel | null>>
  onDeleteStart: () => void
  forgetPanelNode: (nodeId: string) => void
}) {
  const { showConfirm } = useAppMessage()
  const [exitingNodeIds, setExitingNodeIds] = useState<Set<string>>(new Set())
  const deleteAnimationTimersRef = useRef(new Map<string, ReturnType<typeof window.setTimeout>>())

  useEffect(
    () => () => {
      for (const timer of deleteAnimationTimersRef.current.values()) {
        window.clearTimeout(timer)
      }
      deleteAnimationTimersRef.current.clear()
    },
    [],
  )

  const finishDelete = useCallback(
    (nodeId: string) => {
      deleteAnimationTimersRef.current.delete(nodeId)
      setScaffoldModel((current) => {
        if (!current?.middleNodes.some((node) => node.id === nodeId)) return current
        return deleteMiddleNode(current, nodeId)
      })
      forgetPanelNode(nodeId)
      setExitingNodeIds((prev) => {
        const next = new Set(prev)
        next.delete(nodeId)
        return next
      })
    },
    [forgetPanelNode, setScaffoldModel],
  )

  const handleDeleteMiddleNode = useCallback(
    (nodeId: string) => {
      void (async () => {
        if (exitingNodeIds.has(nodeId)) return
        const node = scaffoldModel?.middleNodes.find((n) => n.id === nodeId)
        const label = nodeMetadata.find((m) => m.type === node?.type)?.label ?? 'this step'
        const ok = await showConfirm(
          `Remove ${label} from this flow? Any steps after it on the same branch will stay connected.`,
          {
            title: 'Remove step',
            confirmLabel: 'Remove',
            destructive: true,
          },
        )
        if (!ok || !scaffoldModel) return
        setExitingNodeIds((prev) => new Set(prev).add(nodeId))
        onDeleteStart()
        const timer = window.setTimeout(() => finishDelete(nodeId), GUIDED_NODE_EXIT_MS)
        deleteAnimationTimersRef.current.set(nodeId, timer)
      })()
    },
    [exitingNodeIds, finishDelete, onDeleteStart, scaffoldModel, showConfirm],
  )

  const deletableNodeIds = useMemo(
    () =>
      new Set(
        scaffoldModel?.middleNodes
          .filter((node) => !exitingNodeIds.has(node.id))
          .map((node) => node.id) ?? [],
      ),
    [exitingNodeIds, scaffoldModel],
  )

  return { exitingNodeIds, deletableNodeIds, handleDeleteMiddleNode }
}
