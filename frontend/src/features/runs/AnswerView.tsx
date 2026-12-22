import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import type { Answer, Citation } from '../../lib/types'

const WIKI = 'https://en.wikipedia.org/'
/** Defense in depth: only render links that point at English Wikipedia. */
const safe = (u: string) => (u.startsWith(WIKI) ? u : undefined)

/** Display only: extracted passages carry spaces before punctuation ("Mars . The"). */
const tidy = (s: string) => s.replace(/\s+([.,;:!?)\]]|['’]s\b)/g, '$1').replace(/([([])\s+/g, '$1')

const sectionLabel = (c: Citation) => c.section_path.filter((p) => p !== c.title).join(' › ')

/** The article's own lead image, linked to the page that names its author and licence. */
function LeadPicture({ c }: { c: Citation }) {
  const [broken, setBroken] = useState(false)
  if (!c.picture?.url.startsWith('https://upload.wikimedia.org/') || !safe(c.picture.page_url) || broken) return null
  const { url, width, height, page_url } = c.picture
  return (
    <a className="lead-picture" href={page_url} target="_blank" rel="noopener noreferrer">
      <img
        src={url} width={width} height={height} alt={`Lead image of the Wikipedia article ${c.title}`}
        loading="lazy" referrerPolicy="no-referrer" onError={() => setBroken(true)}
      />
      Author and licence
    </a>
  )
}

/** The citation being traced, and the chip the thread starts from. */
interface Hot { no: number; claim: string; chip: HTMLElement }

interface ChipProps {
  c: Citation
  claim: string
  onActive: (h: Hot | null) => void
  onPinned: (h: Hot | null) => void
}

function CitationChip({ c, claim, onActive, onPinned }: ChipProps) {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLSpanElement>(null)
  const chip = useRef<HTMLButtonElement>(null)
  const pop = useRef<HTMLSpanElement>(null)
  const passageId = useId()
  const hot = () => ({ no: c.citation_no, claim, chip: chip.current! })
  const toggle = (v: boolean) => (setOpen(v), onPinned(v ? hot() : null))

  useEffect(() => {
    if (!open) return
    const onDoc = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && toggle(false)
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      if (ref.current?.contains(document.activeElement)) chip.current?.focus()
      toggle(false)
    }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onKey)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  // Below the chip and left aligned, unless that leaves the viewport: then shift left or flip above.
  useLayoutEffect(() => {
    const el = pop.current
    if (!open || !el) return
    const place = () => {
      const a = chip.current!.getBoundingClientRect()
      const base = ref.current!.getBoundingClientRect()
      const { offsetWidth: w, offsetHeight: h } = el
      // keep off a rail that sits beside the answer: the traced source and its thread are there
      const layout = ref.current!.closest('.layout')
      const rail = layout?.querySelector('.rail')?.getBoundingClientRect()
      const beside = rail && rail.left >= layout!.querySelector('.answer')!.getBoundingClientRect().right
      const right = beside && rail.width ? rail.left - 16 : document.documentElement.clientWidth - 8
      const x = Math.max(8, Math.min(a.left, right - w))
      const below = a.bottom + 8
      const y = below + h > window.innerHeight - 8 ? Math.max(8, a.top - h - 8) : below
      el.style.left = `${x - base.left}px`
      el.style.top = `${y - base.top}px`
    }
    place()
    window.addEventListener('resize', place)
    return () => window.removeEventListener('resize', place)
  }, [open])

  return (
    <span className="cite-wrap" ref={ref}>
      <button
        ref={chip}
        type="button"
        className="chip"
        aria-expanded={open}
        aria-label={`Source ${c.citation_no}: ${c.title}`}
        onClick={() => toggle(!open)}
        onMouseEnter={() => onActive(hot())}
        onMouseLeave={() => onActive(null)}
        onFocus={() => onActive(hot())}
        onBlur={() => onActive(null)}
      >
        {c.citation_no}
      </button>
      {open && (
        // spans, not divs: this sits inside the answer's <p>
        <span className="popover" role="dialog" aria-label={`Source ${c.citation_no}`} ref={pop}>
          <strong>{c.title}</strong>
          <LeadPicture c={c} />
          {sectionLabel(c) && <span className="section">{sectionLabel(c)}</span>}
          <span className="passage" id={passageId} role="region" aria-label="Passage" tabIndex={0}>{tidy(c.passage_text)}</span>
          <span className="links">
            {safe(c.url) && <a href={c.url} target="_blank" rel="noopener noreferrer">Open passage</a>}
            {safe(c.permalink) && <a href={c.permalink} target="_blank" rel="noopener noreferrer">Revision permalink</a>}
          </span>
        </span>
      )}
    </span>
  )
}

function SourcesRail({ citations, hot }: { citations: Citation[]; hot: number | null }) {
  if (!citations.length) return null
  return (
    <aside className="rail" aria-label="Sources">
      <h3>Sources</h3>
      {citations.map((c, i) => (
        <div key={c.citation_no} className={'source' + (hot === c.citation_no ? ' trace' : '')} data-no={c.citation_no} data-trace={hot === c.citation_no}>
          <strong>[{c.citation_no}] {c.title}</strong>
          {sectionLabel(c) && <span className="section">{sectionLabel(c)}</span>}
          <blockquote>{tidy(c.passage_text)}</blockquote>
          {safe(c.permalink) && <a href={c.permalink} target="_blank" rel="noopener noreferrer">Revision permalink</a>}
          {citations.findIndex((other) => other.page_id === c.page_id) === i && <LeadPicture c={c} />}
        </div>
      ))}
    </aside>
  )
}

/** Draws the thread from the traced chip to its source in the rail; nothing when the rail is stacked below. */
function TraceThread({ layout, hot }: { layout: React.RefObject<HTMLDivElement | null>; hot: Hot }) {
  const [d, setD] = useState('')
  useLayoutEffect(() => {
    // bring the traced source into the rail's own view (a no-op when the rail is stacked and unscrollable)
    const box = layout.current?.querySelector('.rail')
    const target = box?.querySelector(`.source[data-no="${hot.no}"]`)?.getBoundingClientRect()
    const frame = box?.getBoundingClientRect()
    if (box && target && frame && (target.top < frame.top || target.bottom > frame.bottom)) box.scrollTop += target.top - frame.top - 32
    const measure = () => {
      const root = layout.current
      const card = root?.querySelector(`.source[data-no="${hot.no}"]`)
      const rail = root?.querySelector('.rail')
      const article = root?.querySelector('.answer')
      if (!root || !card || !rail || !article) return
      const to = card.getBoundingClientRect()
      const frame = rail.getBoundingClientRect()
      if (frame.left < article.getBoundingClientRect().right) return setD('')
      const base = root.getBoundingClientRect()
      const from = hot.chip.getBoundingClientRect()
      const main = root.closest('.main')
      const top = main?.getBoundingClientRect().top ?? 0
      const bottom = Math.min(frame.bottom, main?.querySelector('.composer-wrap')?.getBoundingClientRect().top ?? window.innerHeight)
      const x1 = from.right - base.left
      const y1 = from.top + from.height / 2 - base.top
      const x2 = to.left - base.left
      const y2 = Math.max(top + 12, Math.min(to.top + 24, bottom - 12)) - base.top
      const bend = Math.max(48, (x2 - x1) / 2)
      setD(`M ${x1} ${y1} C ${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`)
    }
    measure()
    window.addEventListener('resize', measure)
    window.addEventListener('scroll', measure, true)
    return () => {
      window.removeEventListener('resize', measure)
      window.removeEventListener('scroll', measure, true)
    }
  }, [layout, hot])
  if (!d) return null
  return (
    <svg className="trace-svg" aria-hidden="true">
      <path className="edge draw" pathLength="1" d={d} />
      <path className="ink draw" pathLength="1" d={d} />
    </svg>
  )
}

export function AnswerView({ answer }: { answer: Answer | null }) {
  // Local on purpose: citation numbers restart in every run of a chat.
  const [active, setActive] = useState<Hot | null>(null)
  const [pinned, setPinned] = useState<Hot | null>(null)
  const layout = useRef<HTMLDivElement>(null)
  const hot = active ?? pinned
  if (!answer) return (
    <div role="status" aria-busy="true" aria-label="Preparing answer" className="pending">
      <div className="skeleton" /><div className="skeleton" /><div className="skeleton short" />
    </div>
  )
  const byLabel = new Map(answer.citations.map((c) => [c.evidence_label, c]))
  return (
    <div className="answer-box">
      <div className="layout" ref={layout}>
        <article className="answer">
          {answer.interpretation && <p className="interpretation">Interpreted as: {answer.interpretation}</p>}
          {answer.sections.map((s, i) => (
            <section key={i}>
              {s.heading && <h3>{s.heading}</h3>}
              <p>
                {s.claims.map((cl, j) => {
                  const cits = cl.evidence_labels.map((l) => byLabel.get(l)).filter((c): c is Citation => !!c)
                  const key = `${i}.${j}`
                  const traced = hot?.claim === key
                  return (
                    <span key={j}>
                      <span className={'claim' + (traced ? ' trace' : '')} data-trace={traced}>{cl.text}</span>
                      {cits.map((c) => <CitationChip key={c.citation_no} c={c} claim={key} onActive={setActive} onPinned={setPinned} />)}{' '}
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
        <SourcesRail citations={answer.citations} hot={hot?.no ?? null} />
        {hot && <TraceThread key={hot.claim + ':' + hot.no} layout={layout} hot={hot} />}
      </div>
    </div>
  )
}
