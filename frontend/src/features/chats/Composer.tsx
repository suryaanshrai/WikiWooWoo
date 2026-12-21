import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { post, ApiError } from '../../lib/api/client'
import { useAuth } from '../../lib/auth/authStore'
import type { Mode } from '../../lib/types'
import { useDraft } from '../runs/draftStore'

interface Submitted { run_id: string; chat_id: string }

export function Composer({ chatId }: { chatId?: string }) {
  const nav = useNavigate()
  const qc = useQueryClient()
  const user = useAuth((s) => s.user)
  const [text, setText] = useState('')
  const [mode, setMode] = useState<Mode>((user?.settings.default_mode as Mode) ?? 'detailed')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const requestId = useRef<string | null>(null) // stable across retries until the server accepts
  const taRef = useRef<HTMLTextAreaElement>(null)
  const draft = useDraft((s) => s.draft)
  const setDraft = useDraft((s) => s.setDraft)

  useEffect(() => {
    if (!draft) return
    setText(draft.text)
    if (draft.mode) setMode(draft.mode)
    requestId.current = null // explicit retry always gets a new request_id
    setDraft(null)
    taRef.current?.focus()
  }, [draft, setDraft])

  const len = text.trim().length
  const valid = len >= 3 && text.length <= 2000
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!valid || busy) return
    setBusy(true)
    setErr('')
    requestId.current ??= crypto.randomUUID()
    try {
      const r = await post<Submitted>('/v1/runs', { request_id: requestId.current, question: text.trim(), mode, chat_id: chatId })
      requestId.current = null
      setText('')
      void qc.invalidateQueries({ queryKey: ['chats'] })
      void qc.invalidateQueries({ queryKey: ['chat', r.chat_id] })
      nav(`/chats/${r.chat_id}?run=${r.run_id}`)
    } catch (e2) {
      const a = e2 as ApiError
      if (a.code === 'request_id_conflict') requestId.current = null
      setErr(a.retryAfter ? `${a.message} Try again in ${a.retryAfter}s.` : a.message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="composer-wrap">
      <form className="composer" onSubmit={submit} aria-label="Ask a question">
        <textarea
          ref={taRef}
          aria-label="Your question"
          placeholder="Ask anything English Wikipedia can answer…"
          value={text}
          rows={2}
          maxLength={2000}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) void submit(e as unknown as FormEvent) }}
        />
        <div className="row">
          <div className="seg" role="group" aria-label="Research mode">
            <button type="button" aria-pressed={mode === 'fast'} title="Quick answer from a few articles" onClick={() => setMode('fast')}>Fast</button>
            <button type="button" aria-pressed={mode === 'detailed'} title="Deeper research with answer checking; takes longer" onClick={() => setMode('detailed')}>Detailed</button>
          </div>
          <button className="btn primary" disabled={!valid || busy}>Ask</button>
        </div>
        {err && <p role="alert" className="err" style={{ margin: 0 }}>{err}</p>}
      </form>
    </div>
  )
}
