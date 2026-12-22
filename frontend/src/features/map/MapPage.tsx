import { useMemo, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { ApiError, get } from '../../lib/api/client'
import type { ResearchMap } from '../../lib/types'
import { useDraft } from '../runs/draftStore'
import { GraphView } from './GraphView'
import { ListView } from './ListView'
import { Insights, MapDetails, type MapActions } from './MapDetails'
import { MapSearch, findNodes } from './MapSearch'
import { Overview } from './Overview'

/** The research map of one chat, or of all chats when the address names none. */
export function MapPage() {
  const { chatId } = useParams()
  const nav = useNavigate()
  const setDraft = useDraft((s) => s.setDraft)
  // The view and the selection live in the address, so Back returns to them.
  const [params, setParams] = useSearchParams()
  const asList = params.get('view') === 'list'
  const showRelations = params.get('related') !== 'off'
  const selected = params.get('node')
  const [hovered, setHovered] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const { data, error, refetch } = useQuery({
    queryKey: ['map', chatId ?? 'all'],
    queryFn: () => get<ResearchMap>(chatId ? `/v1/map?chat_id=${chatId}` : '/v1/map'),
  })
  const found = useMemo(() => (data ? findNodes(data, query) : null), [data, query])

  const setParam = (changes: Record<string, string | null>) =>
    setParams((old) => {
      for (const [name, value] of Object.entries(changes)) {
        if (value) old.set(name, value)
        else old.delete(name)
      }
      return old
    }, { replace: true })
  const actions: MapActions = {
    onSelect: (id) => {
      document.getElementById(id ?? selected ?? '')?.focus({ preventScroll: true })
      setQuery('')
      setParam({ node: id, view: null })
    },
    onHover: setHovered,
    onAsk: (text) => {
      setDraft({ text })
      nav(chatId && !data?.chat_archived ? `/chats/${chatId}` : '/')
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
  } else if (!data) {
    content = (
      <div className="pending" role="status" aria-busy="true" aria-label="Loading map">
        <div className="skeleton title" /><div className="skeleton" /><div className="skeleton short" />
      </div>
    )
  } else if (!data.questions.length) {
    content = (
      <div className="page-error">
        <p>{chatId ? 'This chat has no answered question yet.' : 'You have no answered question yet.'} The map shows a question once its answer is ready.</p>
        {chatId ? <Link to={`/chats/${chatId}`}>Back to the chat</Link> : <Link to="/">Ask a question</Link>}
      </div>
    )
  } else {
    const overview = <Overview map={data} chatId={chatId} {...actions} />
    content = asList ? (
      <ListView map={data}><Insights map={data} {...actions} />{overview}</ListView>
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

  const shown = data?.questions.length ?? 0
  return (
    <div className="map-page">
      <header className="map-head">
        <div>
          <h1>Research map</h1>
          <p className="muted">
            {data?.chat_title ? <>Chat: <Link to={`/chats/${chatId}`}>{data.chat_title}</Link></> : !chatId && 'All your chats'}
          </p>
        </div>
        {chatId && <Link to="/map">Map of all chats</Link>}
        {shown > 0 && (
          <div className="seg" role="group" aria-label="View">
            <button type="button" aria-pressed={!asList} onClick={() => setParam({ view: null })}>Graph</button>
            <button type="button" aria-pressed={asList} onClick={() => setParam({ view: 'list' })}>List</button>
          </div>
        )}
      </header>
      {data && data.total_questions > shown && (
        <p className="map-note" role="status">Showing the latest {shown} of {data.total_questions} answered questions.</p>
      )}
      {content}
    </div>
  )
}
