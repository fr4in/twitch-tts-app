export function matchNicks(suggestions: string[], query: string, limit = 8): string[] {
  const max = Math.max(0, Math.trunc(limit))
  if (max === 0) return []
  const normalizedQuery = query.trim().replace(/^[@#]+/, '').toLowerCase()
  const seen = new Set<string>()
  const unique: string[] = []
  for (const raw of suggestions) {
    const nick = String(raw || '').trim().toLowerCase()
    if (!nick || seen.has(nick)) continue
    seen.add(nick)
    unique.push(nick)
  }
  if (!normalizedQuery) return unique.slice(0, max)
  const prefix: string[] = []
  const contains: string[] = []
  for (const nick of unique) {
    if (nick.startsWith(normalizedQuery)) prefix.push(nick)
    else if (nick.includes(normalizedQuery)) contains.push(nick)
  }
  return [...prefix, ...contains].slice(0, max)
}
