import { useEffect, useState } from 'react'
import { useMedia } from '../../app/hooks'
import { Icon } from '../../app/Icon'
import { FACTS } from './facts'
import { pick } from './pick'

export const FACT_MS = 10_000

/** The signature in miniature: a claim, the thread, and the sentence that proves it. Decoration only. */
export function Specimen() {
  const [facts] = useState(() => pick(FACTS, FACTS.length))
  const [turn, setTurn] = useState(0)
  const [paused, setPaused] = useState(false)
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)
  const still = useMedia('(prefers-reduced-motion: reduce)')
  const running = !still && !paused && !hovered && !focused

  useEffect(() => {
    if (!running) return
    const timer = setInterval(() => !document.hidden && setTurn((n) => n + 1), FACT_MS)
    return () => clearInterval(timer)
  }, [running])

  const fact = facts[turn % facts.length]
  return (
    <div className="specimen">
      {/* The key restarts the drawing for every new fact. */}
      <div key={turn} className="specimen-fact" aria-hidden="true" onPointerEnter={() => setHovered(true)} onPointerLeave={() => setHovered(false)}>
        <p className="specimen-claim"><span>{fact.claim}</span></p>
        <svg width="360" height="120" viewBox="0 0 360 120">
          <circle cx="12" cy="8" r="6" />
          <path className="draw" pathLength="1" d="M 12 8 C 12 96 290 24 290 120" />
        </svg>
        <div className="specimen-source">
          <strong>{fact.title}</strong>
          <p>{fact.quote}</p>
        </div>
      </div>
      {!still && (
        <button
          type="button"
          className="icon-btn"
          aria-label="Pause the changing facts"
          aria-pressed={paused}
          onClick={() => setPaused((v) => !v)}
          // A mouse click also focuses the button. Only keyboard focus may hold the fact.
          onFocus={(e) => setFocused(e.target.matches(':focus-visible'))}
          onBlur={() => setFocused(false)}
        >
          <Icon name={paused ? 'play' : 'pause'} />
        </button>
      )}
    </div>
  )
}
