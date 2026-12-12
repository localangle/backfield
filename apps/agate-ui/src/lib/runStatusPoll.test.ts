import { describe, expect, it } from 'vitest'
import type { Run } from '@/lib/api'
import { mergeRunStatusPoll, runStatusPollFieldsChanged } from '@/lib/runStatusPoll'

function baseRun(overrides: Partial<Run> = {}): Run {
  return {
    id: 'run-1',
    graph_id: 'g1',
    project_id: 1,
    status: 'running',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:01:00Z',
    total_items: 10,
    pending_items: 5,
    running_items: 2,
    succeeded_items: 3,
    failed_items: 0,
    needs_attention_items: 0,
    error: null,
    items: null,
    node_outputs: null,
    estimated_ai_cost_total: 1.25,
    estimated_ai_cost_total_incomplete: false,
    graph_spec_snapshot_json: '{"nodes":[]}',
    flow_changed_since_run: false,
    ...overrides,
  }
}

describe('runStatusPollFieldsChanged', () => {
  it('is false when poll-relevant fields match', () => {
    const previous = baseRun()
    const next = baseRun({ graph_spec_snapshot_json: undefined })
    expect(runStatusPollFieldsChanged(previous, next)).toBe(false)
  })

  it('is true when counters change', () => {
    const previous = baseRun()
    const next = baseRun({ succeeded_items: 4, pending_items: 4 })
    expect(runStatusPollFieldsChanged(previous, next)).toBe(true)
  })
})

describe('mergeRunStatusPoll', () => {
  it('keeps the prior snapshot when the poll omits it', () => {
    const previous = baseRun({ graph_spec_snapshot_json: '{"nodes":[{"id":"n1"}]}' })
    const polled = baseRun({
      succeeded_items: 4,
      graph_spec_snapshot_json: undefined,
    })
    const merged = mergeRunStatusPoll(previous, polled)
    expect(merged.succeeded_items).toBe(4)
    expect(merged.graph_spec_snapshot_json).toBe('{"nodes":[{"id":"n1"}]}')
  })

  it('prefers a snapshot from the poll when present', () => {
    const previous = baseRun({ graph_spec_snapshot_json: '{"old":true}' })
    const polled = baseRun({ graph_spec_snapshot_json: '{"new":true}' })
    expect(mergeRunStatusPoll(previous, polled).graph_spec_snapshot_json).toBe('{"new":true}')
  })
})
