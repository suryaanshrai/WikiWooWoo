import { useMemo, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { ApiError, get } from '../../lib/api/client'
import type { ResearchMap } from '../../lib/types'
import { useDraft } from '../runs/draftStore'
import { shorten } from '../runs/Question'
import { chatsOf, filterMap, similarChats, type MapFilter } from './filter'
import { GraphView } from './GraphView'
import { ListView } from './ListView'
import { Insights, MapDetails, Subjects, type MapActions } from './MapDetails'
import { MapFilters } from './MapFilters'
import { MapSearch, findNodes } from './MapSearch'
import { percent } from './insights'
import { Overview } from './Overview'

/** The research map of one chat, or of all chats when the address names none. */
export function MapPage() {
  const { chatId } = useParams()
  const nav = useNavigate()
  const setDraft = useDraft((s) => s.setDraft)
  // The view, the filter and the selection live in the address, so Back returns to them.
  const [params, setParams] = useSearchParams()
  const asList = params.get('view') === 'list'
  const showRelations = params.get('related') !== 'off'
  const selected = params.get('node')
  const [hovered, setHovered] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const { data: everything, error, refetch } = useQuery({
    queryKey: ['map', chatId ?? 'all'],
    queryFn: () => get<ResearchMap>(chatId ? `/v1/map?chat_id=${chatId}` : '/v1/map'),
  })
  const chosen = params.get('chats') ?? ''
  const days = Number(params.get('days')) || null
  const filter = useMemo<MapFilter>(() => ({ chats: chosen ? chosen.split(',') : [], days }), [chosen, days])
  const data = useMemo(() => everything && filterMap(everything, filter), [everything, filter])
  const found = useMemo(() => (data ? findNodes(data, query) : null), [data, query])

  const setParam = (changes: Record<string, string | null>) =>
    setParams((old) => {
      for (const [name, value] of Object.entries(changes)) {
        if (value) old.set(name, value)
        else old.delete(name)
      }
      return old
    }, { replace: true })
  const setFilter = ({ chats, days }: MapFilter) => setParam({ chats: chats.join(','), days: days ? String(days) : null, node: null })
  const actions: MapActions = {
    onSelect: (id) => {
      document.getElementById(id ?? selected ?? '')?.focus({ preventScroll: true })
      setQuery('')
      setParam({ node: id, view: null })
    },
    onHover: setHovered,
    onAsk: (text) => {
      setDraft({ text })
      nav(chatId && !everything?.chat_archived ? `/chats/${chatId}` : '/')
    },
  }

  let content
  if (error && !data) {
    const gone = error instanceof ApiError && (error.status === 404 || error.status === 422)
    content = (
      <div role="alert" className="page-error">
        <p>{gone ? 'This chat doesn’t exist or was removed.' : 'Couldn’t load the map.'}</p>
        {gone ? <Link to="/map">Map of all chats</Link> : <button className="btn" onClick={() => void refetch()}>Try again</button>}
      </div>
    )
  } else if (!everything || !data) {
    content = (
      <div className="pending" role="status" aria-busy="true" aria-label="Loading map">
        <div className="skeleton title" /><div className="skeleton" /><div className="skeleton short" />
      </div>
    )
  } else if (!everything.questions.length) {
    content = (
      <div className="page-error">
        <p>{chatId ? 'This chat has no answered question yet.' : 'You have no answered question yet.'} The map shows a question once its answer is ready.</p>
        {chatId ? <Link to={`/chats/${chatId}`}>Back to the chat</Link> : <Link to="/">Ask a question</Link>}
      </div>
    )
  } else if (!data.questions.length) {
    content = <div className="page-error"><p>No answer matches this filter.</p></div>
  } else {
    const mixed = data.groups.length > 0 && data.groups[0].run_ids.length < data.questions.length
    const similar = similarChats(everything, filter.chats, filter.chats.length ? data.questions : [])
    const overview = (
      <>
        <Insights map={data} {...actions} />
        <Subjects map={data} {...actions} />
        <Overview
          map={data}
          questions={data.questions}
          hint={<p className="muted">{mixed ? 'These answers have several subjects. An overview of one subject above says more, but you can also sum up all of them.' : 'A model can sum up these answers, compare them or put them in order of time.'}</p>}
          {...actions}
        />
        {similar.length > 0 && (
          <section aria-labelledby="map-similar">
            <h3 id="map-similar">Add a similar chat</h3>
            <ul>
              {similar.map(({ chat, score }) => (
                <li key={chat.id}>
                  <button type="button" className="map-jump" onClick={() => setFilter({ ...filter, chats: [...filter.chats, chat.id] })}>
                    <span><u>{shorten(chat.title, 140)}</u><small>{percent(score)} similar</small></span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        )}
      </>
    )
    content = asList ? (
      <ListView map={data}>{overview}</ListView>
    ) : (
      <div className="map-body">
        <div className="map-frame">
          <div className="map-tools">
            <MapSearch query={query} onQuery={setQuery} found={found} onPick={actions.onSelect} />
            {data.relations.length > 0 && (
              <button type="button" className="btn map-toggle" aria-pressed={showRelations} onClick={() => setParam({ related: showRelations ? 'off' : null })}>
                <i className="dashes" /><span>Related{' '}<span className="wide">in content</span></span>
              </button>
            )}
          </div>
          <GraphView map={data} selected={selected} hovered={hovered} showRelations={showRelations} found={found} onSelect={actions.onSelect} onHover={setHovered} />
        </div>
        <MapDetails map={data} selected={selected} overview={overview} {...actions} />
      </div>
    )
  }

  const shown = everything?.questions.length ?? 0
  return (
    <div className="map-page">
      <header className="map-head">
        <div>
          <h1>Research map</h1>
          {everything?.chat_title && <p className="muted">Chat: <Link to={`/chats/${chatId}`}>{everything.chat_title}</Link></p>}
          {!chatId && everything && shown > 0 && <MapFilters chats={chatsOf(everything)} filter={filter} onFilter={setFilter} />}
        </div>
        {chatId && <Link to="/map">Map of all chats</Link>}
        {shown > 0 && (
          <div className="seg" role="group" aria-label="View">
            <button type="button" aria-pressed={!asList} onClick={() => setParam({ view: null })}>Graph</button>
            <button type="button" aria-pressed={asList} onClick={() => setParam({ view: 'list' })}>List</button>
          </div>
        )}
      </header>
      {everything && everything.total_questions > shown && (
        <p className="map-note" role="status">Showing the latest {shown} of {everything.total_questions} answered questions.</p>
      )}
      {content}
    </div>
  )
}
