import { describeFlowChanges, type FlowSpecForChanges } from '@/lib/flowChanges'
import { policySentence, type ReconciliationPolicy } from '@/lib/rerunWarning'
import { nodeMetadata } from '@/nodes/registry'

const MAX_LISTED_CHANGES = 6

export type RerunChoiceOption = {
  heading: string
  detail: string
  /** What differs from the other flow; shown on the current-flow side only. */
  changes?: string[]
  effects: string[]
  actionLabel: string
  /** True when running this version replaces saved data. */
  replacesData: boolean
}

export type RerunChoiceContent = {
  title: string
  intro: string
  /** Extra context for this particular rerun, such as a Processing Guard warning. */
  note?: string
  original: RerunChoiceOption
  updated: RerunChoiceOption
}

export type RerunScope = { kind: 'replay_run' } | { kind: 'items'; count: number }

export type BuildRerunChoiceArgs = {
  title: string
  scope: RerunScope
  flowName?: string | null
  /** When the run started, which is when its flow settings were pinned. */
  runStartedAt?: string | null
  originalSpec: FlowSpecForChanges | null | undefined
  currentSpec: FlowSpecForChanges | null | undefined
  originalPolicy: ReconciliationPolicy
  updatedPolicy: ReconciliationPolicy
  note?: string
}

function formatMoment(iso: string | null | undefined): string | null {
  if (!iso) return null
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return null
  return date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

function reviewEditsSentence(scope: RerunScope): string | null {
  if (scope.kind === 'replay_run') return null
  const items = scope.count === 1 ? 'this item' : `these ${scope.count} items`
  return `Review edits on ${items} will be cleared.`
}

function effectsFor(policy: ReconciliationPolicy, scope: RerunScope): string[] {
  return [policySentence(policy), reviewEditsSentence(scope)].filter(
    (sentence): sentence is string => sentence !== null,
  )
}

function listedChanges(changes: string[]): string[] {
  if (changes.length === 0) return ['Only the layout or name of the flow changed.']
  if (changes.length <= MAX_LISTED_CHANGES) return changes
  const hidden = changes.length - MAX_LISTED_CHANGES
  return [...changes.slice(0, MAX_LISTED_CHANGES), `and ${hidden} more ${hidden === 1 ? 'change' : 'changes'}`]
}

export function buildRerunChoice(args: BuildRerunChoiceArgs): RerunChoiceContent {
  const startedAt = formatMoment(args.runStartedAt)
  const flowName = args.flowName?.trim() ? `“${args.flowName.trim()}”` : 'This flow'
  const changes = describeFlowChanges(args.originalSpec, args.currentSpec, {
    labelFor: (type) => nodeMetadata.find((meta) => meta.type === type)?.label ?? type,
    standardPromptFor: (type) => {
      const prompt = nodeMetadata.find((meta) => meta.type === type)?.defaultParams?.prompt
      return typeof prompt === 'string' ? prompt : undefined
    },
  })
  return {
    title: args.title,
    intro: `${flowName} was edited after this run started. Choose which version to run.`,
    note: args.note,
    original: {
      heading: 'Same settings as this run',
      detail: startedAt
        ? `The flow as it was when this run started, ${startedAt}.`
        : 'The flow as it was when this run started.',
      effects: effectsFor(args.originalPolicy, args.scope),
      actionLabel: 'Run with the same settings',
      replacesData: args.originalPolicy === 'replace',
    },
    updated: {
      heading: 'Current flow',
      detail: 'The flow as it is saved now, including your latest edits.',
      changes: listedChanges(changes),
      effects: effectsFor(args.updatedPolicy, args.scope),
      actionLabel: 'Run with the current flow',
      replacesData: args.updatedPolicy === 'replace',
    },
  }
}
