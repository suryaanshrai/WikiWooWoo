import type { ResearchMap } from '../../lib/types'
import { articleId, groupId, questionId, topicId } from './graph'

/** The ids of everything whose text contains the query; null when there is no query. */
export function findNodes(map: ResearchMap, query: string): string[] | null {
  const wanted = query.trim().toLowerCase()
  if (!wanted) return null
  const nodes: [string, string][] = [
    ...map.groups.map((g): [string, string] => [groupId(g), g.label]),
    ...map.articles.map((a): [string, string] => [articleId(a.page_id), a.title]),
    ...map.topics.map((t): [string, string] => [topicId(t.id), t.label]),
    ...map.questions.map((q): [string, string] => [questionId(q.run_id), q.question]),
  ]
  return nodes.filter(([, text]) => text.toLowerCase().includes(wanted)).map(([id]) => id)
}

interface Props {
  query: string
  found: string[] | null
  onQuery: (query: string) => void
  onPick: (id: string) => void
}

/** Typing lights up what matches; Enter selects the first match. */
export function MapSearch({ query, found, onQuery, onPick }: Props) {
  return (
    <form role="search" className="map-search" onSubmit={(e) => { e.preventDefault(); if (found?.length) onPick(found[0]) }}>
      <input type="search" aria-label="Find in the map" placeholder="Find in the map" value={query} onChange={(e) => onQuery(e.target.value)} />
      <span role="status">{found && (found.length ? `${found.length} found` : 'Nothing found')}</span>
    </form>
  )
}
