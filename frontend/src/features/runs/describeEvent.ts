import type { RunEvent } from '../../lib/types'

/** Plain text for a progress step; null for bookkeeping the reader has no use for. */
export function describeEvent(e: Pick<RunEvent, 'type' | 'headline' | 'payload'>): string | null {
  if (e.type === 'budget.updated' || e.type.startsWith('model.')) return null
  if (e.headline) return e.headline
  const p = (e.payload ?? {}) as Record<string, unknown>
  switch (e.type) {
    case 'analysis.completed':
      return 'Worked out what the question asks'
    case 'retrieval.completed':
      return p.query ? `Looked for passages on “${p.query}”` : 'Looked for passages'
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
