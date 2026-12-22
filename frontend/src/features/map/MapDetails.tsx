import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { Icon } from '../../app/Icon'
import type { ResearchMap } from '../../lib/types'
import { shorten } from '../runs/Question'
import { articleId, groupId, questionId, topicId, type Question } from './graph'
import { insightNodes, insights, linkedIds, percent, relatedTo } from './insights'
import { Overview } from './Overview'

export const openQuestion = (q: Question) => `/chats/${q.chat_id}?run=${q.run_id}`

export interface MapActions {
  onSelect: (id: string | null) => void
  onHover: (id: string | null) => void
  /** Fill the prompt bar with this question. */
  onAsk: (question: string) => void
}

/** Pointing at something in the panel lights it up on the map. */
export const pointAt = ({ onSelect, onHover }: MapActions, id: string) => ({
  onClick: () => { onHover(null); onSelect(id) },
  onPointerEnter: () => onHover(id),
  onPointerLeave: () => onHover(null),
})

interface Props extends MapActions {
  map: ResearchMap
  selected: string | null
  /** What the panel shows about the whole map. */
  overview: ReactNode
}

/** The numbers of the research; each one selects what it counts. */
export function Insights({ map, ...actions }: { map: ResearchMap } & MapActions) {
  return (
    <section aria-labelledby="map-insights">
      <h2 id="map-insights">Your research in numbers</h2>
      <ul className="map-numbers">
        {insights(map).map((n) => (
          <li key={n.id}><button type="button" {...pointAt(actions, n.id)}><b>{n.value}</b>{' '}<span>{n.label}</span></button></li>
        ))}
      </ul>
    </section>
  )
}

/** The groups of questions on one subject; each one can have an overview of its own. */
export function Subjects({ map, ...actions }: { map: ResearchMap } & MapActions) {
  if (!map.groups.length) return null
  // The pairs come sorted, the closest first.
  const closest = (runIds: string[]) => map.similar.find((s) => s.run_ids.every((id) => runIds.includes(id)))
  return (
    <section aria-labelledby="map-subjects">
      <h2 id="map-subjects">Subjects</h2>
      <ul>
        {map.groups.map((g) => {
          const pair = closest(g.run_ids)
          return (
            <li key={groupId(g)}>
              <button type="button" className="map-jump" data-kind="group" {...pointAt(actions, groupId(g))}>
                <span><u>{g.label}</u><small>{g.run_ids.length} questions{pair && `, up to ${percent(pair.score)} similar`}</small></span>
              </button>
            </li>
          )
        })}
      </ul>
    </section>
  )
}

