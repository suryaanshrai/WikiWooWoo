import { Link, useParams, useSearchParams } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { get, ApiError } from '../../lib/api/client'
import type { ChatDetail } from '../../lib/types'
import { ArticleCards } from '../runs/ArticleCards'
import { RunBlock } from '../runs/RunBlock'
import { HomeFact } from '../facts/HomeFact'
import { Composer } from './Composer'
import { Threads } from './Threads'

export function NewChat() {
  return (
    <div className="home">
      <h1>What do you want to research?</h1>
      <Composer />
      <HomeFact />
      <Threads />
    </div>
  )
}

/** A chat is usually titled after its first question, possibly cut short. */
const repeats = (title: string, question = '') => question.replace(/\s+/g, ' ').startsWith(title.replace(/(…|\.\.\.)$/, '').replace(/\s+/g, ' ').trim())

export function ChatPage() {
  const { chatId = '' } = useParams()
  const [sp] = useSearchParams()
  const { data, error, refetch } = useQuery({ queryKey: ['chat', chatId], queryFn: () => get<ChatDetail>(`/v1/chats/${chatId}`) })
  if (error && !data) {
    const gone = error instanceof ApiError && (error.status === 404 || error.status === 422)
    return (
      <div className="thread">
        <div role="alert" className="page-error">
          <p>{gone ? 'This chat doesn’t exist or was removed.' : 'Couldn’t load this chat.'}</p>
          {gone ? <Link to="/">Start a new question</Link> : <button className="btn" onClick={() => void refetch()}>Try again</button>}
        </div>
      </div>
    )
  }
  if (!data)
    return (
      <div className="thread" role="status" aria-busy="true" aria-label="Loading chat">
        <div className="skeleton title" /><div className="skeleton" /><div className="skeleton short" />
      </div>
    )
  const runs = [...(data.runs ?? [])].sort((a, b) => a.chat_ordinal - b.chat_ordinal)
  const hasMap = runs.some((r) => r.status === 'completed' || r.status === 'completed_with_gaps')
  return (
    <>
      <div className="thread">
        <h1 className={repeats(data.title, runs[0]?.question) ? 'sr-only' : 'chat-heading'}>{data.title}</h1>
        {runs.map((r, i) => (
          <RunBlock
            key={r.id} runId={r.id} showNotifyPrompt={i === 0 && sp.get('run') === r.id} scrollTo={sp.get('run') === r.id}
            meta={i === 0 && runs.length > 1 && <ArticleCards runIds={runs.map((run) => run.id)} />}
          />
        ))}
      </div>
      {data.status === 'archived' ? <p className="archived">This chat is archived. {hasMap && <Link to={`/chats/${chatId}/map`}>Research map</Link>}</p> : <Composer chatId={chatId} hasMap={hasMap} />}
    </>
  )
}
