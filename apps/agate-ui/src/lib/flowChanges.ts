import { promptsMatch } from '@/lib/savedPrompt'

export type FlowSpecForChanges = {
  nodes?: Array<{ id?: string; type: string; params?: Record<string, unknown> }>
  edges?: Array<{
    source: string
    target: string
    sourceHandle?: string | null
    targetHandle?: string | null
  }>
}

export type FlowChangeLookup = {
  /** Display name for a step type, such as "Person Extract". */
  labelFor: (nodeType: string) => string
  /** The standard prompt for a step type, used when a flow has not saved its own. */
  standardPromptFor: (nodeType: string) => string | undefined
}

/** Settings that only describe how a step's prompt is built; they never change what it does. */
const IGNORED_SETTINGS = new Set(['prompt_file', 'output_format', 'output_format_file', 'output_mode'])

/** Plain-language names for settings; anything else is grouped under "settings". */
const SETTING_NAMES: Record<string, string> = {
  prompt: 'prompt',
  model: 'AI model',
  aiModelConfigId: 'AI model',
  llmTimeout: 'time limit',
  reconciliation_policy: 'how saved data is updated',
}

const SETTING_ORDER = ['prompt', 'AI model', 'time limit', 'how saved data is updated', 'settings']

function stableStringify(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableStringify).join(',')}]`
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>
    return `{${Object.keys(record)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${stableStringify(record[key])}`)
      .join(',')}}`
  }
  return JSON.stringify(value) ?? 'null'
}

function changedSettingNames(
  nodeType: string,
  before: Record<string, unknown>,
  after: Record<string, unknown>,
  lookup: FlowChangeLookup,
): string[] {
  const names = new Set<string>()
  const keys = new Set([...Object.keys(before), ...Object.keys(after)])
  for (const key of keys) {
    if (IGNORED_SETTINGS.has(key)) continue
    const standardPrompt = lookup.standardPromptFor(nodeType)
    const changed =
      key === 'prompt'
        ? !promptsMatch(before[key] || standardPrompt, after[key] || standardPrompt)
        : stableStringify(before[key] ?? null) !== stableStringify(after[key] ?? null)
    if (changed) names.add(SETTING_NAMES[key] ?? 'settings')
  }
  return SETTING_ORDER.filter((name) => names.has(name))
}

function joinWithAnd(items: string[]): string {
  if (items.length <= 1) return items.join('')
  return `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`
}

/** Names steps that share a type ("Article Metadata (2 of 6)") so changes point at the right one. */
function stepNamer(
  spec: FlowSpecForChanges,
  lookup: FlowChangeLookup,
): (node: { id?: string; type: string }) => string {
  const sameType = new Map<string, string[]>()
  for (const node of spec.nodes ?? []) {
    sameType.set(node.type, [...(sameType.get(node.type) ?? []), node.id ?? ''])
  }
  return (node) => {
    const siblings = sameType.get(node.type) ?? []
    const label = lookup.labelFor(node.type)
    if (siblings.length < 2) return label
    return `${label} (${siblings.indexOf(node.id ?? '') + 1} of ${siblings.length})`
  }
}

function connectionKey(edge: NonNullable<FlowSpecForChanges['edges']>[number]): string {
  return [edge.source, edge.sourceHandle ?? '', edge.target, edge.targetHandle ?? ''].join('|')
}

/**
 * Plain-language list of what differs between the flow a run used and the flow as it is saved now.
 * Layout and display-only settings are ignored.
 */
export function describeFlowChanges(
  original: FlowSpecForChanges | null | undefined,
  current: FlowSpecForChanges | null | undefined,
  lookup: FlowChangeLookup,
): string[] {
  if (!original || !current) return []
  const originalNodes = new Map((original.nodes ?? []).map((node) => [node.id ?? '', node]))
  const currentNodes = new Map((current.nodes ?? []).map((node) => [node.id ?? '', node]))
  const nameInCurrent = stepNamer(current, lookup)
  const nameInOriginal = stepNamer(original, lookup)
  const lines: string[] = []

  for (const [id, node] of currentNodes) {
    const before = originalNodes.get(id)
    if (!before) {
      lines.push(`Added ${nameInCurrent(node)}`)
      continue
    }
    const settings = changedSettingNames(node.type, before.params ?? {}, node.params ?? {}, lookup)
    if (settings.length > 0) {
      lines.push(`${nameInCurrent(node)}: ${joinWithAnd(settings)} changed`)
    }
  }
  for (const [id, node] of originalNodes) {
    if (!currentNodes.has(id)) lines.push(`Removed ${nameInOriginal(node)}`)
  }

  const originalConnections = new Set((original.edges ?? []).map(connectionKey))
  const currentConnections = new Set((current.edges ?? []).map(connectionKey))
  const connectionsChanged =
    originalConnections.size !== currentConnections.size ||
    [...currentConnections].some((key) => !originalConnections.has(key))
  if (connectionsChanged) lines.push('Connections between steps changed')

  return lines
}
