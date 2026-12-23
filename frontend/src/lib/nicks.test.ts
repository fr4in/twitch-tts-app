import { describe, expect, it } from 'vitest'
import { matchNicks } from './nicks'

describe('nick suggestions', () => {
  const source = ['viewer', 'Viewer', 'viewer2', 'superviewer', 'moderator', 'guy']

  it('dedupes case-insensitively and prefers prefix matches', () => {
    expect(matchNicks(source, 'view')).toEqual(['viewer', 'viewer2', 'superviewer'])
    expect(matchNicks(source, '@VIEW')).toEqual(['viewer', 'viewer2', 'superviewer'])
    expect(matchNicks(source, 'viewer')).toEqual(['viewer', 'viewer2', 'superviewer'])
    expect(matchNicks(source, 'ERAT')).toEqual(['moderator'])
  })

  it('returns recent list for empty query and respects limit', () => {
    expect(matchNicks(source, '')).toEqual([
      'viewer',
      'viewer2',
      'superviewer',
      'moderator',
      'guy',
    ])
    expect(matchNicks(source, '', 2)).toEqual(['viewer', 'viewer2'])
    expect(matchNicks(source, 'zzz')).toEqual([])
    expect(matchNicks(source, 'vie', 0)).toEqual([])
  })
})
