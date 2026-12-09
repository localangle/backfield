import { useCallback, useState } from 'react'

function withoutId(ids: Set<string>, nodeId: string): Set<string> {
  if (!ids.has(nodeId)) return ids
  const next = new Set(ids)
  next.delete(nodeId)
  return next
}

/** Tracks which node panels have unsaved edits and which were just saved. */
export function usePanelChangeTracking() {
  const [dirtyPanelNodeIds, setDirtyPanelNodeIds] = useState<Set<string>>(new Set())
  const [savedPanelNodeIds, setSavedPanelNodeIds] = useState<Set<string>>(new Set())

  const markPanelChanged = useCallback((nodeId: string) => {
    setDirtyPanelNodeIds((prev) => new Set(prev).add(nodeId))
    setSavedPanelNodeIds((prev) => withoutId(prev, nodeId))
  }, [])

  const markPanelSaved = useCallback((nodeId: string) => {
    setDirtyPanelNodeIds((prev) => withoutId(prev, nodeId))
    setSavedPanelNodeIds((prev) => new Set(prev).add(nodeId))
  }, [])

  const forgetPanelNode = useCallback((nodeId: string) => {
    setDirtyPanelNodeIds((prev) => withoutId(prev, nodeId))
    setSavedPanelNodeIds((prev) => withoutId(prev, nodeId))
  }, [])

  return {
    dirtyPanelNodeIds,
    savedPanelNodeIds,
    markPanelChanged,
    markPanelSaved,
    forgetPanelNode,
  }
}
