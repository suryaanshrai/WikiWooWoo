import { useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent, type SyntheticEvent } from 'react'
import { flushSync } from 'react-dom'
import { useMedia } from '../../app/hooks'
import type { Point } from '../../lib/curve'
import type { ResearchMap } from '../../lib/types'
import { MapNode } from './MapNode'
import { MapPreview } from './MapPreview'
import { MapThread } from './MapThread'
import { articleId, buildGraph, questionId, type MapEdge, type MapNode as Node } from './graph'
import { linkedIds } from './insights'
import { useSprings } from './motion'

const MIN_ZOOM = 0.2
const MAX_ZOOM = 2
const READABLE_ZOOM = 0.75
/** Below this zoom only groups keep their labels; the others would be too small to read. */
const FAR_ZOOM = 0.62
/** The search field above and the zoom buttons below cover this much of the view. */
const TOOLS_HEIGHT = 112
const DRAG_FROM_PX = 4
const DIRECTIONS: Record<string, Point> = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] }

/** The nearest node in the direction of an arrow key; a sideways offset counts double. */
function neighbour(nodes: Node[], from: Node, [dx, dy]: Point) {
  let best: Node | undefined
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
  hovered: string | null
  showRelations: boolean
  /** Nodes found by the search field, or null when it is empty. */
  found: string[] | null
  onSelect: (id: string | null) => void
  onHover: (id: string | null) => void
}

