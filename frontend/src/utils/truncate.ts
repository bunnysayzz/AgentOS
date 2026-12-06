/**
 * Shorten `text` to at most `maxLength` characters without cutting a word
 * in half. Returns the text unchanged when it already fits. Otherwise cuts
 * at the last space at or before the limit and appends an ellipsis, so the
 * reader can tell there is more. Falls back to a hard cut when the text has
 * no space before the limit (e.g. a single long word).
 */
export function truncateAtWord(text: string, maxLength: number): string {
  if (text.length <= maxLength) return text
  const cut = text.slice(0, maxLength)
  const lastSpace = cut.lastIndexOf(' ')
  if (lastSpace <= 0) return `${cut}…`
  return `${cut.slice(0, lastSpace)}…`
}
