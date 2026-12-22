import { useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { get, post } from '../../lib/api/client'
import type { MapOverview, ResearchMap } from '../../lib/types'
import { shorten } from '../runs/Question'
import { questionId, type Question } from './graph'
import { pointAt, type MapActions } from './MapDetails'

const MIN_QUESTIONS = 2
const POLL_MS = 2000
const QUERY_KEY = ['map', 'overviews']
const isOpen = (o?: MapOverview) => o?.status === 'queued' || o?.status === 'writing'

type Kind = MapOverview['kind']
type Statement = NonNullable<MapOverview['content']>['findings'][number]

const KINDS: Record<Kind, { label: string; findings: string; connections: string }> = {
  summary: { label: 'Summary', findings: 'Main findings', connections: 'How they connect' },
  compare: { label: 'Compare', findings: 'In common', connections: 'Differences' },
  timeline: { label: 'Timeline', findings: 'In order of time', connections: 'What led to what' },
}

/** The saved overview of exactly these questions, or else of most of them. */
function findSaved(saved: MapOverview[], questions: Question[], kind?: Kind) {
  const wanted = new Set(questions.map((q) => q.run_id))
  const inside = saved.filter((o) => (!kind || o.kind === kind) && o.run_ids.every((id) => wanted.has(id)))
  const exact = inside.find((o) => o.run_ids.length === wanted.size)
  const older = inside
    .filter((o) => o.content && o.run_ids.length < wanted.size && o.run_ids.length * 2 > wanted.size)
    .sort((a, b) => b.run_ids.length - a.run_ids.length)[0]
  return { exact, older }
}

interface Props extends MapActions {
  map: ResearchMap
  /** The questions to sum up. */
  questions: Question[]
  /** Shown before the first overview is written. */
  hint?: ReactNode
}

/** The analysis a model writes when the user asks for it. Every statement links to its questions. */
export function Overview({ map, questions, hint, ...actions }: Props) {
  const qc = useQueryClient()
  const { data: saved, error } = useQuery({
    queryKey: QUERY_KEY,
    queryFn: () => get<MapOverview[]>('/v1/map/overviews'),
    refetchInterval: (query) => (query.state.data?.some(isOpen) ? POLL_MS : false),
  })
  const [picked, setPicked] = useState<Kind>()
  const any = findSaved(saved ?? [], questions)
  const kind = picked ?? (any.exact ?? any.older)?.kind ?? 'summary'
  const { exact, older } = findSaved(saved ?? [], questions, kind)
  const request = useMutation({
    mutationFn: () => post<MapOverview>('/v1/map/overviews', { run_ids: questions.map((q) => q.run_id), kind }),
    onSuccess: (overview) =>
      qc.setQueryData<MapOverview[]>(QUERY_KEY, (old = []) => [
        overview,
        ...old.filter((o) => o.kind !== overview.kind || o.run_ids.join() !== overview.run_ids.join()),
      ]),
  })
  const content = (exact?.content ? exact : older)?.content
  const missing = exact?.content || !older ? 0 : questions.length - older.run_ids.length

  const statements = (heading: string, items: Statement[]) =>
    items.length > 0 && (
      <>
        <h3>{heading}</h3>
        <ul>
          {items.map((item) => (
            <li key={item.text}>
              {item.text}
              {map.questions.filter((q) => item.run_ids.includes(q.run_id)).reverse().map((q) => (
                <button key={q.run_id} type="button" className="chip" aria-label={`Question ${q.number}: ${shorten(q.question, 90)}`} {...pointAt(actions, questionId(q.run_id))}>
                  {q.number}
                </button>
              ))}
            </li>
          ))}
        </ul>
      </>
    )
  const button = (label: string) => <button type="button" className="btn" onClick={() => request.mutate()}>{label}</button>

  let state
  if (questions.length < MIN_QUESTIONS) state = <p className="muted">It needs at least two answered questions.</p>
  else if (error && !saved) state = <p role="alert" className="err">Couldn’t load the overview.</p>
  else if (!saved) state = <div className="skeleton" aria-busy="true" />
  else if (isOpen(exact) || request.isPending) state = <p role="status" className="map-writing"><span className="running-dot" aria-hidden="true" />Reading your answers and writing…</p>
  else if (request.error) state = <><p role="alert" className="err">{request.error.message}</p>{button('Try again')}</>
  else if (exact?.error === 'spend_capped') state = <><p role="alert" className="err">The daily budget of this site is used up. It starts again at 00:00 UTC.</p>{button('Try again')}</>
  else if (exact?.status === 'failed') state = <><p role="alert" className="err">The overview could not be written.</p>{button('Try again')}</>
  else if (missing) state = <><p className="muted">{missing === 1 ? 'One answer is' : `${missing} answers are`} not in this overview yet.</p>{button('Write it again')}</>
  else if (!content) state = <>{hint}{button(`Write it from ${questions.length} answers`)}</>

  return (
    <section className="map-overview" aria-labelledby="map-overview">
      <h2 id="map-overview">Overview</h2>
      {questions.length >= MIN_QUESTIONS && (
        <div className="seg" role="group" aria-label="Kind of overview">
          {(Object.keys(KINDS) as Kind[]).map((k) => (
            <button key={k} type="button" aria-pressed={k === kind} onClick={() => { request.reset(); setPicked(k) }}>{KINDS[k].label}</button>
          ))}
        </div>
      )}
      {state}
      {content && (
        <>
          {statements(KINDS[kind].findings, content.findings)}
          {statements(KINDS[kind].connections, content.connections)}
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