export function GraphView({ map, selected, hovered, showRelations, found, onSelect, onHover }: Props) {
  const graph = useMemo(() => buildGraph(map), [map])
  const calm = useMedia('(prefers-reduced-motion: reduce)')
  const springs = useSprings(graph, calm)
  const [zoom, setZoom] = useState(1)
  const [focused, setFocused] = useState<string | null>(null)
  const [preview, setPreview] = useState<string | null>(null)
  const view = useRef<HTMLDivElement>(null)
  const drag = useRef<{ node: Node; startX: number; startY: number; moved: boolean } | null>(null)

  /** Zoom while the middle of the view stays in place. */
  const zoomTo = (wanted: number) => {
    const el = view.current!
    const next = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, wanted))
    const middleX = (el.scrollLeft + el.clientWidth / 2) / zoom
    const middleY = (el.scrollTop + el.clientHeight / 2) / zoom
    flushSync(() => { setZoom(next); setPreview(null) })
    el.scrollLeft = middleX * next - el.clientWidth / 2
    el.scrollTop = middleY * next - el.clientHeight / 2
  }
  const fitZoom = () => Math.min(1, view.current!.clientWidth / graph.width, (view.current!.clientHeight - TOOLS_HEIGHT) / graph.height)

  // Open with the whole map in view.
  useLayoutEffect(() => {
    const el = view.current!
    const fit = fitZoom()
    setZoom(fit)
    requestAnimationFrame(() => {
      if (selected) return
      el.scrollLeft = (graph.width * fit - el.clientWidth) / 2
      el.scrollTop = (graph.height * fit + TOOLS_HEIGHT - el.clientHeight) / 2
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const showSelected = useEffectEvent((id: string) => {
    const node = graph.nodes.find((n) => n.id === id)
    if (!node) return
    const el = view.current!
    const readable = Math.max(READABLE_ZOOM, zoom)
    flushSync(() => setZoom(readable))
    el.scrollTo?.({
      left: node.homeX * readable - el.clientWidth / 2,
      top: node.homeY * readable - el.clientHeight / 2,
      behavior: calm ? 'instant' : 'smooth',
    })
  })
  useEffect(() => {
    if (!selected) return
    const frame = requestAnimationFrame(() => showSelected(selected))
    return () => cancelAnimationFrame(frame)
  }, [selected])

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

  const nodeOf = (e: SyntheticEvent) => {
    const id = (e.target as Element).closest('.map-node')?.id
    return graph.nodes.find((n) => n.id === id)
  }
  const show = (id: string | null) => {
    onHover(id)
    setPreview(id)
  }
  const onPointerDown = (e: PointerEvent) => {
    const node = nodeOf(e)
    drag.current = node && e.pointerType !== 'touch' && e.button === 0 ? { node, startX: e.clientX, startY: e.clientY, moved: false } : null
  }
  const onPointerMove = (e: PointerEvent) => {
    if (e.pointerType === 'touch' || e.buttons !== 1) return
    const held = drag.current
    if (!held) return view.current!.scrollBy(-e.movementX, -e.movementY)
    if (!held.moved) {
      if (Math.hypot(e.clientX - held.startX, e.clientY - held.startY) < DRAG_FROM_PX) return
      held.moved = true
      view.current!.setPointerCapture(e.pointerId)
      setPreview(null)
    }
    const within = (value: number, end: number) => Math.max(20, Math.min(end - 20, value))
    springs.drag(held.node, within(held.node.x + e.movementX / zoom, graph.width), within(held.node.y + e.movementY / zoom, graph.height))
  }
  const endDrag = () => {
    if (drag.current?.moved) springs.drop(drag.current.node)
    else drag.current = null
  }
  const onClick = (e: SyntheticEvent) => {
    const dragged = drag.current?.moved
    drag.current = null
    const node = nodeOf(e)
    if (!node || dragged) return
    show(null)
    onSelect(node.id)
  }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Escape') return preview ? show(null) : onSelect(null)
    const from = nodeOf(e)
    const direction = DIRECTIONS[e.key]
    if (!from || !direction) return
    e.preventDefault()
    const next = neighbour(graph.nodes, from, direction)
    if (next) document.getElementById(next.id)?.focus()
  }

  const center = hovered ?? (found ? null : selected)
  const lit = useMemo(() => {
    if (center) return new Set([center, ...linkedIds(map, center)])
    return found && new Set(found)
  }, [map, center, found])
  const isNode = graph.nodes.some((n) => n.id === center && n.kind !== 'group')
  const isLit = (e: MapEdge) =>
    !!lit && lit.has(e.source.id) && lit.has(e.target.id) && (!isNode || e.source.id === center || e.target.id === center)
  const claims = map.questions.find((q) => questionId(q.run_id) === selected)?.claims ?? []
  const claimsOf = (n: Node) => claims.flatMap((c, i) => (c.page_ids.some((p) => articleId(p) === n.id) ? [i + 1] : [])).join(' ')
  const tabStop = [focused, selected].find((id) => graph.nodes.some((n) => n.id === id)) ?? graph.nodes[0].id
  const threads = graph.edges.filter((e) => e.kind !== 'group' && (showRelations || e.kind !== 'related'))
  const className = ['map-stage', lit && 'has-lit', hovered && hovered !== selected && 'hovering', zoom < FAR_ZOOM && 'far'].filter(Boolean).join(' ')

  return (
    <div className="map-graph">
      <div
        ref={view}
        className="map-view"
        role="group"
        aria-label="Research graph. Arrow keys move between nodes, Enter shows the details."
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onPointerOver={(e) => e.pointerType !== 'touch' && !e.buttons && show(nodeOf(e)?.id ?? null)}
        onPointerLeave={() => show(null)}
        onClick={onClick}
        onKeyDown={onKeyDown}
        onFocus={(e) => {
          const node = nodeOf(e)
          if (!node) return
          setFocused(node.id)
          if (e.target.matches(':focus-visible')) show(node.id)
        }}
        onBlur={() => show(null)}
      >
        <div className={className} style={{ width: graph.width, height: graph.height, zoom, '--zoom': zoom } as CSSProperties}>
          <svg width={graph.width} height={graph.height} aria-hidden="true">
            {threads.map((e) => (
              <MapThread
                key={e.kind + e.source.id + e.target.id}
                edge={e}
                movers={springs.movers}
                lit={isLit(e)}
                active={e.source.id === selected || e.target.id === selected}
              />
            ))}
          </svg>
          {graph.nodes.map((n) => (
            <MapNode
              key={n.id}
              node={n}
              movers={springs.movers}
              lit={!!lit?.has(n.id)}
              selected={n.id === selected}
              tabStop={n.id === tabStop}
              claims={claimsOf(n)}
            />
          ))}
        </div>
      </div>
      {preview && preview !== selected && <MapPreview map={map} id={preview} movers={springs.movers} />}
      <div className="map-zoom" role="group" aria-label="Zoom">
        <button type="button" className="btn" aria-label="Zoom out" onClick={() => zoomTo(zoom / 1.25)}>−</button>
        <button type="button" className="btn" aria-label="Zoom in" onClick={() => zoomTo(zoom * 1.25)}>+</button>
        <button type="button" className="btn" onClick={() => zoomTo(fitZoom())}>Show all</button>
      </div>
    </div>
  )
}
