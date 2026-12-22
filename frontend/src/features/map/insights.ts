import type { ResearchMap } from '../../lib/types'
import { articleId, groupId, questionId, topicId } from './graph'

export interface Insight {
  /** The node, or the set of nodes, that a click selects. */
  id: string
  value: number
  label: string
}

const citedBy = (map: ResearchMap, pageId: number) => map.questions.filter((q) => q.page_ids.includes(pageId))
const byCitations = (map: ResearchMap) => [...map.articles].sort((a, b) => citedBy(map, b.page_id).length - citedBy(map, a.page_id).length)

/** The nodes behind a number of the insights box; undefined for every other id. */
export function insightNodes(map: ResearchMap, id: string): string[] | undefined {
  switch (id) {
    case 'all-questions':
      return map.questions.map((q) => questionId(q.run_id))
    case 'all-articles':
      return byCitations(map).map((a) => articleId(a.page_id))
    case 'shared-articles':
      return byCitations(map).filter((a) => citedBy(map, a.page_id).length > 1).map((a) => articleId(a.page_id))
    case 'open-gaps':
      return map.questions.filter((q) => q.gaps.length).map((q) => questionId(q.run_id))
  }
}

/** The few numbers that describe the research; a number that says nothing yet is left out. */
export function insights(map: ResearchMap): Insight[] {
  const count = (id: string) => insightNodes(map, id)!.length
  const plural = (n: number, one: string, many: string) => (n === 1 ? one : many)
  const numbers: Insight[] = [
    { id: 'all-questions', value: count('all-questions'), label: plural(count('all-questions'), 'question answered', 'questions answered') },
    { id: 'all-articles', value: count('all-articles'), label: plural(count('all-articles'), 'article cited', 'articles cited') },
    { id: 'shared-articles', value: count('shared-articles'), label: `${plural(count('shared-articles'), 'article supports', 'articles support')} several questions` },
    { id: 'open-gaps', value: count('open-gaps'), label: `${plural(count('open-gaps'), 'question has', 'questions have')} open gaps` },
  ]
  const top = byCitations(map)[0]
  if (top && citedBy(map, top.page_id).length > 1)
    numbers.push({ id: articleId(top.page_id), value: citedBy(map, top.page_id).length, label: `questions cite ${top.title}, the most used article` })
  return numbers.filter((n) => n.value > 0)
}

/** Everything that belongs to a node or to a number: what lights up together on the map. */
export function linkedIds(map: ResearchMap, id: string): string[] {
  const numbers = insightNodes(map, id)
  if (numbers) return numbers
  const group = map.groups.find((g) => groupId(g) === id)
  if (group) return group.run_ids.map(questionId)
  const question = map.questions.find((q) => questionId(q.run_id) === id)
  if (question)
    return [
      ...question.page_ids.map(articleId),
      ...question.topic_ids.map(topicId),
      ...relatedTo(map, question.run_id).map((r) => questionId(r.question.run_id)),
    ]
  return map.questions
    .filter((q) => q.page_ids.map(articleId).includes(id) || q.topic_ids.map(topicId).includes(id))
    .map((q) => questionId(q.run_id))
}

/** Questions with a similar content, the closest first. */
export const relatedTo = (map: ResearchMap, runId: string) =>
  map.relations
    .filter((r) => r.run_ids.includes(runId))
    .flatMap((r) => map.questions.filter((q) => q.run_id !== runId && r.run_ids.includes(q.run_id)).map((question) => ({ question, score: r.score })))

export const percent = (score: number) => `${Math.round(score * 100)}%`
