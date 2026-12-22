import { memo, useLayoutEffect, useRef, type CSSProperties } from 'react'
import { shorten } from '../runs/Question'
import { SIZE, markerSize, type MapNode as Node } from './graph'

interface Props {
  node: Node
  movers: Set<() => void>
  lit: boolean
  selected: boolean
  tabStop: boolean
  /** Numbers of the selected question's key claims that rest on this article, such as "1 3". */
  claims: string
}

export const MapNode = memo(function MapNode({ node, movers, lit, selected, tabStop, claims }: Props) {
  const root = useRef<HTMLButtonElement>(null)
  useLayoutEffect(() => {
    const move = () => {
      root.current!.style.transform = `translate(${node.x - SIZE[node.kind].width / 2}px, ${node.y}px) translateY(-50%)`
    }
    move()
    movers.add(move)
    return () => void movers.delete(move)
  }, [node, movers])
  const label = shorten(node.label, 90)
  return (
    <button
      ref={root}
      id={node.id}
      type="button"
      className={'map-node' + (lit ? ' lit' : '')}
      data-kind={node.kind}
      style={{ '--width': `${SIZE[node.kind].width}px` } as CSSProperties}
      tabIndex={tabStop ? 0 : -1}
      aria-pressed={selected}
      aria-label={`${node.kind}: ${label}`}
    >
      {node.kind !== 'group' && (
        <i className="shape" style={{ width: markerSize(node), height: markerSize(node) }}>{node.kind === 'question' && node.count}</i>
      )}
      <span className="map-label">{label}</span>
      {claims && <span className="map-claims">{claims.split(' ').map((n) => <b key={n}>{n}</b>)}</span>}
    </button>
  )
})
