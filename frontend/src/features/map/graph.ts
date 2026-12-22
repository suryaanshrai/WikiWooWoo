import { forceLink, forceManyBody, forceSimulation, forceX, forceY } from 'd3-force'
import type { ResearchMap } from '../../lib/types'

export type NodeKind = 'question' | 'article' | 'topic'
export interface MapNode {
  id: string
  kind: NodeKind
  label: string
  x: number
  y: number
}
export interface MapEdge {
  source: MapNode
  target: MapNode
}
export interface MapGraph {
  nodes: MapNode[]
  edges: MapEdge[]
  width: number
  height: number
}

export const questionId = (runId: string) => `q-${runId}`
export const articleId = (pageId: number) => `a-${pageId}`
export const topicId = (id: string) => `t-${id}`

/** Room for the marker and its label; also the width of the node on the page. */
export const SIZE: Record<NodeKind, { width: number; height: number }> = {
  question: { width: 230, height: 84 },
  article: { width: 170, height: 52 },
  topic: { width: 150, height: 44 },
}
const PADDING = 24
const TICKS = 150

/** Push overlapping labels apart, along the axis where they overlap least. */
function separate(nodes: MapNode[]) {
  nodes.forEach((a, i) => {
    for (const b of nodes.slice(i + 1)) {
      const dx = b.x - a.x
      const dy = b.y - a.y
      const overlapX = (SIZE[a.kind].width + SIZE[b.kind].width) / 2 + 12 - Math.abs(dx)
      const overlapY = (SIZE[a.kind].height + SIZE[b.kind].height) / 2 + 8 - Math.abs(dy)
      if (overlapX <= 0 || overlapY <= 0) continue
      if (overlapX < overlapY) {
        const shift = (dx < 0 ? -overlapX : overlapX) / 2
        a.x -= shift
        b.x += shift
      } else {
        const shift = (dy < 0 ? -overlapY : overlapY) / 2
        a.y -= shift
        b.y += shift
      }
    }
  })
}

/** Place every question near what it cites and is about. The same data always gives the same picture. */
export function buildGraph(map: ResearchMap): MapGraph {
  const node = (id: string, kind: NodeKind, label: string) => ({ id, kind, label }) as MapNode
  const nodes = [
    ...map.questions.map((q) => node(questionId(q.run_id), 'question', q.question)),
    ...map.articles.map((a) => node(articleId(a.page_id), 'article', a.title)),
    ...map.topics.map((t) => node(topicId(t.id), 'topic', t.label)),
  ]
  const links = map.questions.flatMap((q) =>
    [...q.page_ids.map(articleId), ...q.topic_ids.map(topicId)].map((target) => ({ source: questionId(q.run_id), target })),
  )
  // First untangle the threads, then make room for the labels.
  forceSimulation(nodes)
    .force('link', forceLink<MapNode, { source: string; target: string }>(links).id((n) => n.id).distance(60))
    .force('charge', forceManyBody().strength(-500))
    .force('x', forceX().strength(0.05))
    .force('y', forceY().strength(0.1))
    .stop()
    .tick(TICKS)
    .force('separate', () => separate(nodes))
    .tick(TICKS)

  const left = Math.min(...nodes.map((n) => n.x - SIZE[n.kind].width / 2)) - PADDING
  const top = Math.min(...nodes.map((n) => n.y - SIZE[n.kind].height / 2)) - PADDING
  for (const n of nodes) {
    n.x -= left
    n.y -= top
  }
  return {
    nodes,
    edges: links as unknown as MapEdge[], // forceLink replaced the ids by the nodes
    width: Math.max(...nodes.map((n) => n.x + SIZE[n.kind].width / 2)) + PADDING,
    height: Math.max(...nodes.map((n) => n.y + SIZE[n.kind].height / 2)) + PADDING,
  }
}
