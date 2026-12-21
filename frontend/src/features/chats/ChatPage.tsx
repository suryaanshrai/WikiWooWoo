import { useParams, useSearchParams } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { get } from '../../lib/api/client'
import type { ChatDetail } from '../../lib/types'
import { RunBlock } from '../runs/RunBlock'
import { Composer } from './Composer'

export function NewChat() {
  return (
    <>
      <div className="thread">
        <div className="empty">
          <h1>What do you want to research?</h1>
          <p className="muted">Searches English Wikipedia, reads the articles, and answers with citations.</p>
        </div>
      </div>
      <Composer />
    </>
  )
}

export function ChatPage() {
  const { chatId = '' } = useParams()
  const [sp] = useSearchParams()
  const { data, error } = useQuery({ queryKey: ['chat', chatId], queryFn: () => get<ChatDetail>(`/v1/chats/${chatId}`) })
  if (error) return <div className="thread"><p role="alert" className="err">Chat not found.</p></div>
  const runs = [...(data?.runs ?? [])].sort((a, b) => a.chat_ordinal - b.chat_ordinal)
  const archived = data?.status === 'archived'
  return (
    <>
      <div className="thread">
        {data && <h1>{data.title}</h1>}
        {runs.map((r, i) => (
          <RunBlock key={r.id} runId={r.id} showNotifyPrompt={i === 0 && sp.get('run') === r.id} />
        ))}
      </div>
      {archived ? <p className="muted" style={{ textAlign: 'center' }}>This chat is archived.</p> : <Composer chatId={chatId} />}
    </>
  )
}
