import { describe, expect, it } from 'vitest'
import type { RunEvent } from '../../lib/types'
import { describeEvent, toSteps } from './describeEvent'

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

describe('toSteps', () => {
  const lookup = (seq: number, query: string) => ({ ...ev('retrieval.completed', { query }), seq, visibility: 'detail' }) as unknown as RunEvent
  it('joins lookups that follow each other and drops repeats', () => {
    const steps = toSteps([lookup(1, 'Go'), lookup(2, 'Rust'), lookup(3, 'Go'), { ...lookup(4, ''), type: 'answer.drafted' }, lookup(5, 'Go')])
    expect(steps.map((s) => [s.text, s.parts])).toEqual([
      ['Looked for passages on 2 parts of the question', ['Go', 'Rust']],
      ['Drafted an answer', []],
      ['Looked for passages on “Go”', ['Go']],
    ])
  })
  it('keeps a long pasted query on one line', () => {
    const [step] = toSteps([lookup(1, 'Check this:\n\n' + 'a claim '.repeat(100))])
    expect(step.text).not.toContain('\n')
    expect(step.text.length).toBeLessThan(130)
  })

  it('shows the place in the line only until the run has started', () => {
    const queued = { ...lookup(1, ''), type: 'run.queued', headline: 'Waiting in line (position 1)' }
    const started = { ...lookup(2, ''), type: 'run.started', headline: 'Getting started' }
    expect(toSteps([queued]).map((s) => s.text)).toEqual(['Waiting in line (position 1)'])
    expect(toSteps([queued, started]).map((s) => s.text)).toEqual(['Getting started'])
  })
})
