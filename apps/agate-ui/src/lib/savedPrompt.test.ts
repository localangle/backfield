import { describe, expect, it } from 'vitest'

import { promptToSave, usesOwnPrompt } from '@/lib/savedPrompt'

describe('saved prompts', () => {
  it('treats an empty saved prompt as the standard prompt', () => {
    expect(usesOwnPrompt('', 'Extract people from {text}')).toBe(false)
    expect(usesOwnPrompt(undefined, 'Extract people from {text}')).toBe(false)
  })

  it('ignores spacing and escaped braces when comparing', () => {
    expect(usesOwnPrompt('Extract  people\nReturn { "people": [] }', 'Extract people Return {{ "people": [] }}')).toBe(
      false,
    )
  })

  it('detects a copy that differs from the standard prompt', () => {
    expect(usesOwnPrompt('Only elected officials from {text}', 'Extract people from {text}')).toBe(true)
  })

  it('saves nothing when the edited text equals the standard prompt', () => {
    expect(promptToSave('Extract people from {text}', 'Extract people from {text}')).toBe('')
    expect(promptToSave('Only elected officials', 'Extract people from {text}')).toBe('Only elected officials')
  })
})
