import { forceLink, forceManyBody, forceSimulation, forceX, forceY } from 'd3-force'
import type { ResearchMap } from '../../lib/types'

export type NodeKind = 'question' | 'article' | 'topic' | 'group'
export type Question = ResearchMap['questions'][number]
export interface MapNode {
  id: string
  kind: NodeKind
  label: string
  /** The number of a question; for the others, how many questions belong to it. */
  count: number
  x: number
  y: number
  /** The place the node returns to. */
  homeX: number
  homeY: number
}
export interface MapEdge {
  source: MapNode
  target: MapNode
  kind: 'article' | 'topic' | 'related' | 'group'
  /** How similar two related questions are, from 0 to 1. */
  score?: number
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
export const groupId = (group: ResearchMap['groups'][number]) => `g-${group.run_ids[0]}`

/** Questions are numbered from the oldest on, so a number never changes. */
export const questionNumber = (map: ResearchMap, q: Question) => map.total_questions - map.questions.indexOf(q)

/** Room for the marker and its label; also the width of the node on the page. */
export const SIZE: Record<NodeKind, { width: number; height: number }> = {
  question: { width: 236, height: 84 },
  article: { width: 180, height: 52 },
  topic: { width: 150, height: 40 },
  group: { width: 300, height: 76 },
}
/** Articles and topics grow with the number of questions that use them. */
export const markerSize = (n: MapNode) => (n.kind === 'question' ? 24 : 12 + 4 * Math.min(n.count - 1, 5))

const PADDING = 40
const TICKS = 200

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

/** Place the nodes and move them so that the drawing starts at 0, 0. */
export function buildGraph(map: ResearchMap): MapGraph {
  const node = (id: string, kind: NodeKind, label: string, count: number): MapNode => ({ id, kind, label, count, x: 0, y: 0, homeX: 0, homeY: 0 })
  const groupLabels = map.groups.map((g) => g.label)
  // A topic of one question links nothing, and a group already shows its topic.
  const topics = map.topics
    .map((t) => node(topicId(t.id), 'topic', t.label, map.questions.filter((q) => q.topic_ids.includes(t.id)).length))
    .filter((t) => t.count > 1 && !groupLabels.includes(t.label))
  const nodes = [
    ...map.questions.map((q) => node(questionId(q.run_id), 'question', q.question, questionNumber(map, q))),
    ...map.articles.map((a) => node(articleId(a.page_id), 'article', a.title, map.questions.filter((q) => q.page_ids.includes(a.page_id)).length)),
    ...topics,
    ...map.groups.map((g) => node(groupId(g), 'group', g.label, g.run_ids.length)),
  ]
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const edge = (from: string, to: string, kind: MapEdge['kind'], score?: number) => {
    const source = byId.get(from)
    const target = byId.get(to)
    return source && target ? [{ source, target, kind, score }] : []
  }
  const edges = [
    ...map.questions.flatMap((q) => [
      ...q.page_ids.flatMap((p) => edge(questionId(q.run_id), articleId(p), 'article')),
      ...q.topic_ids.flatMap((t) => edge(questionId(q.run_id), topicId(t), 'topic')),
    ]),
    ...map.relations.flatMap((r) => edge(questionId(r.run_ids[0]), questionId(r.run_ids[1]), 'related', r.score)),
    ...map.groups.flatMap((g) => g.run_ids.flatMap((id) => edge(groupId(g), questionId(id), 'group'))),
  ]
  // First untangle the threads, then make room for the labels.
  forceSimulation(nodes)
    .force('link', forceLink<MapNode, MapEdge>(edges).distance((e) => (e.kind === 'related' ? 160 : 70)))
    .force('charge', forceManyBody().strength(-450))
    .force('x', forceX().strength(0.06))
    .force('y', forceY().strength(0.09))
    .stop()
    .tick(TICKS)
    .force('separate', () => separate(nodes))
    .tick(TICKS)

  const left = Math.min(...nodes.map((n) => n.x - SIZE[n.kind].width / 2)) - PADDING
  const top = Math.min(...nodes.map((n) => n.y - SIZE[n.kind].height / 2)) - PADDING
  for (const n of nodes) {
    n.homeX = n.x -= left
    n.homeY = n.y -= top
  }
  return {
    nodes,
    edges,
    width: Math.max(...nodes.map((n) => n.x + SIZE[n.kind].width / 2)) + PADDING,
    height: Math.max(...nodes.map((n) => n.y + SIZE[n.kind].height / 2)) + PADDING,
  }
}
