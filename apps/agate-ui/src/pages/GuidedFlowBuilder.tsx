import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import type { Node } from 'reactflow'

import AddNodeChooser from '@/components/flow-builder/AddNodeChooser'
import BookendStepView from '@/components/flow-builder/BookendStepView'
import BookendSwapDialog from '@/components/flow-builder/BookendSwapDialog'
import ConfigureGatePanel from '@/components/flow-builder/ConfigureGatePanel'
import FlowStepper from '@/components/flow-builder/FlowStepper'
import GuidedFlowCanvas, { GUIDED_FLOW_NODE_PANEL_WIDTH_PX } from '@/components/flow-builder/GuidedFlowCanvas'
import GuidedFlowHeader from '@/components/flow-builder/GuidedFlowHeader'
import {
  buildNodeOutputLookupSpec,
  removeAddedMiddleNode,
  syncNodeIdCounter,
  syncScaffoldBookends,
  toReactFlowBookend,
  type GuidedFlowModalConfig,
} from '@/components/flow-builder/guidedFlowModel'
import { useAddNodeInsertion } from '@/components/flow-builder/useAddNodeInsertion'
import { useBookendEditing } from '@/components/flow-builder/useBookendEditing'
import { useGuidedFlowProject } from '@/components/flow-builder/useGuidedFlowProject'
import { useGuidedFlowSave } from '@/components/flow-builder/useGuidedFlowSave'
import {
  useGuidedGraphLoader,
  type LoadedGuidedGraph,
} from '@/components/flow-builder/useGuidedGraphLoader'
import { useGuidedNodeUpdates } from '@/components/flow-builder/useGuidedNodeUpdates'
import { useGuidedSelection } from '@/components/flow-builder/useGuidedSelection'
import { useMiddleNodeDeletion } from '@/components/flow-builder/useMiddleNodeDeletion'
import { usePanelChangeTracking } from '@/components/flow-builder/usePanelChangeTracking'
import ConfirmDialog from '@/components/ConfirmDialog'
import RunPanel from '@/components/RunPanel'
import { useAppMessage } from '@/components/AppMessageProvider'
import {
  applyLayoutToModel,
  TIDY_LAYOUT_X_STEP,
  updateNodePosition,
  type FlowGraphModel,
} from '@/lib/flowGraphModel'
import {
  canNavigateToStep,
  canSavePanelChanges,
  completedStepsForEdit,
  getInitialEditStep,
  isPanelGateActive,
  type FlowBuilderStep,
} from '@/lib/flowBuilderSteps'
import { isJsonInputInvalidNodeData } from '@/lib/jsonInputValidation'
import { getGuidedFlowCapabilities } from '@/lib/guidedFlowCapabilities'
import { captureGuidedFlowSnapshot, type GuidedFlowSnapshot } from '@/lib/guidedFlowSnapshot'
import type { Run } from '@/lib/api'
import { buildProjectBreadcrumbItems } from '@/lib/projectBreadcrumbs'

export type GuidedFlowBuilderVariant = 'create' | 'edit' | 'run'

export type GuidedFlowBuilderProps = {
  variant?: GuidedFlowBuilderVariant
  readOnly?: boolean
  hideHeader?: boolean
  running?: boolean
  currentRun?: Run | null
  showRunPanel?: boolean
  onCloseRunPanel?: () => void
  onSaved?: (graphId: string) => void
  onGraphLoaded?: (payload: { id: string; name: string; projectId: number }) => void
  className?: string
}

export type GuidedFlowBuilderHandle = {
  takeSnapshot: () => void
  restoreSnapshot: () => void
  /** Sync description edited in an external header (RunGraph with hideHeader). */
  setGraphDescription: (description: string) => void
  /** Sync title edited in an external header (RunGraph with hideHeader). */
  setGraphName: (name: string) => void
  save: (options?: { stayInEditMode?: boolean }) => Promise<boolean>
  /** Flush debounced input auto-save and persist the current flow spec (run variant). */
  flushRunInputs: () => Promise<boolean>
  hasNodeType: (type: string) => boolean
  isSaving: () => boolean
}

