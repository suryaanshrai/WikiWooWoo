import { useCallback, useRef, useState } from 'react'
import { useQueries } from '@tanstack/react-query'
import { Icon } from '../../app/Icon'
import { useDismiss } from '../../app/hooks'
import { get } from '../../lib/api/client'
import type { Answer, Citation, RunDetail } from '../../lib/types'
import { LeadPicture, safe } from './AnswerView'

type Relation = 'added' | 'reused' | 'retrieved' | 'cited' | 'failed' | 'skipped'
interface RunArticle { page_id: number; title: string; url: string; relations: Relation[] }

function usage(relations: Set<Relation>): string {
  if (![...relations].some((r) => r !== 'failed' && r !== 'skipped')) return 'Could not be read'
  // Saved for an earlier question: free, so it does not count towards the limit.
  return (relations.has('cited') ? 'Cited' : 'Read, not cited') + (relations.has('added') ? '' : ', already saved')
}

/**
 * The articles of these questions, once each, as cards on hover or click.
 * The children are the button; without them it counts the articles of the chat.
 */
export function ArticleCards({ runIds, children }: { runIds: string[]; children?: React.ReactNode }) {
  const root = useRef<HTMLSpanElement>(null)
  const [hovered, setHovered] = useState(false)
  const leaving = useRef<ReturnType<typeof setTimeout>>(undefined)
  const [pinned, setPinned] = useState(false)
  const open = hovered || pinned
  useDismiss(root, open, useCallback(() => (setHovered(false), setPinned(false)), []))
  // Same key as the answers on the page, so this loads nothing twice and follows a running question.
  const runs = useQueries({
    queries: runIds.map((id) => ({ queryKey: ['run', id], queryFn: () => get<RunDetail>(`/v1/runs/${id}?include_events=true`) })),
  }).flatMap((r) => r.data ?? [])
  const articles = new Map<number, { title: string; url: string; relations: Set<Relation> }>()
  for (const a of runs.flatMap((r) => (r.articles ?? []) as unknown as RunArticle[])) {
    // Skipped articles were never opened: the limit was already used up.
    if (a.relations.every((r) => r === 'skipped')) continue
    const relations = new Set([...(articles.get(a.page_id)?.relations ?? []), ...a.relations])
    articles.set(a.page_id, { title: a.title, url: a.url, relations })
  }
  const citations = runs.flatMap((r) => (r.answer as unknown as Answer | null)?.citations ?? [])
  const pictured = new Map<number, Citation>(citations.filter((c) => c.picture).map((c) => [c.page_id, c]))
  if (!articles.size) return children
  return (
    <span
      ref={root}
      className="article-cards"
      onPointerEnter={(e) => {
        clearTimeout(leaving.current)
        if (e.pointerType === 'mouse') setHovered(true)
      }}
      // time to move from the button to the cards when the row has two lines
      onPointerLeave={() => (leaving.current = setTimeout(() => setHovered(false), 200))}
    >
      <button type="button" aria-expanded={open} onClick={() => setPinned((v) => !v)}>
        {children ?? <><Icon name="article" size={14} />{articles.size} {articles.size === 1 ? 'article' : 'articles'} in this chat</>}
      </button>
      {open && (
        <div className="cards" role="dialog" aria-label={children ? 'Articles of this question' : 'Articles in this chat'}>
          {[...articles].map(([id, a]) => (
            <div key={id} className="source">
              <strong><a href={safe(a.url)} target="_blank" rel="noopener noreferrer">{a.title}</a></strong>
              <span className="section">{usage(a.relations)}</span>
              {pictured.has(id) && <LeadPicture c={pictured.get(id)!} />}
            </div>
          ))}
        </div>
      )}
    </span>
  )
}
