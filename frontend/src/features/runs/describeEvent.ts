import type { RunEvent } from '../../lib/types'
import { shorten } from './Question'

/** Plain text for a progress step; null for bookkeeping the reader has no use for. */
export function describeEvent(e: Pick<RunEvent, 'type' | 'headline' | 'payload'>): string | null {
  if (e.type === 'budget.updated' || e.type.startsWith('model.')) return null
  if (e.headline) return e.headline
  const p = (e.payload ?? {}) as Record<string, unknown>
  switch (e.type) {
    case 'analysis.completed':
      return 'Worked out what the question asks'
    case 'retrieval.completed':
      return p.query ? `Looked for passages on “${shorten(String(p.query), 90)}”` : 'Looked for passages'
    case 'answer.drafted':
      return 'Drafted an answer'
    case 'citations.validated':
      return typeof p.citation_count === 'number' ? `Checked ${p.citation_count} citations` : 'Checked the citations'
    case 'judge.verdict':
      return 'Reviewed the draft'
  }
  const words = e.type.replace(/[._]/g, ' ')
  return words[0].toUpperCase() + words.slice(1)
}

const strings = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : [])

/** Progress steps to show. Lookups that follow each other become one step that lists their parts. */
export function toSteps(events: RunEvent[]) {
  const steps: (RunEvent & { text: string; parts: string[] })[] = []
  for (const e of events) {
    const text = describeEvent(e)
    if (text === null) continue
    const payload = (e.payload ?? {}) as Record<string, unknown>
    // The place in the line says nothing any more once the run has started.
    if (e.type === 'run.started' && steps.at(-1)?.type === 'run.queued') steps.pop()
    const last = steps.at(-1)
    if (e.type !== 'retrieval.completed') steps.push({ ...e, text, parts: strings(payload.parts) })
    else if (last?.type !== e.type) steps.push({ ...e, text, parts: strings([payload.query]) })
    else if (!last.parts.includes(String(payload.query))) {
      last.parts.push(String(payload.query))
      last.text = `Looked for passages on ${last.parts.length} parts of the question`
    }
  }
  return steps
}
