import { describe, expect, it } from 'vitest'

import {
  getMiddleNodeDefaultData,
  getOutputBookendDefaultData,
} from '@/lib/flowBuilderDefaults'

describe('project Stylebook inheritance', () => {
  it('does not add a Stylebook choice to new runtime nodes', () => {
    expect(getMiddleNodeDefaultData('GeocodeAgent')).not.toHaveProperty('stylebook_id')
    expect(getMiddleNodeDefaultData('GeocodeAgent')).not.toHaveProperty('stylebookId')
    expect(getOutputBookendDefaultData('DBOutput')).not.toHaveProperty('stylebook_id')
    expect(getOutputBookendDefaultData('DBOutput')).not.toHaveProperty('stylebookId')
  })
})

describe('standard extraction prompts', () => {
  it.each(['PersonExtract', 'OrganizationExtract', 'PlaceExtract'])(
    'does not copy the standard prompt into a new %s node',
    (type) => {
      const data = getMiddleNodeDefaultData(type)
      expect(data).not.toHaveProperty('prompt')
      expect(data).not.toHaveProperty('output_format')
      expect(data).toHaveProperty('prompt_file')
    },
  )
})
