import { useCallback, type Dispatch, type SetStateAction } from 'react'
import type { Node } from 'reactflow'

import type { FlowBuilderStep } from '@/lib/flowBuilderSteps'
import { toReactFlowNodes, updateMiddleNode, type FlowGraphModel } from '@/lib/flowGraphModel'

type NodeListUpdate = Node[] | ((nodes: Node[]) => Node[])

/**
 * The ``setNodes`` handed to node panels. Panels edit React Flow nodes; this writes their
 * data back to the bookends and the scaffold model and reports which nodes changed.
 */
export function useGuidedNodeUpdates({
  activeStep,
  scaffoldModel,
  inputNode,
  outputNode,
  setInputNode,
  setOutputNode,
  setScaffoldModel,
  onNodeDataChanged,
}: {
  activeStep: FlowBuilderStep
  scaffoldModel: FlowGraphModel | null
  inputNode: Node | null
  outputNode: Node | null
  setInputNode: Dispatch<SetStateAction<Node | null>>
  setOutputNode: Dispatch<SetStateAction<Node | null>>
  setScaffoldModel: Dispatch<SetStateAction<FlowGraphModel | null>>
  onNodeDataChanged: (nodeId: string, nodeType: string | undefined) => void
}) {
  const updateScaffoldNodes = useCallback(
    (model: FlowGraphModel, updater: NodeListUpdate) => {
      const reactNodes: Node[] = toReactFlowNodes(model).map((node) => ({
        id: node.id,
        type: node.type,
        position: node.position ?? { x: 0, y: 0 },
        data: node.data,
      }))
      const list = typeof updater === 'function' ? updater(reactNodes) : updater
      const previousById = new Map(reactNodes.map((node) => [node.id, node]))
      let nextModel = model
      for (const n of list) {
        if (previousById.get(n.id)?.data !== n.data) onNodeDataChanged(n.id, n.type)
        const data = n.data as Record<string, unknown>
        if (n.id === model.inputNode.id) {
          setInputNode((prev) => (prev ? { ...prev, data: n.data } : prev))
          nextModel = { ...nextModel, inputNode: { ...nextModel.inputNode, data } }
        } else if (n.id === model.outputNode.id) {
          setOutputNode((prev) => (prev ? { ...prev, data: n.data } : prev))
          nextModel = { ...nextModel, outputNode: { ...nextModel.outputNode, data } }
        } else {
          nextModel = updateMiddleNode(nextModel, n.id, (node) => ({ ...node, data }))
        }
      }
      setScaffoldModel(nextModel)
    },
    [onNodeDataChanged, setInputNode, setOutputNode, setScaffoldModel],
  )

  const updateBookendNodes = useCallback(
    (updater: NodeListUpdate) => {
      const current = [inputNode, outputNode].filter((n): n is Node => n != null)
      const list = typeof updater === 'function' ? updater(current) : updater
      const previousById = new Map(current.map((node) => [node.id, node]))
      let nextInput = inputNode
      let nextOutput = outputNode
      for (const n of list) {
        if (previousById.get(n.id)?.data !== n.data) onNodeDataChanged(n.id, n.type)
        if (inputNode?.id === n.id) nextInput = n
        if (outputNode?.id === n.id) nextOutput = n
      }
      if (nextInput && nextInput !== inputNode) setInputNode(nextInput)
      if (nextOutput && nextOutput !== outputNode) setOutputNode(nextOutput)

      if (!scaffoldModel) return
      setScaffoldModel((model) => {
        if (!model) return model
        let next = model
        if (nextInput && model.inputNode.id === nextInput.id) {
          const data = nextInput.data as Record<string, unknown>
          if (model.inputNode.data !== data) {
            next = { ...next, inputNode: { ...next.inputNode, data } }
          }
        }
        if (nextOutput && model.outputNode.id === nextOutput.id) {
          const data = nextOutput.data as Record<string, unknown>
          if (model.outputNode.data !== data) {
            next = { ...next, outputNode: { ...next.outputNode, data } }
          }
        }
        return next
      })
    },
    [inputNode, onNodeDataChanged, outputNode, scaffoldModel, setInputNode, setOutputNode, setScaffoldModel],
  )

  return useCallback(
    (updater: NodeListUpdate) => {
      if (activeStep === 'scaffold' && scaffoldModel) {
        updateScaffoldNodes(scaffoldModel, updater)
      } else {
        updateBookendNodes(updater)
      }
    },
    [activeStep, scaffoldModel, updateBookendNodes, updateScaffoldNodes],
  )
}
