import type { Node } from 'reactflow'

import type { GraphCreate } from '@/lib/api'
import {
  addSiblingBranch,
  applyLayoutToModel,
  createFlowGraphModel,
  deleteMiddleNode,
  insertBetween,
  insertInputAdjacentNode,
  insertRewiringAfter,
  modelToGraphSpec,
  type FlowGraphModel,
  type FlowGraphNode,
} from '@/lib/flowGraphModel'
import type { FlowBuilderStep } from '@/lib/flowBuilderSteps'
import {
  paramsForGraphSave,
  sanitizeNodeStylebookRef,
  validateGraphForSave,
} from '@/lib/flowValidation'
import { DOCUMENT_CHUNKER_TYPE, PROCESSING_GUARD_TYPE } from '@/lib/nodeCompatibility'
import { nodeOutputLookupFromReactFlow } from '@/lib/nodeOutputs'

export type GuidedFlowModalConfig = {
  title: string
  description: string
  type: 'info' | 'warning' | 'error' | 'success'
  confirmText?: string
  onConfirm: () => void
}

export type ShowGuidedFlowModal = (config: GuidedFlowModalConfig) => void

export type AddNodeInsertionEdge = {
  sourceId: string
  targetId: string
}

/** Positions captured before adding a node so Cancel can put the layout back. */
export type PreAddLayoutSnapshot = {
  outputPosition?: { x: number; y: number }
  middlePositions: Map<string, { x: number; y: number }>
}

export type StylebookRefs = {
  validStylebookIds: ReadonlySet<number>
  defaultStylebookId: number | null
}

type DraftGraphSpec = ReturnType<typeof modelToGraphSpec>

let nodeIdCounter = 0

export function nextNodeId(): string {
  return `node-${nodeIdCounter++}`
}

export function syncNodeIdCounter(nodes: Array<{ id: string }>): void {
  let maxIdx = 0
  for (const node of nodes) {
    const match = /^node-(\d+)$/.exec(node.id)
    if (match) maxIdx = Math.max(maxIdx, parseInt(match[1], 10) + 1)
  }
  nodeIdCounter = maxIdx
}

export function buildSaveModel(
  inputNode: Node,
  outputNode: Node,
  scaffoldModel: FlowGraphModel | null,
): FlowGraphModel {
  const inputBookend = {
    id: inputNode.id,
    type: inputNode.type ?? 'TextInput',
    data: inputNode.data as Record<string, unknown>,
    position: scaffoldModel?.inputNode.position,
  }
  const outputBookend = {
    id: outputNode.id,
    type: outputNode.type ?? 'Output',
    data: outputNode.data as Record<string, unknown>,
    position: scaffoldModel?.outputNode.position,
  }
  const base = scaffoldModel ?? createFlowGraphModel(inputBookend, outputBookend)
  return applyLayoutToModel({
    ...base,
    inputNode: { ...base.inputNode, ...inputBookend },
    outputNode: { ...base.outputNode, ...outputBookend },
  })
}

export function validateDraftSpec(draftSpec: DraftGraphSpec) {
  return validateGraphForSave({
    nodes: draftSpec.nodes.map((node) => ({
      id: node.id,
      type: node.type,
      data: node.params,
    })),
    edges: draftSpec.edges,
  })
}

/** Request body for create/update graph; Stylebook refs are sanitized when provided. */
export function buildGraphSaveBody({
  draftSpec,
  name,
  description,
  publicRunEnabled,
  projectId,
  stylebookRefs,
}: {
  draftSpec: DraftGraphSpec
  name: string
  description: string
  publicRunEnabled: boolean
  projectId: number
  stylebookRefs: StylebookRefs | null
}): GraphCreate {
  return {
    name,
    description: description.trim(),
    public_run_enabled: publicRunEnabled,
    project_id: projectId,
    spec: {
      name: name.toLowerCase().replace(/\s+/g, '_'),
      nodes: draftSpec.nodes.map((node) => {
        const baseParams = paramsForGraphSave(
          { id: node.id, type: node.type, data: node.params },
          { publicRunEnabled },
        )
        const params = stylebookRefs
          ? sanitizeNodeStylebookRef(
              node.type,
              baseParams,
              stylebookRefs.validStylebookIds,
              stylebookRefs.defaultStylebookId,
            )
          : baseParams
        return { id: node.id, type: node.type, params, position: node.position }
      }),
      edges: draftSpec.edges,
    },
  }
}

export function sanitizeModelStylebookRefs(
  model: FlowGraphModel,
  { validStylebookIds, defaultStylebookId }: StylebookRefs,
): FlowGraphModel {
  const sanitizeNode = (node: FlowGraphNode): FlowGraphNode => ({
    ...node,
    data: sanitizeNodeStylebookRef(
      node.type,
      node.data ?? {},
      validStylebookIds,
      defaultStylebookId,
    ),
  })
  return {
    ...model,
    inputNode: sanitizeNode(model.inputNode),
    outputNode: sanitizeNode(model.outputNode),
    middleNodes: model.middleNodes.map(sanitizeNode),
  }
}

export function buildNodeOutputLookupSpec(model: FlowGraphModel) {
  const spec = modelToGraphSpec(model)
  const flowNodes = spec.nodes.map((node) => ({
    id: node.id,
    type: node.type,
    position: node.position,
    data: node.params,
  }))
  const flowEdges = spec.edges.map((edge, index) => ({
    id: `edge-${index}`,
    source: edge.source,
    target: edge.target,
    sourceHandle: edge.sourceHandle ?? undefined,
    targetHandle: edge.targetHandle ?? undefined,
  }))
  return nodeOutputLookupFromReactFlow(flowNodes, flowEdges)
}

