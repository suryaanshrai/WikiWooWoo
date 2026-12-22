import { describe, expect, it } from 'vitest'
import { FACTS, THREADS } from './facts'

const unique = (list: string[]) => new Set(list).size === list.length

describe('facts', () => {
  it.each(FACTS)('$title fits the design', ({ claim, title, quote, ask }) => {
    // Longer claims need a fourth line on the sign-in page, longer quotes a fourth line in the source.
    expect(claim.length).toBeGreaterThan(10)
    expect(claim.length).toBeLessThanOrEqual(50)
    expect(title.trim()).not.toBe('')
    expect(title.length).toBeLessThanOrEqual(30)
    expect(quote.trim()).not.toBe('')
    expect(quote.length).toBeLessThanOrEqual(95)
    expect(quote.split(/\s+/).length).toBeLessThanOrEqual(16)
    expect(ask).toMatch(/^.{10,80}\?$/)
  })

  it('has no duplicates', () => {
    expect(unique(FACTS.map((f) => f.claim))).toBe(true)
    expect(unique(FACTS.map((f) => f.title))).toBe(true)
    expect(unique(FACTS.map((f) => f.ask))).toBe(true)
  })
})

describe('threads', () => {
  it.each(THREADS)('$q fits the design', ({ q, titles }) => {
    expect(q).toMatch(/^.{10,55}\?$/)
    expect(titles).toHaveLength(4)
    expect(unique(titles)).toBe(true)
    for (const title of titles) {
      expect(title.trim()).not.toBe('')
      expect(title.length).toBeLessThanOrEqual(26)
    }
  })

  it('has no duplicate question', () => {
    expect(unique(THREADS.map((t) => t.q))).toBe(true)
  })
})
