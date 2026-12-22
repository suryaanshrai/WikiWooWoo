import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { Icon } from '../../app/Icon'
import type { ResearchMap } from '../../lib/types'
import { articleId, questionId, topicId } from './graph'

type Question = ResearchMap['questions'][number]

export const openQuestion = (q: Question) => `/chats/${q.chat_id}?run=${q.run_id}`

interface Props {
  map: ResearchMap
  selected: string | null
  onSelect: (id: string | null) => void
}

/** The panel beside the graph: a legend, or the details of the selected node. */
export function MapDetails({ map, selected, onSelect }: Props) {
  const question = map.questions.find((q) => questionId(q.run_id) === selected)
  const article = map.articles.find((a) => articleId(a.page_id) === selected)
  const topic = map.topics.find((t) => topicId(t.id) === selected)

  const nodeList = (heading: string, items: { id: string; label: string }[]) =>
    items.length > 0 && (
      <section>
        <h3>{heading}</h3>
        <ul>
          {items.map((item) => (
            <li key={item.id}><button type="button" className="map-jump" onClick={() => onSelect(item.id)}>{item.label}</button></li>
          ))}
        </ul>
      </section>
    )
  const questionList = (heading: string, questions: Question[]) =>
    nodeList(heading, questions.map((q) => ({ id: questionId(q.run_id), label: q.question })))

  let content: ReactNode
  if (question) {
    content = (
      <>
        <p className="muted">
          {question.status === 'completed_with_gaps' ? 'Answered with gaps' : 'Answered'} on {new Date(question.created_at).toLocaleDateString()}
        </p>
        <h2>{question.question}</h2>
        <p className="map-summary">{question.summary}</p>
        <Link className="btn primary" to={openQuestion(question)}>Open question</Link>
        {question.claims.length > 0 && (
          <section>
            <h3>Key claims</h3>
            <ol className="map-claim-list">{question.claims.map((c) => <li key={c.text}>{c.text}</li>)}</ol>
          </section>
        )}
        {nodeList('Cited articles', map.articles.filter((a) => question.page_ids.includes(a.page_id)).map((a) => ({ id: articleId(a.page_id), label: a.title })))}
        {nodeList('Topics', map.topics.filter((t) => question.topic_ids.includes(t.id)).map((t) => ({ id: topicId(t.id), label: t.label })))}
      </>
    )
  } else if (article) {
    content = (
      <>
        <p className="muted">Wikipedia article</p>
        <h2>{article.title}</h2>
        <a className="btn primary" href={article.url} target="_blank" rel="noopener noreferrer">Open on Wikipedia</a>
        {questionList('Cited by', map.questions.filter((q) => q.page_ids.includes(article.page_id)))}
      </>
    )
  } else if (topic) {
    content = (
      <>
        <p className="muted">Topic</p>
        <h2>{topic.label}</h2>
        {questionList('Questions about it', map.questions.filter((q) => q.topic_ids.includes(topic.id)))}
      </>
    )
  } else {
    content = (
      <>
        <h2>Select a node to see its details</h2>
        <ul className="map-legend">
          <li className="question"><i className="shape" />Question you asked</li>
          <li className="article"><i className="shape" />Wikipedia article it cites</li>
          <li className="topic"><i className="shape" />Topic it is about</li>
        </ul>
      </>
    )
  }
  return (
    <section className="map-details" aria-label="Details">
      {selected && <button type="button" className="icon-btn map-close" aria-label="Close details" onClick={() => onSelect(null)}><Icon name="close" /></button>}
      {content}
    </section>
  )
}
