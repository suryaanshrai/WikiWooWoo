import type { ReactNode } from 'react'
import { Link } from 'react-router'
import type { ResearchMap } from '../../lib/types'
import { shorten } from '../runs/Question'
import { questionNumber, type Question } from './graph'
import { percent, relatedTo } from './insights'
import { openQuestion } from './MapDetails'

/** The same data as the graph, as plain lists. */
export function ListView({ map, children }: { map: ResearchMap; children: ReactNode }) {
  const articles = (pageIds: number[]) => map.articles.filter((a) => pageIds.includes(a.page_id))
  const link = (q: Question) => <Link to={openQuestion(q)}>{shorten(q.question, 140)}</Link>
  const questionList = (questions: Question[]) => <ul className="map-cited">{questions.map((q) => <li key={q.run_id}>{link(q)}</li>)}</ul>
  return (
    <div className="map-list">
      {children}
      <section aria-labelledby="map-questions">
        <h2 id="map-questions">Questions</h2>
        <ul>
          {map.questions.map((q) => (
            <li key={q.run_id}>
              <h3>{questionNumber(map, q)}. {link(q)}</h3>
              <p className="map-summary">{q.summary}</p>
              {q.claims.length > 0 && (
                <ul className="map-claim-list" aria-label="Key claims">
                  {q.claims.map((c) => (
                    <li key={c.text}>{c.text} <span className="muted">({articles(c.page_ids).map((a) => a.title).join(', ')})</span></li>
                  ))}
                </ul>
              )}
              {relatedTo(map, q.run_id).length > 0 && (
                <ul className="map-cited" aria-label="Similar questions">
                  {relatedTo(map, q.run_id).map((r) => <li key={r.question.run_id}>{link(r.question)} <span className="muted">Related in content, {percent(r.score)}</span></li>)}
                </ul>
              )}
            </li>
          ))}
        </ul>
      </section>
      <section aria-labelledby="map-articles">
        <h2 id="map-articles">Articles</h2>
        <ul>
          {map.articles.map((a) => (
            <li key={a.page_id}>
              <h3><a href={a.url} target="_blank" rel="noopener noreferrer">{a.title}</a></h3>
              <p className="muted">Cited by</p>
              {questionList(map.questions.filter((q) => q.page_ids.includes(a.page_id)))}
            </li>
          ))}
        </ul>
      </section>
      <section aria-labelledby="map-topics">
        <h2 id="map-topics">Topics</h2>
        <ul>
          {map.topics.map((t) => (
            <li key={t.id}>
              <h3>{t.label}</h3>
              {questionList(map.questions.filter((q) => q.topic_ids.includes(t.id)))}
            </li>
          ))}
        </ul>
      </section>
    </div>
  )
}
