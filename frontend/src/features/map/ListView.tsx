import { Link } from 'react-router'
import type { ResearchMap } from '../../lib/types'
import { openQuestion } from './MapDetails'

/** The same data as the graph, as plain lists. */
export function ListView({ map }: { map: ResearchMap }) {
  const articles = (pageIds: number[]) => map.articles.filter((a) => pageIds.includes(a.page_id))
  return (
    <div className="map-list">
      <section aria-labelledby="map-questions">
        <h2 id="map-questions">Questions</h2>
        <ul>
          {map.questions.map((q) => (
            <li key={q.run_id}>
              <h3><Link to={openQuestion(q)}>{q.question}</Link></h3>
              <p className="map-summary">{q.summary}</p>
              {q.claims.length > 0 && (
                <ul className="map-claim-list" aria-label="Key claims">
                  {q.claims.map((c) => (
                    <li key={c.text}>{c.text} <span className="muted">({articles(c.page_ids).map((a) => a.title).join(', ')})</span></li>
                  ))}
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
              <p className="muted">Cited by: {map.questions.filter((q) => q.page_ids.includes(a.page_id)).map((q) => q.question).join(' ')}</p>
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
              <p className="muted">{map.questions.filter((q) => q.topic_ids.includes(t.id)).map((q) => q.question).join(' ')}</p>
            </li>
          ))}
        </ul>
      </section>
    </div>
  )
}
