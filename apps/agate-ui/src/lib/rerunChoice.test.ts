import { describe, expect, it } from 'vitest'

import { buildRerunChoice } from '@/lib/rerunChoice'

const spec = (params: Record<string, unknown>) => ({
  nodes: [{ id: 'node-1', type: 'PersonExtract', params }],
})

describe('buildRerunChoice', () => {
  it('describes both versions and what changed', () => {
    const content = buildRerunChoice({
      title: 'Rerun item?',
      scope: { kind: 'items', count: 1 },
      flowName: 'CPM archive',
      runStartedAt: '2026-12-03T20:14:00Z',
      originalSpec: spec({ model: 'a' }),
      currentSpec: spec({ model: 'b' }),
      originalPolicy: 'smart_merge',
      updatedPolicy: 'replace',
    })

    expect(content.intro).toBe('“CPM archive” was edited after this run started. Choose which version to run.')
    expect(content.original.heading).toBe('Same settings as this run')
    expect(content.original.detail).toMatch(/^The flow as it was when this run started, .+\.$/)
    expect(content.original.replacesData).toBe(false)
    expect(content.original.effects).toEqual([
      'It will update saved data from the flow while preserving changes made by editors.',
      'Review edits on this item will be cleared.',
    ])
    expect(content.updated.changes).toEqual(['Person Extract: AI model changed'])
    expect(content.updated.replacesData).toBe(true)
    expect(content.updated.effects[0]).toContain('replace existing saved data')
  })

  it('leaves out review edits when replaying a whole run and caps long change lists', () => {
    const nodes = (model: string) =>
      Array.from({ length: 8 }, (_, index) => ({
        id: `n${index}`,
        type: 'PersonExtract',
        params: { model },
      }))
    const content = buildRerunChoice({
      title: 'Replay run?',
      scope: { kind: 'replay_run' },
      originalSpec: { nodes: nodes('a') },
      currentSpec: { nodes: nodes('b') },
      originalPolicy: 'add_only',
      updatedPolicy: 'add_only',
    })

    expect(content.intro.startsWith('This flow was edited')).toBe(true)
    expect(content.original.detail).toBe('The flow as it was when this run started.')
    expect(content.original.effects).toHaveLength(1)
    expect(content.updated.changes).toHaveLength(7)
    expect(content.updated.changes?.[6]).toBe('and 2 more changes')
  })

  it('explains when only the layout changed', () => {
    const content = buildRerunChoice({
      title: 'Rerun item?',
      scope: { kind: 'items', count: 3 },
      originalSpec: spec({ model: 'a' }),
      currentSpec: spec({ model: 'a' }),
      originalPolicy: 'smart_merge',
      updatedPolicy: 'smart_merge',
    })
    expect(content.updated.changes).toEqual(['Only the layout or name of the flow changed.'])
    expect(content.original.effects[1]).toBe('Review edits on these 3 items will be cleared.')
  })
})
