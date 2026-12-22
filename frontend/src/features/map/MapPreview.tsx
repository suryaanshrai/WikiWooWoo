import { useLayoutEffect, useRef } from 'react'
import type { ResearchMap } from '../../lib/types'
import { shorten } from '../runs/Question'
import { articleId, groupId, questionId, topicId } from './graph'
import { linkedIds } from './insights'

const LISTED = 3
const GAP = 10
const KIND: Record<string, string> = { a: 'Wikipedia article, cited by', t: 'Topic of', g: 'Group of' }

const nameOf = (map: ResearchMap, id: string) =>
  map.articles.find((a) => articleId(a.page_id) === id)?.title ??
  map.topics.find((t) => topicId(t.id) === id)?.label ??
  map.groups.find((g) => groupId(g) === id)?.label

interface Props {
  map: ResearchMap
  id: string
  movers: Set<() => void>
}

/** A small card beside the node under the pointer or the focus; it follows when the node moves. */
export function MapPreview({ map, id, movers }: Props) {
  const card = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const el = card.current!
    const view = el.parentElement!.querySelector('.map-view')!
    const move = () => {
      const node = document.getElementById(id)!.getBoundingClientRect()
      const frame = el.parentElement!.getBoundingClientRect()
      const below = node.bottom - frame.top + GAP
      const fits = below + el.offsetHeight < frame.height
      el.style.left = `${Math.max(GAP, Math.min(node.left - frame.left, frame.width - el.offsetWidth - GAP))}px`
      el.style.top = `${fits ? below : Math.max(GAP, node.top - frame.top - el.offsetHeight - GAP)}px`
    }
    move()
    movers.add(move)
    view.addEventListener('scroll', move)
    return () => {
      movers.delete(move)
      view.removeEventListener('scroll', move)
    }
  }, [id, movers])

  const question = map.questions.find((q) => questionId(q.run_id) === id)
  const linked = linkedIds(map, id)
  const questions = map.questions.filter((q) => linked.includes(questionId(q.run_id)))
  return (
    <div ref={card} key={id} className="map-preview" aria-hidden="true">
      {question ? (
        <>
          <p className="muted">{new Date(question.created_at).toLocaleDateString()}</p>
          <strong>{shorten(question.question, 140)}</strong>
          <p className="map-answer">{question.summary}</p>
          <p className="muted">
            {question.page_ids.length === 1 ? '1 source' : `${question.page_ids.length} sources`}
            {question.gaps.length > 0 && (question.gaps.length === 1 ? ', 1 open gap' : `, ${question.gaps.length} open gaps`)}
          </p>
        </>
      ) : (
        <>
          <p className="muted">{KIND[id[0]]} {questions.length === 1 ? '1 question' : `${questions.length} questions`}</p>
          <strong>{nameOf(map, id)}</strong>
          <ul>{questions.slice(0, LISTED).map((q) => <li key={q.run_id}>{shorten(q.question, 90)}</li>)}</ul>
          {questions.length > LISTED && <p className="muted">and {questions.length - LISTED} more</p>}
        </>
      )}
    </div>
  )
}
