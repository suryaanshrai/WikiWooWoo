import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { get, post } from '../../lib/api/client'
import type { MapOverview, ResearchMap } from '../../lib/types'
import { shorten } from '../runs/Question'
import { questionId, questionNumber } from './graph'
import { pointAt, type MapActions } from './MapDetails'

const MIN_QUESTIONS = 2
const POLL_MS = 2000
const isOpen = (o?: MapOverview) => o?.status === 'queued' || o?.status === 'writing'

type Statement = NonNullable<MapOverview['content']>['findings'][number]

interface Props extends MapActions {
  map: ResearchMap
  chatId?: string
}

/** The analysis a model writes when the user asks for it. Every statement links to its questions. */
export function Overview({ map, chatId, ...actions }: Props) {
  const qc = useQueryClient()
  const url = chatId ? `/v1/map/overview?chat_id=${chatId}` : '/v1/map/overview'
  const queryKey = ['map', 'overview', chatId ?? 'all']
  const { data, error } = useQuery({
    queryKey,
    queryFn: () => get<MapOverview>(url),
    refetchInterval: (query) => (isOpen(query.state.data) ? POLL_MS : false),
  })
  const request = useMutation({
    mutationFn: () => post<MapOverview>(url),
    onSuccess: (overview) => qc.setQueryData(queryKey, overview),
  })
  const writing = isOpen(data) || request.isPending
  const content = data?.content

  const statements = (heading: string, items: Statement[]) =>
    items.length > 0 && (
      <>
        <h3>{heading}</h3>
        <ul>
          {items.map((item) => (
            <li key={item.text}>
              {item.text}
              {map.questions.filter((q) => item.run_ids.includes(q.run_id)).reverse().map((q) => (
                <button key={q.run_id} type="button" className="chip" aria-label={`Question ${questionNumber(map, q)}: ${shorten(q.question, 90)}`} {...pointAt(actions, questionId(q.run_id))}>
                  {questionNumber(map, q)}
                </button>
              ))}
            </li>
          ))}
        </ul>
      </>
    )
  const button = (label: string) => <button type="button" className="btn" onClick={() => request.mutate()}>{label}</button>

  let state
  if (error && !data) state = <p role="alert" className="err">Couldn’t load the overview.</p>
  else if (!data) state = <div className="skeleton" aria-busy="true" />
  else if (writing) state = <p role="status" className="map-writing"><span className="running-dot" aria-hidden="true" />Reading your answers and writing…</p>
  else if (map.questions.length < MIN_QUESTIONS) state = <p className="muted">It needs at least two answered questions.</p>
  else if (request.error) state = <><p role="alert" className="err">{request.error.message}</p>{button('Try again')}</>
  else if (data.error === 'spend_capped') state = <><p role="alert" className="err">The daily budget of this site is used up. It starts again at 00:00 UTC.</p>{button('Try again')}</>
  else if (data.status === 'failed') state = <><p role="alert" className="err">The overview could not be written.</p>{button('Try again')}</>
  else if (!content) state = <><p className="muted">A model can sum up your answers: main findings, how they connect and what to ask next.</p>{button('Write an overview')}</>
  else if (data.outdated) state = <><p className="muted">You have newer answers than this overview.</p>{button('Write it again')}</>

  return (
    <section className="map-overview" aria-labelledby="map-overview">
      <h2 id="map-overview">Overview</h2>
      {state}
      {content && (
        <>
          {statements('Main findings', content.findings)}
          {statements('How they connect', content.connections)}
          {statements('Still open', content.gaps)}
          {content.next_questions.length > 0 && (
            <>
              <h3>Ask next</h3>
              <ul>{content.next_questions.map((q) => <li key={q.text}><button type="button" className="map-ask" onClick={() => actions.onAsk(q.text)}>{q.text}</button></li>)}</ul>
            </>
          )}
          <p className="muted map-by">Written by a model from your saved answers. The numbers are your questions.</p>
        </>
      )}
    </section>
  )
}
