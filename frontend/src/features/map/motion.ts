import { useEffect, useRef } from 'react'
import { forceLink, forceSimulation, forceX, forceY } from 'd3-force'
import type { MapEdge, MapGraph, MapNode } from './graph'

/**
 * Every node hangs on a spring at its home, and threads pull its neighbours along. The simulation
 * moves the elements itself through `movers`, so React does not render while they move.
 */
export function useSprings(graph: MapGraph, calm: boolean) {
  const movers = useRef(new Set<() => void>())
  const place = () => movers.current.forEach((move) => move())
  const springs = useRef<ReturnType<typeof createSprings>>(undefined)

  useEffect(() => {
    if (calm) return
    const simulation = createSprings(graph, place)
    springs.current = simulation
    // Settle in from a little closer to the middle.
    for (const n of graph.nodes) {
      n.x += (graph.width / 2 - n.homeX) * 0.35
      n.y += (graph.height / 2 - n.homeY) * 0.35
    }
    place()
    simulation.restart()
    return () => {
      simulation.stop()
      springs.current = undefined
      for (const n of graph.nodes) Object.assign(n, { x: n.homeX, y: n.homeY })
    }
  }, [graph, calm])

  return {
    movers: movers.current,
    drag(node: MapNode, x: number, y: number) {
      Object.assign(node, { x, y, homeX: x, homeY: y })
      if (!springs.current) return place()
      Object.assign(node, { fx: x, fy: y })
      springs.current.alphaTarget(0.3).restart()
    },
    drop(node: MapNode) {
      Object.assign(node, { fx: null, fy: null })
      springs.current?.alphaTarget(0)
      springs.current?.force('x', homeX()).force('y', homeY()).force('link', threads(graph.edges))
    },
  }
}

const homeX = () => forceX<MapNode>((n) => n.homeX).strength(0.12)
const homeY = () => forceY<MapNode>((n) => n.homeY).strength(0.12)
/** At rest a thread is as long as the way between the homes of its ends. */
const threads = (edges: MapEdge[]) =>
  forceLink<MapNode, MapEdge>(edges)
    .distance((e) => Math.hypot(e.source.homeX - e.target.homeX, e.source.homeY - e.target.homeY))
    .strength(0.06)

const createSprings = (graph: MapGraph, onTick: () => void) =>
  forceSimulation(graph.nodes)
    .alphaDecay(0.035)
    .velocityDecay(0.3)
    .force('x', homeX())
    .force('y', homeY())
    .force('link', threads(graph.edges))
    .on('tick', onTick)
    .stop()
