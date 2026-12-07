import { describe, expect, it } from 'vitest'

import { describeFlowChanges, type FlowChangeLookup } from '@/lib/flowChanges'

const lookup: FlowChangeLookup = {
  labelFor: (type) => ({ PersonExtract: 'Person Extract', ArticleMetadata: 'Article Metadata' })[type] ?? type,
  standardPromptFor: (type) => (type === 'PersonExtract' ? 'Extract people from {text}' : undefined),
}

const person = (params: Record<string, unknown>, id = 'node-8') => ({ id, type: 'PersonExtract', params })

describe('describeFlowChanges', () => {
  it('reports nothing when the flows match', () => {
    const spec = { nodes: [person({ model: 'a' })], edges: [] }
    expect(describeFlowChanges(spec, structuredClone(spec), lookup)).toEqual([])
  })

  it('names the settings that changed on a step', () => {
    const before = { nodes: [person({ model: 'a', llmTimeout: 600, prompt: 'Old prompt {text}' })] }
    const after = { nodes: [person({ model: 'b', llmTimeout: 900, prompt: 'New prompt {text}' })] }
    expect(describeFlowChanges(before, after, lookup)).toEqual([
      'Person Extract: prompt, AI model and time limit changed',
    ])
  })

  it('treats an empty prompt and the standard prompt as the same', () => {
    const before = { nodes: [person({ prompt: '' })] }
    const after = { nodes: [person({ prompt: 'Extract  people from {text}' })] }
    expect(describeFlowChanges(before, after, lookup)).toEqual([])
  })

  it('ignores settings that only describe how a prompt is built', () => {
    const before = { nodes: [person({ output_mode: 'compact', output_format: 'x' })] }
    const after = { nodes: [person({ output_format: 'y' })] }
    expect(describeFlowChanges(before, after, lookup)).toEqual([])
  })

  it('reports added and removed steps', () => {
    const before = { nodes: [person({}), { id: 'node-3', type: 'PlaceExtract', params: {} }] }
    const after = { nodes: [person({}), { id: 'node-9', type: 'ArticleMetadata', params: {} }] }
    expect(describeFlowChanges(before, after, lookup)).toEqual([
      'Added Article Metadata',
      'Removed PlaceExtract',
    ])
  })

  it('tells apart steps of the same type', () => {
    const meta = (id: string, model: string) => ({ id, type: 'ArticleMetadata', params: { model } })
    const before = { nodes: [meta('a', 'x'), meta('b', 'x')] }
    const after = { nodes: [meta('a', 'x'), meta('b', 'y')] }
    expect(describeFlowChanges(before, after, lookup)).toEqual(['Article Metadata (2 of 2): AI model changed'])
  })

  it('reports changed connections and ignores unknown settings order', () => {
    const before = { nodes: [], edges: [{ source: 'a', target: 'b' }] }
    const after = { nodes: [], edges: [{ source: 'a', target: 'c' }] }
    expect(describeFlowChanges(before, after, lookup)).toEqual(['Connections between steps changed'])
    expect(describeFlowChanges(null, after, lookup)).toEqual([])
  })
})
