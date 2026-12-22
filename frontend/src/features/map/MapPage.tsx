import { Link, useParams, useSearchParams } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { ApiError, get } from '../../lib/api/client'
import type { ResearchMap } from '../../lib/types'
import { GraphView } from './GraphView'
import { ListView } from './ListView'
import { MapDetails } from './MapDetails'

/** The research map of one chat, or of all chats when the address names none. */
export function MapPage() {
  const { chatId } = useParams()
  // The view and the selection live in the address, so Back returns to them.
  const [params, setParams] = useSearchParams()
  const asList = params.get('view') === 'list'
  const selected = params.get('node')
  const { data, error, refetch } = useQuery({
    queryKey: ['map', chatId ?? 'all'],
    queryFn: () => get<ResearchMap>(chatId ? `/v1/map?chat_id=${chatId}` : '/v1/map'),
  })

  const setParam = (name: string, value: string | null) =>
    setParams((old) => {
      if (value) old.set(name, value)
      else old.delete(name)
      return old
    }, { replace: true })
  const select = (id: string | null) => {
    document.getElementById(id ?? selected ?? '')?.focus({ preventScroll: true })
    setParam('node', id)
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
  } else if (asList) {
    content = <ListView map={data} />
  } else {
    content = (
      <div className="map-body">
        <GraphView map={data} selected={selected} onSelect={select} />
        <MapDetails map={data} selected={selected} onSelect={select} />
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
            <button type="button" aria-pressed={!asList} onClick={() => setParam('view', null)}>Graph</button>
            <button type="button" aria-pressed={asList} onClick={() => setParam('view', 'list')}>List</button>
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