export function toReactFlowBookend(node: {
  id: string
  type?: string
  data?: Record<string, unknown>
  position?: { x: number; y: number }
}): Node {
  return {
    id: node.id,
    type: node.type,
    position: node.position ?? { x: 0, y: 0 },
    data: node.data ?? {},
  }
}

export function flowGraphNodeToPanelNode(
  node: FlowGraphNode,
  reactNode: Node | null | undefined,
): Node {
  return {
    id: node.id,
    type: reactNode?.type ?? node.type,
    position: node.position ?? reactNode?.position ?? { x: 0, y: 0 },
    data: (reactNode?.data ?? node.data ?? {}) as Record<string, unknown>,
  }
}

export function resolveGuidedSelectedNode(
  selectedNodeId: string,
  activeStep: FlowBuilderStep,
  inputNode: Node | null,
  outputNode: Node | null,
  scaffoldModel: FlowGraphModel | null,
): Node | null {
  if (activeStep === 'input' && inputNode?.id === selectedNodeId) return inputNode
  if (activeStep === 'output' && outputNode?.id === selectedNodeId) return outputNode
  if (!scaffoldModel) {
    if (inputNode?.id === selectedNodeId) return inputNode
    if (outputNode?.id === selectedNodeId) return outputNode
    return null
  }
  if (scaffoldModel.inputNode.id === selectedNodeId) {
    return flowGraphNodeToPanelNode(scaffoldModel.inputNode, inputNode)
  }
  if (scaffoldModel.outputNode.id === selectedNodeId) {
    return flowGraphNodeToPanelNode(scaffoldModel.outputNode, outputNode)
  }
  const middle = scaffoldModel.middleNodes.find((n) => n.id === selectedNodeId)
  if (middle) return flowGraphNodeToPanelNode(middle, null)
  if (inputNode?.id === selectedNodeId) return inputNode
  if (outputNode?.id === selectedNodeId) return outputNode
  return null
}

/**
 * Carry the chosen source and destination into the scaffold model, keeping positions for
 * bookends that did not change and creating the model on first entry.
 */
export function syncScaffoldBookends(
  current: FlowGraphModel | null,
  inputNode: Node,
  outputNode: Node,
): FlowGraphModel {
  const inputBookend = {
    id: inputNode.id,
    type: inputNode.type ?? 'TextInput',
    data: inputNode.data as Record<string, unknown>,
  }
  const outputBookend = {
    id: outputNode.id,
    type: outputNode.type ?? 'Output',
    data: outputNode.data as Record<string, unknown>,
  }
  if (!current) {
    return applyLayoutToModel(createFlowGraphModel(inputBookend, outputBookend), {
      relayoutBookends: true,
    })
  }
  return applyLayoutToModel({
    ...current,
    inputNode: {
      ...inputBookend,
      position: current.inputNode.id === inputBookend.id ? current.inputNode.position : undefined,
    },
    outputNode: {
      ...outputBookend,
      position: current.outputNode.id === outputBookend.id ? current.outputNode.position : undefined,
    },
  })
}

/** Completed-steps updater that reopens ``kind`` and every step after it. */
export function clearCompletedStepsFrom(kind: 'input' | 'output') {
  return (prev: Set<FlowBuilderStep>): Set<FlowBuilderStep> => {
    const next = new Set(prev)
    if (kind === 'input') next.delete('input')
    next.delete('output')
    next.delete('scaffold')
    return next
  }
}

export function capturePreAddLayout(model: FlowGraphModel): PreAddLayoutSnapshot {
  return {
    outputPosition: model.outputNode.position ? { ...model.outputNode.position } : undefined,
    middlePositions: new Map(
      model.middleNodes.map((node) => [node.id, { ...(node.position ?? { x: 0, y: 0 }) }]),
    ),
  }
}

/** Remove a just-added middle node and restore the layout captured before it was added. */
export function removeAddedMiddleNode(
  model: FlowGraphModel,
  nodeId: string,
  snapshot: PreAddLayoutSnapshot | null,
): FlowGraphModel {
  const next = deleteMiddleNode(model, nodeId)
  if (!snapshot) return next
  return {
    ...next,
    outputNode: {
      ...next.outputNode,
      position: snapshot.outputPosition ?? next.outputNode.position,
    },
    middleNodes: next.middleNodes.map((node) => ({
      ...node,
      position: snapshot.middlePositions.get(node.id) ?? node.position,
    })),
  }
}

/**
 * Place a new middle node: guards and chunkers have fixed slots next to the input; other
 * types go into the chosen edge or branch off the chosen parent. Returns null when there
 * is nowhere to insert.
 */
export function insertNewMiddleNode(
  model: FlowGraphModel,
  newNode: FlowGraphNode,
  target: { addIntoEdge: AddNodeInsertionEdge | null; addFromParentId: string | null },
): FlowGraphModel | null {
  let next: FlowGraphModel
  if (newNode.type === PROCESSING_GUARD_TYPE) {
    next = insertInputAdjacentNode(model, newNode)
  } else if (newNode.type === DOCUMENT_CHUNKER_TYPE) {
    const guard = model.middleNodes.find((node) => node.type === PROCESSING_GUARD_TYPE)
    next = guard
      ? insertRewiringAfter(model, guard.id, newNode)
      : insertInputAdjacentNode(model, newNode)
  } else if (target.addIntoEdge) {
    next = insertBetween(model, target.addIntoEdge.sourceId, target.addIntoEdge.targetId, newNode)
  } else if (target.addFromParentId) {
    next = addSiblingBranch(model, target.addFromParentId, newNode)
  } else {
    return null
  }
  return applyLayoutToModel(next)
}