const GuidedFlowBuilder = forwardRef<GuidedFlowBuilderHandle, GuidedFlowBuilderProps>(
  function GuidedFlowBuilder(
    {
      variant: variantProp,
      readOnly = false,
      hideHeader = false,
      running = false,
      currentRun = null,
      showRunPanel = false,
      onCloseRunPanel,
      onSaved,
      onGraphLoaded,
      className,
    },
    ref,
  ) {
  const { showConfirm } = useAppMessage()
  const navigate = useNavigate()
  const { graphId: routeGraphId } = useParams<{ graphId: string }>()
  const [searchParams] = useSearchParams()
  const variant: GuidedFlowBuilderVariant =
    variantProp ?? (routeGraphId ? 'edit' : 'create')
  const isRunVariant = variant === 'run'
  const snapshotRef = useRef<GuidedFlowSnapshot | null>(null)
  const capabilities = useMemo(
    () => getGuidedFlowCapabilities({ readOnly }),
    [readOnly],
  )
  const [graphName, setGraphName] = useState('Untitled Flow')
  const graphNameRef = useRef('Untitled Flow')
  const [graphDescription, setGraphDescription] = useState('')
  const [publicRunEnabled, setPublicRunEnabled] = useState(false)
  const [activeStep, setActiveStep] = useState<FlowBuilderStep>('input')
  const [completedSteps, setCompletedSteps] = useState<Set<FlowBuilderStep>>(new Set())
  const [inputNode, setInputNode] = useState<Node | null>(null)
  const [outputNode, setOutputNode] = useState<Node | null>(null)
  const [scaffoldModel, setScaffoldModel] = useState<FlowGraphModel | null>(null)
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [tidyLayoutKey, setTidyLayoutKey] = useState(0)
  const [configureGateActive, setConfigureGateActive] = useState(false)
  const [existingGraphId, setExistingGraphId] = useState<string | null>(null)
  const [modalOpen, setModalOpen] = useState(false)
  const [modalConfig, setModalConfig] = useState<GuidedFlowModalConfig | null>(null)

  const completedStepsReadonly = completedSteps as ReadonlySet<FlowBuilderStep>

  useEffect(() => {
    graphNameRef.current = graphName
  }, [graphName])

  const showModal = useCallback((config: GuidedFlowModalConfig) => {
    setModalConfig(config)
    setModalOpen(true)
  }, [])

  const dismissActiveNodePanel = useCallback(() => {
    setSelectedNodeId(null)
    setConfigureGateActive(false)
  }, [])

  const {
    resolvedFlowProject,
    setResolvedFlowProject,
    flowWorkspace,
    flowProjectLoading,
    setFlowProjectLoading,
    projectModelCapabilities,
    graphContext,
  } = useGuidedFlowProject({ routeGraphId, searchParams, publicRunEnabled, setPublicRunEnabled })

  const applyLoadedGraph = useCallback(
    ({ graph, project, model }: LoadedGuidedGraph) => {
      syncNodeIdCounter(graph.spec.nodes)
      setExistingGraphId(graph.id)
      setGraphName(graph.name)
      graphNameRef.current = graph.name
      setGraphDescription(graph.description ?? '')
      setPublicRunEnabled(Boolean(graph.public_run_enabled))
      setResolvedFlowProject(project)
      setScaffoldModel(applyLayoutToModel(model))
      setInputNode(toReactFlowBookend(model.inputNode))
      setOutputNode(toReactFlowBookend(model.outputNode))
      setCompletedSteps(completedStepsForEdit())
      setActiveStep(getInitialEditStep())
      setSelectedNodeId(null)
      setConfigureGateActive(false)
      onGraphLoaded?.({ id: graph.id, name: graph.name, projectId: graph.project_id })
    },
    [onGraphLoaded, setResolvedFlowProject],
  )

  const graphLoading = useGuidedGraphLoader({
    graphId: routeGraphId,
    showModal,
    setFlowProjectLoading,
    onLoaded: applyLoadedGraph,
  })

  const nodeOutputLookupSpec = useMemo(
    () => (isRunVariant && scaffoldModel ? buildNodeOutputLookupSpec(scaffoldModel) : null),
    [isRunVariant, scaffoldModel],
  )

  const handleFlowNameChange = useCallback((nextName: string) => {
    graphNameRef.current = nextName
    setGraphName(nextName)
  }, [])

  const resolveGraphNameForSave = useCallback((): string => {
    const trimmed = graphNameRef.current.trim()
    const name = trimmed || 'Untitled Flow'
    graphNameRef.current = name
    setGraphName(name)
    return name
  }, [])

  const { saving, handleSave, scheduleAutoSaveForRun, flushRunInputs, saveDescription } =
    useGuidedFlowSave({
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
      onSaveComplete: dismissActiveNodePanel,
    })

  const { dirtyPanelNodeIds, savedPanelNodeIds, markPanelChanged, markPanelSaved, forgetPanelNode } =
    usePanelChangeTracking()

  const selectAddedNode = useCallback((nodeId: string) => {
    setSelectedNodeId(nodeId)
    setConfigureGateActive(true)
  }, [])

  const {
    addChooserOpen,
    addChooserAnchor,
    addNodeCompatibility,
    closeAddChooser,
    handleAddChooserOpenChange,
    handleAddNodeClick,
    handleAddEdgeClick,
    handleAddNodeTypeSelect,
    takePreAddLayout,
  } = useAddNodeInsertion({
    scaffoldModel,
    setScaffoldModel,
    configureGateActive,
    projectModelCapabilities,
    onNodeAdded: selectAddedNode,
  })

  const { exitingNodeIds, deletableNodeIds, handleDeleteMiddleNode } = useMiddleNodeDeletion({
    scaffoldModel,
    setScaffoldModel,
    onDeleteStart: dismissActiveNodePanel,
    forgetPanelNode,
  })

  const headerBreadcrumbItems = useMemo(
    () =>
      buildProjectBreadcrumbItems({
        project: resolvedFlowProject,
        workspace: flowWorkspace,
        tail: [{ label: graphName.trim() || 'Untitled flow' }],
      }),
    [flowWorkspace, graphName, resolvedFlowProject],
  )

  const canNavigateTo = useCallback(
    (step: FlowBuilderStep) => canNavigateToStep(step, completedStepsReadonly),
    [completedStepsReadonly],
  )

  useEffect(() => {
    if (activeStep !== 'scaffold' || !inputNode || !outputNode) return
    setScaffoldModel((current) => syncScaffoldBookends(current, inputNode, outputNode))
  }, [activeStep, inputNode, outputNode])

  const handleStepChange = useCallback(
    (step: FlowBuilderStep) => {
      if (!canNavigateToStep(step, completedStepsReadonly)) return
      setActiveStep(step)
      closeAddChooser()
      if (step === 'input' && inputNode) {
        setSelectedNodeId(inputNode.id)
        setConfigureGateActive(!readOnly)
      } else if (step === 'output' && outputNode) {
        setSelectedNodeId(outputNode.id)
        setConfigureGateActive(!readOnly)
      } else {
        dismissActiveNodePanel()
      }
    },
    [closeAddChooser, completedStepsReadonly, dismissActiveNodePanel, inputNode, outputNode, readOnly],
  )

  const {
    applyBookendSwap,
    resetBookend,
    changeBookend,
    bookendSwapOpen,
    setBookendSwapOpen,
    bookendSwapKind,
    handleBookendSwapSelect,
  } = useBookendEditing({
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
  })

  const maybeScheduleAutoSaveForInputBookend = useCallback(
    (nodeId: string, nodeType: string | undefined) => {
      if (!isRunVariant || inputNode?.id !== nodeId) return
      if (nodeType !== 'TextInput' && nodeType !== 'JSONInput') return
      scheduleAutoSaveForRun()
    },
    [inputNode?.id, isRunVariant, scheduleAutoSaveForRun],
  )

  const handleNodeDataChanged = useCallback(
    (nodeId: string, nodeType: string | undefined) => {
      markPanelChanged(nodeId)
      maybeScheduleAutoSaveForInputBookend(nodeId, nodeType)
    },
    [markPanelChanged, maybeScheduleAutoSaveForInputBookend],
  )

  const setNodes = useGuidedNodeUpdates({
    activeStep,
    scaffoldModel,
    inputNode,
    outputNode,
    setInputNode,
    setOutputNode,
    setScaffoldModel,
    onNodeDataChanged: handleNodeDataChanged,
  })

  const handleTextInputChange = useCallback(
    (text: string) => {
      if (!selectedNodeId) return
      setInputNode((node) =>
        node && node.id === selectedNodeId ? { ...node, data: { ...node.data, text } } : node,
      )
      markPanelChanged(selectedNodeId)
      scheduleAutoSaveForRun()
    },
    [markPanelChanged, scheduleAutoSaveForRun, selectedNodeId],
  )

  const completeBookendStep = useCallback(
    (kind: 'input' | 'output') => {
      setCompletedSteps((prev) => new Set(prev).add(kind))
      dismissActiveNodePanel()
      setActiveStep(kind === 'input' ? 'output' : 'scaffold')
    },
    [dismissActiveNodePanel],
  )

  const handleScaffoldContinue = useCallback(() => {
    takePreAddLayout()
    dismissActiveNodePanel()
  }, [dismissActiveNodePanel, takePreAddLayout])

  /** Done configuring a bookend on the scaffold step; keep selection so the review panel opens. */
  const handleScaffoldBookendGateContinue = useCallback(() => {
    setConfigureGateActive(false)
  }, [])

  const bookendSwapCanvasProps = {
    allowBookendSwap: capabilities.allowBookendEdit,
    inputBookendId: scaffoldModel?.inputNode.id ?? inputNode?.id ?? null,
    outputBookendId: scaffoldModel?.outputNode.id ?? outputNode?.id ?? null,
    onSwapInputBookend: capabilities.allowBookendEdit
      ? () => changeBookend('input')
      : undefined,
    onSwapOutputBookend: capabilities.allowBookendEdit
      ? () => changeBookend('output')
      : undefined,
  }

  const handlePanelSave = useCallback(async (): Promise<void> => {
    if (!selectedNodeId) return
    const nodeId = selectedNodeId
    const saved = await handleSave({ stayInEditMode: true })
    if (!saved) return
    dismissActiveNodePanel()
    markPanelSaved(nodeId)
  }, [handleSave, selectedNodeId, dismissActiveNodePanel, markPanelSaved])

  const buildSnapshot = useCallback(
    (): GuidedFlowSnapshot =>
      captureGuidedFlowSnapshot({
        graphName,
        graphDescription,
        publicRunEnabled,
        activeStep,
        completedSteps: [...completedSteps],
        inputNode,
        outputNode,
        scaffoldModel,
        selectedNodeId,
        configureGateActive,
      }),
    [
      graphName,
      graphDescription,
      publicRunEnabled,
      activeStep,
      completedSteps,
      inputNode,
      outputNode,
      scaffoldModel,
      selectedNodeId,
      configureGateActive,
    ],
  )

  useImperativeHandle(
    ref,
    () => ({
      takeSnapshot: () => {
        snapshotRef.current = buildSnapshot()
      },
      restoreSnapshot: () => {
        const snap = snapshotRef.current
        if (!snap) return
        setGraphName(snap.graphName)
        graphNameRef.current = snap.graphName
        setGraphDescription(snap.graphDescription)
        setPublicRunEnabled(snap.publicRunEnabled)
        setActiveStep(snap.activeStep)
        setCompletedSteps(new Set(snap.completedSteps))
        setInputNode(snap.inputNode)
        setOutputNode(snap.outputNode)
        setScaffoldModel(snap.scaffoldModel)
        setSelectedNodeId(snap.selectedNodeId)
        setConfigureGateActive(snap.configureGateActive)
      },
      setGraphDescription: (description: string) => {
        setGraphDescription(description)
      },
      setGraphName: (name: string) => {
        graphNameRef.current = name
        setGraphName(name)
      },
      save: (options) => handleSave(options),
      flushRunInputs,
      hasNodeType: (type: string) => {
        if (inputNode?.type === type) return true
        if (outputNode?.type === type) return true
        return scaffoldModel?.middleNodes.some((node) => node.type === type) ?? false
      },
      isSaving: () => saving,
    }),
    [buildSnapshot, flushRunInputs, handleSave, inputNode, outputNode, scaffoldModel, saving],
  )

  const handleNodePositionChange = useCallback(
    (nodeId: string, position: { x: number; y: number }) => {
      setScaffoldModel((model) => (model ? updateNodePosition(model, nodeId, position) : model))
    },
    [],
  )

  const handleTidyLayout = useCallback(() => {
    closeAddChooser()
    setScaffoldModel((model) =>
      model ? applyLayoutToModel(model, { relayoutBookends: true, xStep: TIDY_LAYOUT_X_STEP }) : model,
    )
    setTidyLayoutKey((key) => key + 1)
  }, [closeAddChooser])

  const handleCancelMiddleNodeAdd = useCallback(() => {
    if (!selectedNodeId) return
    const nodeId = selectedNodeId
    const snapshot = takePreAddLayout()
    setScaffoldModel((model) =>
      model?.middleNodes.some((node) => node.id === nodeId)
        ? removeAddedMiddleNode(model, nodeId, snapshot)
        : model,
    )
    forgetPanelNode(nodeId)
    dismissActiveNodePanel()
  }, [dismissActiveNodePanel, forgetPanelNode, selectedNodeId, takePreAddLayout])

  /**
   * Single click handler for every canvas. Clicking a node always opens its
   * panel. The configure gate (Continue / Cancel footer) is orthogonal: it is
   * armed when a bookend is freshly chosen on step 1/2 or a middle node is
   * freshly added on step 3, and cleared by Continue / Cancel / Close. A
   * regular click does not touch it, so re-clicking the active node keeps the
   * gate visible and clicking a different node leaves the gate state untouched
   * (the footer just attaches to whichever node is now selected).
   */
  const handleNodeClick = useCallback(
    (node: Node) => {
      setSelectedNodeId(node.id)
    },
    [],
  )

  const { selectedNode, isMiddleSelected, isBookendSelected, invalidConnectionMessage } =
    useGuidedSelection({ selectedNodeId, activeStep, inputNode, outputNode, scaffoldModel })

  // One rule: a node is clicked, the panel opens. The gate (Continue / Cancel
  // footer) is armed for fresh configure flows and for wizard source/destination
  // steps when revisiting a bookend.
  const showNodePanel = selectedNode != null
  const panelGateActive = isPanelGateActive({
    readOnly,
    configureGateActive,
    activeStep,
    isBookendSelected,
  })
  const sidePanelOpen = showNodePanel
  const canvasFrameStyle = sidePanelOpen
    ? { marginRight: GUIDED_FLOW_NODE_PANEL_WIDTH_PX }
    : undefined
  const showEditModeCue = !readOnly && (isRunVariant || existingGraphId != null)
  const showCreateCancel = variant === 'create' && !readOnly
  const selectedPanelHasChanges = selectedNodeId != null && dirtyPanelNodeIds.has(selectedNodeId)
  const selectedPanelWasSaved = selectedNodeId != null && savedPanelNodeIds.has(selectedNodeId)
  const selectedJsonInputInvalid =
    selectedNode?.type === 'JSONInput' &&
    isJsonInputInvalidNodeData(selectedNode.data as Record<string, unknown>)

  const rootClassName = hideHeader
    ? `flex min-h-0 flex-1 flex-col ${className ?? ''}`
    : `flex h-screen flex-col ${className ?? ''}`

  const handleConfigureContinue =
    activeStep === 'input' || activeStep === 'output'
      ? () => completeBookendStep(activeStep)
      : handleScaffoldContinue

  const handleConfigureCancel = !panelGateActive
    ? undefined
    : activeStep === 'input' || activeStep === 'output'
      ? () => resetBookend(activeStep)
      : activeStep === 'scaffold' && isMiddleSelected
        ? handleCancelMiddleNodeAdd
        : undefined

  const handleCancelCreateFlow = useCallback(async () => {
    const hasProgress = inputNode != null || outputNode != null
    if (hasProgress) {
      const ok = await showConfirm('Changes to this flow will be lost.', {
        title: 'Leave without saving?',
        confirmLabel: 'Leave',
        destructive: true,
      })
      if (!ok) return
    }
    const slug = resolvedFlowProject?.slug
    navigate(slug ? `/project/${encodeURIComponent(slug)}` : '/')
  }, [inputNode, navigate, outputNode, resolvedFlowProject?.slug, showConfirm])

  if (graphLoading) {
    return (
      <div
        className={
          hideHeader
            ? 'flex flex-1 items-center justify-center text-muted-foreground'
            : 'flex h-screen items-center justify-center text-muted-foreground'
        }
      >
        Loading flow…
      </div>
    )
  }

  const activeBookendStep = activeStep === 'input' || activeStep === 'output' ? activeStep : null
  const activeBookend = activeBookendStep === 'input' ? inputNode : outputNode

  return (
    <div className={rootClassName}>
      {!hideHeader && (
        <GuidedFlowHeader
          breadcrumbItems={headerBreadcrumbItems}
          graphName={graphName}
          onNameChange={handleFlowNameChange}
          graphDescription={graphDescription}
          onDescriptionChange={setGraphDescription}
          onDescriptionBlurSave={existingGraphId ? saveDescription : undefined}
          canEdit={!readOnly}
          showCancel={showCreateCancel}
          cancelDisabled={flowProjectLoading}
          onCancel={() => void handleCancelCreateFlow()}
          saving={saving}
          saveDisabled={saving || !inputNode || !outputNode}
          onSave={() => void handleSave()}
        />
      )}

      {activeStep !== 'scaffold' && (
        <FlowStepper
          activeStep={activeStep}
          completedSteps={completedStepsReadonly}
          onStepChange={handleStepChange}
          canNavigateTo={canNavigateTo}
        />
      )}

      <div
        className={`relative flex-1 overflow-hidden transition-colors ${
          showEditModeCue ? 'bg-amber-50/25' : ''
        }`}
      >
        {showEditModeCue && (
          <div className="pointer-events-none absolute inset-x-0 top-0 z-10 flex justify-center border-t border-amber-200/70 bg-amber-50/40 py-2">
            <div className="rounded-full border border-amber-200 bg-background/90 px-3 py-1 text-xs font-medium text-amber-800 shadow-sm">
              Editing flow · Save changes when you're done
            </div>
          </div>
        )}
        {activeBookendStep && (
          <BookendStepView
            key={activeBookendStep}
            kind={activeBookendStep}
            showChooser={!readOnly && activeBookend == null}
            onSelectType={(type) => applyBookendSwap(activeBookendStep, type)}
            canvasFrameStyle={canvasFrameStyle}
            canvas={
              activeBookend != null && (
                <GuidedFlowCanvas
                  inputNode={inputNode}
                  outputNode={outputNode}
                  selectedNodeId={selectedNodeId}
                  reserveRightPx={sidePanelOpen ? 1 : 0}
                  onNodeClick={handleNodeClick}
                  {...bookendSwapCanvasProps}
                />
              )
            }
          />
        )}

        {activeStep === 'scaffold' && inputNode && outputNode && scaffoldModel && (
          <div className="flex h-full flex-col">
            <div className="relative min-h-0 flex-1 transition-[margin] duration-300" style={canvasFrameStyle}>
              <GuidedFlowCanvas
                scaffoldModel={scaffoldModel}
                readOnly={readOnly}
                allowAddNodes={capabilities.allowAddNodes && !configureGateActive}
                allowNodeDrag={capabilities.allowNodeDrag}
                allowDeleteNodes={capabilities.allowDelete && !configureGateActive}
                deletableNodeIds={deletableNodeIds}
                exitingNodeIds={exitingNodeIds}
                reserveRightPx={sidePanelOpen ? 1 : 0}
                selectedNodeId={selectedNodeId}
                onAddNodeClick={
                  capabilities.allowAddNodes && !configureGateActive ? handleAddNodeClick : undefined
                }
                onAddEdgeClick={
                  capabilities.allowAddNodes && !configureGateActive ? handleAddEdgeClick : undefined
                }
                onDeleteNodeClick={
                  capabilities.allowDelete ? handleDeleteMiddleNode : undefined
                }
                {...bookendSwapCanvasProps}
                onNodeClick={handleNodeClick}
                onNodePositionChange={
                  capabilities.allowNodeDrag ? handleNodePositionChange : undefined
                }
                onTidyLayout={!readOnly && existingGraphId != null ? handleTidyLayout : undefined}
                tidyLayoutKey={tidyLayoutKey}
              />
              {showRunPanel && onCloseRunPanel && (
                <RunPanel
                  onClose={onCloseRunPanel}
                  running={running}
                  currentRun={currentRun}
                  flowName={graphName}
                />
              )}
            </div>
          </div>
        )}

        {showNodePanel && selectedNode && (
          <ConfigureGatePanel
            selectedNode={selectedNode}
            gateActive={panelGateActive}
            onContinue={
              panelGateActive && activeStep === 'scaffold' && isBookendSelected
                ? handleScaffoldBookendGateContinue
                : handleConfigureContinue
            }
            onCancel={handleConfigureCancel}
            onClose={dismissActiveNodePanel}
            onSave={() => void handlePanelSave()}
            onTextChange={activeStep === 'input' ? handleTextInputChange : undefined}
            setNodes={setNodes}
            graphContext={graphContext}
            isMiddleNode={isMiddleSelected}
            viewOnly={readOnly}
            onDelete={
              capabilities.allowDelete && activeStep === 'scaffold' && isMiddleSelected && !panelGateActive
                ? handleDeleteMiddleNode
                : undefined
            }
            running={running}
            saving={saving}
            canSave={
              canSavePanelChanges({
                activeStep,
                inputNode,
                outputNode,
                hasChanges: selectedPanelHasChanges,
              }) && !selectedJsonInputInvalid
            }
            saved={selectedPanelWasSaved}
            currentRun={currentRun}
            nodeOutputLookupSpec={nodeOutputLookupSpec}
            invalidConnectionMessage={invalidConnectionMessage}
            showModal={showModal}
          />
        )}
      </div>

      <AddNodeChooser
        open={addChooserOpen && capabilities.allowAddNodes}
        onOpenChange={handleAddChooserOpenChange}
        compatibility={addNodeCompatibility}
        onSelect={handleAddNodeTypeSelect}
        anchorRect={addChooserAnchor}
      />

      <BookendSwapDialog
        open={bookendSwapOpen}
        kind={bookendSwapKind}
        selectedType={
          bookendSwapKind === 'input' ? inputNode?.type ?? undefined : outputNode?.type ?? undefined
        }
        onOpenChange={setBookendSwapOpen}
        onSelect={handleBookendSwapSelect}
      />

      {modalConfig && (
        <ConfirmDialog
          open={modalOpen}
          onOpenChange={setModalOpen}
          title={modalConfig.title}
          description={modalConfig.description}
          type={modalConfig.type}
          confirmText={modalConfig.confirmText}
          onConfirm={modalConfig.onConfirm}
        />
      )}
    </div>
  )
},
)

export default GuidedFlowBuilder
