import { useEffect, useRef, useState } from 'react'
import type { Answer, Citation } from '../../lib/types'
import { useTrace } from './traceStore'

const WIKI = 'https://en.wikipedia.org/'
/** Defense in depth: only render links that point at English Wikipedia. */
const safe = (u: string) => (u.startsWith(WIKI) ? u : undefined)

function CitationChip({ c }: { c: Citation }) {
  const { setActive, setPinned } = useTrace()
  const [open, setOpen] = useState(false)
  const toggle = (v: boolean) => (setOpen(v), setPinned(v ? c.citation_no : null))
  const ref = useRef<HTMLSpanElement>(null)
  useEffect(() => {
    if (!open) return
    const onDoc = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && toggle(false)
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && toggle(false)
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onKey)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])
  return (
    <span className="cite-wrap" ref={ref}>
      <button
        type="button"
        className="chip"
        aria-expanded={open}
        aria-label={`Source ${c.citation_no}: ${c.title}`}
        onClick={() => toggle(!open)}
        onMouseEnter={() => setActive(c.citation_no)}
        onMouseLeave={() => setActive(null)}
        onFocus={() => setActive(c.citation_no)}
        onBlur={() => setActive(null)}
      >
        {c.citation_no}
      </button>
      {open && (
        <div className="popover" role="dialog" aria-label={`Source ${c.citation_no}`}>
          <strong>{c.title}</strong>
          {c.section_path.length > 0 && <div className="muted">{c.section_path.join(' › ')}</div>}
          <blockquote>{c.passage_text}</blockquote>
          {safe(c.url) && <a href={c.url} target="_blank" rel="noopener noreferrer">Open passage</a>}
          {safe(c.permalink) && <> · <a href={c.permalink} target="_blank" rel="noopener noreferrer">Revision permalink</a></>}
        </div>
      )}
    </span>
  )
}

export function SourcesRail({ citations }: { citations: Citation[] }) {
  const { active, pinned } = useTrace()
  const hot = active ?? pinned
  if (!citations.length) return null
  return (
    <aside className="rail" aria-label="Sources">
      <h2>Sources</h2>
      {citations.map((c) => (
        <div key={c.citation_no} className={'source' + (hot === c.citation_no ? ' trace' : '')} data-trace={hot === c.citation_no}>
          <strong>[{c.citation_no}] {c.title}</strong>
          <blockquote>{c.passage_text}</blockquote>
          {safe(c.permalink) && <a href={c.permalink} target="_blank" rel="noopener noreferrer">Revision permalink</a>}
        </div>
      ))}
    </aside>
  )
}

export function AnswerView({ answer }: { answer: Answer | null }) {
  const { active, pinned } = useTrace()
  const hot = active ?? pinned
  if (!answer) return (
    <div aria-busy="true" aria-label="Preparing answer" style={{ display: 'grid', gap: 8 }}>
      <div className="skeleton" /><div className="skeleton" style={{ width: '80%' }} />
    </div>
  )
  const byLabel = new Map(answer.citations.map((c) => [c.evidence_label, c]))
  return (
    <div className="layout has-rail">
      <article className="answer">
        {answer.interpretation && <p className="muted">Interpreted as: {answer.interpretation}</p>}
        {answer.sections.map((s, i) => (
          <section key={i}>
            {s.heading && <h3>{s.heading}</h3>}
            <p>
              {s.claims.map((cl, j) => {
                const cits = cl.evidence_labels.map((l) => byLabel.get(l)).filter((c): c is Citation => !!c)
                const traced = hot !== null && cits.some((c) => c.citation_no === hot)
                return (
                  <span key={j}>
                    <span className={'claim' + (traced ? ' trace' : '')} data-trace={traced}>{cl.text}</span>
                    {cits.map((c) => <CitationChip key={c.citation_no} c={c} />)}{' '}
                  </span>
                )
              })}
            </p>
          </section>
        ))}
        {answer.gaps.length > 0 && (
          <aside className="gaps" aria-label="Gaps and limitations">
            <strong>Gaps and limitations</strong>
            <ul>{answer.gaps.map((g, i) => <li key={i}>{g.detail}</li>)}</ul>
          </aside>
        )}
      </article>
      <SourcesRail citations={answer.citations} />
    </div>
  )
}