/** The panel beside the graph: numbers and overview, or the details of what is selected. */
export function MapDetails({ map, selected, overview, ...actions }: Props) {
  const question = map.questions.find((q) => questionId(q.run_id) === selected)
  const article = map.articles.find((a) => articleId(a.page_id) === selected)
  const topic = map.topics.find((t) => topicId(t.id) === selected)
  const group = map.groups.find((g) => groupId(g) === selected)
  const numbers = selected ? insightNodes(map, selected) : undefined

  const list = (heading: string, items: ReactNode[]) =>
    items.length > 0 && <section><h3>{heading}</h3><ul>{items}</ul></section>
  const jump = (id: string, kind: string, label: string, note?: string, number?: number) => (
    <li key={id}>
      <button type="button" className="map-jump" data-kind={kind} {...pointAt(actions, id)}>
        <i className="shape">{number}</i>
        <span><u>{shorten(label, 140)}</u>{note && <small>{note}</small>}</span>
      </button>
    </li>
  )
  const questionItem = (q: Question, note?: string) => jump(questionId(q.run_id), 'question', q.question, note, q.number)
  const articleItem = (a: ResearchMap['articles'][number]) => {
    const uses = map.questions.filter((q) => q.page_ids.includes(a.page_id)).length
    return jump(articleId(a.page_id), 'article', a.title, uses > 1 ? `Cited by ${uses} questions` : undefined)
  }
  const questionsOf = (id: string) => map.questions.filter((q) => linkedIds(map, id).includes(questionId(q.run_id)))
  const ask = (title: string) => (
    <button type="button" className="btn" onClick={() => actions.onAsk(`What else should I know about ${title}?`)}>Ask about this</button>
  )

  let content: ReactNode
  if (question) {
    content = (
      <>
        <p className="muted">
          Question {question.number}, {question.status === 'completed_with_gaps' ? 'answered with gaps' : 'answered'} on {new Date(question.created_at).toLocaleDateString()}
        </p>
        <h2>{shorten(question.question, 200)}</h2>
        <p className="map-summary">{question.summary}</p>
        <Link className="btn primary" to={openQuestion(question)}>Open answer</Link>
        {question.claims.length > 0 && (
          <section>
            <h3>Key claims</h3>
            <ol className="map-claim-list">{question.claims.map((c) => <li key={c.text}>{c.text}</li>)}</ol>
          </section>
        )}
        {question.gaps.length > 0 && <section><h3>Open gaps</h3><ul className="map-gaps">{question.gaps.map((gap) => <li key={gap}>{gap}</li>)}</ul></section>}
        {list('Cited articles', map.articles.filter((a) => question.page_ids.includes(a.page_id)).map(articleItem))}
        {list('Similar questions', relatedTo(map, question.run_id).map((r) => questionItem(r.question, `Related in content, ${percent(r.score)}`)))}
        {list('Topics', map.topics.filter((t) => question.topic_ids.includes(t.id)).map((t) => jump(topicId(t.id), 'topic', t.label)))}
      </>
    )
  } else if (article) {
    content = (
      <>
        <p className="muted">Wikipedia article</p>
        <h2>{article.title}</h2>
        <div className="btn-row">
          <a className="btn primary" href={article.url} target="_blank" rel="noopener noreferrer">Open on Wikipedia</a>
          {ask(article.title)}
        </div>
        {list('Cited by', questionsOf(selected!).map((q) => questionItem(q)))}
      </>
    )
  } else if (topic || group) {
    const label = (topic ?? group)!.label
    content = (
      <>
        <p className="muted">{topic ? 'Topic' : 'Group of questions with a similar content'}</p>
        <h2>{label}</h2>
        {ask(label)}
        {group && <Overview key={selected} map={map} questions={questionsOf(selected!)} {...actions} />}
        {list('Questions', questionsOf(selected!).map((q) => questionItem(q)))}
      </>
    )
  } else if (numbers) {
    const number = insights(map).find((n) => n.id === selected)
    content = (
      <>
        <p className="muted">From your numbers</p>
        <h2>{number ? `${number.value} ${number.label}` : 'Nothing here any more'}</h2>
        {list('Articles', numbers.flatMap((id) => map.articles.filter((a) => articleId(a.page_id) === id).map(articleItem)))}
        {list('Questions', map.questions.filter((q) => numbers.includes(questionId(q.run_id))).map((q) => questionItem(q, selected === 'open-gaps' ? q.gaps[0] : undefined)))}
      </>
    )
  } else {
    content = (
      <>
        {overview}
        <ul className="map-legend" aria-label="Legend">
          <li data-kind="question"><i className="shape">1</i>Question, numbered from the oldest</li>
          <li data-kind="article"><i className="shape" />Wikipedia article; the larger, the more questions cite it</li>
          {map.topics.length > 0 && <li data-kind="topic"><i className="shape" />Topic of several questions</li>}
          {map.relations.length > 0 && <li><i className="dashes" />Related in content</li>}
        </ul>
      </>
    )
  }
  return (
    <section className="map-details" aria-label="Details">
      {selected && <button type="button" className="icon-btn map-close" aria-label="Close details" onClick={() => actions.onSelect(null)}><Icon name="close" /></button>}
      {content}
    </section>
  )
}
