import { useLayoutEffect, useRef, useState } from 'react'
import { threadPath, type Point } from '../../lib/curve'
import { THREADS } from '../facts/facts'
import { pick } from '../facts/pick'
import { useDraft } from '../runs/draftStore'

const X = [0, 0.25, 0.5, 0.75]
// Even nodes sit high with the title above, odd nodes low with the title below: the curve runs between them.
const Y = [86, 168, 98, 180]
const HEIGHT = 270

export function Threads() {
  const setDraft = useDraft((s) => s.setDraft)
  const [threads] = useState(() => pick(THREADS, 3))
  const [sel, setSel] = useState(0)
  const stage = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  useLayoutEffect(() => {
    const el = stage.current!
    const measure = () => setWidth(el.clientWidth)
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  const wide = width >= 680
  const pts = X.map((x, i): Point => [x * width + 7, Y[i]])
  return (
    <section className="threads" aria-labelledby="threads-h">
      <h2 id="threads-h">Or follow a thread</h2>
      <div className="starters">
        {threads.map((t, i) => (
          <button
            key={t.q}
            type="button"
            className={'starter' + (i === sel ? ' on' : '')}
            onMouseEnter={() => setSel(i)}
            onFocus={() => setSel(i)}
            onClick={() => (setSel(i), setDraft({ text: t.q }))}
          >
            {t.q}
          </button>
        ))}
      </div>
      <div ref={stage} className={'stage' + (wide ? ' wide' : '')} style={wide ? { height: HEIGHT } : undefined} aria-hidden="true">
        {wide && (
          <svg key={sel} width={width} height={HEIGHT}>
            <path className="draw" pathLength="1" d={threadPath([...pts, [width, 110]])} />
            {pts.map(([x, y]) => <circle key={x} cx={x} cy={y} r="6" />)}
          </svg>
        )}
        <ol key={'t' + sel}>
          {threads[sel].titles.map((title, i) => (
            <li
              key={title}
              style={wide ? { left: pts[i][0] - 7, width: width * 0.23, ...(i % 2 ? { top: Y[i] + 18 } : { bottom: HEIGHT - Y[i] + 16 }) } : undefined}
            >
              {title}
            </li>
          ))}
        </ol>
      </div>
    </section>
  )
}
