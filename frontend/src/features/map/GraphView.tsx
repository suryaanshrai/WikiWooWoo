import { useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { flushSync } from 'react-dom'
import { threadPath, threadPoint, type Point } from '../../lib/curve'
import type { ResearchMap } from '../../lib/types'
import { SIZE, articleId, buildGraph, questionId, type MapEdge, type MapNode } from './graph'

const MIN_ZOOM = 0.25
const MAX_ZOOM = 2
const READABLE_ZOOM = 0.75
const DIRECTIONS: Record<string, Point> = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] }

/** Threads tie the markers together, which sit at the left end of each node. */
const markerAt = (n: MapNode): Point => [n.x - SIZE[n.kind].width / 2 + 8, n.y]

/** The nearest node in the direction of an arrow key; a sideways offset counts double. */
function neighbour(nodes: MapNode[], from: MapNode, [dx, dy]: Point) {
  let best: MapNode | undefined
  let bestDistance = Infinity
  for (const n of nodes) {
    const ahead = (n.x - from.x) * dx + (n.y - from.y) * dy
    const aside = Math.abs((n.x - from.x) * dy) + Math.abs((n.y - from.y) * dx)
    if (ahead > 0 && ahead + 2 * aside < bestDistance) {
      best = n
      bestDistance = ahead + 2 * aside
    }
  }
  return best
}

const fingerDistance = (t: TouchList) => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY)

interface Props {
  map: ResearchMap
  selected: string | null
  onSelect: (id: string) => void
}

export function GraphView({ map, selected, onSelect }: Props) {
  const graph = useMemo(() => buildGraph(map), [map])
  const [zoom, setZoom] = useState(1)
  const [focused, setFocused] = useState<string | null>(null)
  const view = useRef<HTMLDivElement>(null)

  /** Zoom while the middle of the view stays in place. */
  const zoomTo = (wanted: number) => {
    const el = view.current!
    const next = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, wanted))
    const middleX = (el.scrollLeft + el.clientWidth / 2) / zoom
    const middleY = (el.scrollTop + el.clientHeight / 2) / zoom
    flushSync(() => setZoom(next))
    el.scrollLeft = middleX * next - el.clientWidth / 2
    el.scrollTop = middleY * next - el.clientHeight / 2
  }
  const fitZoom = () => Math.min(1, view.current!.clientWidth / graph.width, view.current!.clientHeight / graph.height)

  // Open with the whole map in view, but never too small to read.
  useLayoutEffect(() => {
    const el = view.current!
    const start = Math.max(READABLE_ZOOM, fitZoom())
    setZoom(start)
    requestAnimationFrame(() => {
      el.scrollLeft = (graph.width * start - el.clientWidth) / 2
      el.scrollTop = (graph.height * start - el.clientHeight) / 2
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // The browser pans by scrolling; Ctrl + wheel and two fingers zoom. React cannot cancel these events.
  const zoomBy = useEffectEvent((factor: number) => zoomTo(zoom * factor))
  useEffect(() => {
    const el = view.current!
    let distance = 0
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return
      e.preventDefault()
      zoomBy(Math.exp(-e.deltaY / 300))
    }
    const onTouchStart = (e: TouchEvent) => {
      if (e.touches.length === 2) distance = fingerDistance(e.touches)
    }
    const onTouchMove = (e: TouchEvent) => {
      if (e.touches.length !== 2) return
      e.preventDefault()
      const next = fingerDistance(e.touches)
      zoomBy(next / distance)
      distance = next
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    el.addEventListener('touchstart', onTouchStart, { passive: true })
    el.addEventListener('touchmove', onTouchMove, { passive: false })
    return () => {
      el.removeEventListener('wheel', onWheel)
      el.removeEventListener('touchstart', onTouchStart)
      el.removeEventListener('touchmove', onTouchMove)
    }
  }, [])

  const dragWithMouse = (e: PointerEvent) => {
    if (e.pointerType === 'mouse' && e.buttons === 1) view.current!.scrollBy(-e.movementX, -e.movementY)
  }
  const moveFocus = (e: KeyboardEvent, from: MapNode) => {
    const direction = DIRECTIONS[e.key]
    if (!direction) return
    e.preventDefault()
    const next = neighbour(graph.nodes, from, direction)
    if (next) document.getElementById(next.id)?.focus()
  }

  const isActive = (e: MapEdge) => e.source.id === selected || e.target.id === selected
  const related = new Set(graph.edges.filter(isActive).flatMap((e) => [e.source.id, e.target.id]))
  const claims = map.questions.find((q) => questionId(q.run_id) === selected)?.claims ?? []
  const tabStop = [focused, selected].find((id) => graph.nodes.some((n) => n.id === id)) ?? graph.nodes[0].id
  const path = (e: MapEdge) => threadPath([markerAt(e.source), markerAt(e.target)])

  return (
    <div className="map-graph">
      <div
        ref={view}
        className="map-view"
        role="group"
        aria-label="Research graph. Arrow keys move between nodes, Enter shows the details."
        onPointerMove={dragWithMouse}
      >
        <div className={'map-stage' + (selected ? ' has-selection' : '')} style={{ width: graph.width, height: graph.height, zoom }}>
          <svg width={graph.width} height={graph.height} aria-hidden="true">
            {graph.edges.map((e) => (
              <path key={e.source.id + e.target.id} className={`draw ${e.target.kind}`} pathLength="1" d={path(e)} />
            ))}
            {graph.edges.filter(isActive).map((e) => (
              <g key={selected + e.source.id + e.target.id} className={`active ${e.target.kind}`}>
                <path className="edge draw" pathLength="1" d={path(e)} />
                <path className="ink draw" pathLength="1" d={path(e)} />
              </g>
            ))}
          </svg>
          {graph.nodes.map((n) => (
            <button
              key={n.id}
              id={n.id}
              type="button"
              className={`map-node ${n.kind}` + (related.has(n.id) ? ' related' : '')}
              style={{ left: n.x - SIZE[n.kind].width / 2, top: n.y, maxWidth: SIZE[n.kind].width }}
              tabIndex={n.id === tabStop ? 0 : -1}
              aria-pressed={n.id === selected}
              title={n.label}
              onClick={() => onSelect(n.id)}
              onFocus={() => setFocused(n.id)}
              onKeyDown={(e) => moveFocus(e, n)}
            >
              <i className="shape" />
              <span className="map-label"><span className="sr-only">{n.kind}: </span>{n.label}</span>
            </button>
          ))}
          <svg className="map-claims" width={graph.width} height={graph.height} aria-hidden="true">
            {graph.edges.filter(isActive).map((e) => {
              const numbers = claims.flatMap((c, i) => (c.page_ids.some((p) => articleId(p) === e.target.id) ? [i + 1] : []))
              return numbers.map((number, i) => {
                const [x, y] = threadPoint(markerAt(e.source), markerAt(e.target), (i + 1) / (numbers.length + 1))
                return (
                  <g key={e.target.id + number} transform={`translate(${x} ${y})`}>
                    <circle r="10" />
                    <text dy="4">{number}</text>
                  </g>
                )
              })
            })}
          </svg>
        </div>
      </div>
      <div className="map-zoom" role="group" aria-label="Zoom">
        <button type="button" className="btn" aria-label="Zoom out" onClick={() => zoomTo(zoom / 1.25)}>−</button>
        <button type="button" className="btn" aria-label="Zoom in" onClick={() => zoomTo(zoom * 1.25)}>+</button>
        <button type="button" className="btn" onClick={() => zoomTo(fitZoom())}>Show all</button>
      </div>
    </div>
  )
}
