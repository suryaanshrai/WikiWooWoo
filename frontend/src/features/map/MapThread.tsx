import { memo, useLayoutEffect, useRef } from 'react'
import { threadPath, type Point } from '../../lib/curve'
import { SIZE, markerSize, type MapEdge, type MapNode } from './graph'
import { percent } from './insights'

/** Threads tie the markers together, which sit at the left end of each node. */
const markerAt = (n: MapNode): Point => [n.x - SIZE[n.kind].width / 2 + markerSize(n) / 2, n.y]

interface Props {
  edge: MapEdge
  movers: Set<() => void>
  lit: boolean
  /** The thread belongs to the selected node: a citation is drawn in the colour of evidence. */
  active: boolean
}

export const MapThread = memo(function MapThread({ edge, movers, lit, active }: Props) {
  const root = useRef<SVGGElement>(null)
  useLayoutEffect(() => {
    const move = () => {
      const from = markerAt(edge.source)
      const to = markerAt(edge.target)
      const d = threadPath([from, to])
      for (const el of root.current!.children) {
        if (el.tagName === 'path') el.setAttribute('d', d)
        else {
          el.setAttribute('x', String((from[0] + to[0]) / 2))
          el.setAttribute('y', String((from[1] + to[1]) / 2))
        }
      }
    }
    move()
    movers.add(move)
    return () => void movers.delete(move)
  }, [edge, movers, active, lit])
  return (
    <g ref={root} data-kind={edge.kind} className={(lit ? 'lit ' : '') + (active ? 'active' : '')}>
      <path className="thread" pathLength={edge.kind === 'related' ? undefined : 1} />
      {active && edge.kind === 'article' && <><path className="edge draw" pathLength="1" /><path className="ink draw" pathLength="1" /></>}
      {lit && edge.score !== undefined && <text dy="0.35em">{percent(edge.score)}</text>}
    </g>
  )
})
