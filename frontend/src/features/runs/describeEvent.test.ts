import { describe, expect, it } from 'vitest'
import { describeEvent } from './describeEvent'

const ev = (type: string, payload = {}, headline: string | null = null) => ({ type, payload, headline })

describe('describeEvent', () => {
  it('never shows a raw event type', () => {
    expect(describeEvent(ev('retrieval.completed', { query: 'Mercury' }))).toBe('Looked for passages on “Mercury”')
    expect(describeEvent(ev('citations.validated', { citation_count: 4 }))).toBe('Checked 4 citations')
    expect(describeEvent(ev('article.fetch_failed'))).toBe('Article fetch failed')
    expect(describeEvent(ev('stage.started', {}, 'Searching Wikipedia'))).toBe('Searching Wikipedia')
  })
  it('drops bookkeeping events', () => {
    expect(describeEvent(ev('budget.updated'))).toBeNull()
    expect(describeEvent(ev('model.fallback'))).toBeNull()
  })
})
