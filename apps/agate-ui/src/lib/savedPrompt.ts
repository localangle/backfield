/**
 * Helpers for nodes whose prompt comes from the standard prompt unless a flow saves its own copy.
 * Matching ignores spacing and escaped braces, the same way the runtime compares prompts.
 */

function normalizePrompt(text: string): string {
  return text
    .replace(/\{\{([^}]+)\}\}/g, '{$1}')
    .replace(/\s+/g, ' ')
    .trim()
}

/** True when two prompts read the same, ignoring spacing and escaped braces. */
export function promptsMatch(a: unknown, b: unknown): boolean {
  const textA = typeof a === 'string' ? a : ''
  const textB = typeof b === 'string' ? b : ''
  return normalizePrompt(textA) === normalizePrompt(textB)
}

/** True when the saved prompt is a real copy that differs from the standard prompt. */
export function usesOwnPrompt(saved: unknown, standard: unknown): boolean {
  const savedText = typeof saved === 'string' ? saved : ''
  if (!savedText.trim()) return false
  return !promptsMatch(savedText, standard)
}

/** The prompt text to store: nothing when the text is just the standard prompt. */
export function promptToSave(edited: string, standard: unknown): string {
  return usesOwnPrompt(edited, standard) ? edited : ''
}
