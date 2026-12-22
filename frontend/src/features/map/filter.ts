import type { ResearchMap } from '../../lib/types'
import type { Question } from './graph'

export interface MapFilter {
  /** Chat ids; none means all chats. */
  chats: string[]
  /** Only answers of the last days; null means any time. */
  days: number | null
}

const DAY_MS = 86_400_000

/** The part of the map that belongs to these chats and days. */
export function filterMap(map: ResearchMap, { chats, days }: MapFilter): ResearchMap {
  const since = days ? Date.now() - days * DAY_MS : 0
  const questions = map.questions.filter((q) => (!chats.length || chats.includes(q.chat_id)) && Date.parse(q.created_at) >= since)
  const kept = new Set(questions.map((q) => q.run_id))
  const inside = (pair: { run_ids: string[] }) => pair.run_ids.every((id) => kept.has(id))
  return {
    ...map,
    questions,
    articles: map.articles.filter((a) => questions.some((q) => q.page_ids.includes(a.page_id))),
    topics: map.topics.filter((t) => questions.some((q) => q.topic_ids.includes(t.id))),
    similar: map.similar.filter(inside),
    relations: map.relations.filter(inside),
    groups: map.groups.map((g) => ({ ...g, run_ids: g.run_ids.filter((id) => kept.has(id)) })).filter((g) => g.run_ids.length > 1),
  }
}

export interface MapChat {
  id: string
  title: string
  count: number
}

/** The chats on the map, the one with the newest answer first. */
export function chatsOf(map: ResearchMap): MapChat[] {
  const chats = new Map<string, MapChat>()
  for (const q of map.questions) {
    const chat = chats.get(q.chat_id) ?? { id: q.chat_id, title: q.chat_title || 'Untitled chat', count: 0 }
    chats.set(q.chat_id, { ...chat, count: chat.count + 1 })
  }
  return [...chats.values()]
}

/** Chats that are not chosen, but have an answer close to one of these questions; the closest first. */
export function similarChats(map: ResearchMap, chosen: string[], questions: Question[]): { chat: MapChat; score: number }[] {
  const inside = new Set(questions.map((q) => q.run_id))
  const chatOf = new Map(map.questions.map((q) => [q.run_id, q.chat_id]))
  const scores = new Map<string, number>()
  for (const { run_ids, score } of map.similar) {
    const outside = run_ids.filter((id) => !inside.has(id))
    if (outside.length !== 1) continue
    const chat = chatOf.get(outside[0])!
    if (!chosen.includes(chat)) scores.set(chat, Math.max(score, scores.get(chat) ?? 0))
  }
  return chatsOf(map)
    .flatMap((chat) => (scores.has(chat.id) ? [{ chat, score: scores.get(chat.id)! }] : []))
    .sort((a, b) => b.score - a.score)
}
