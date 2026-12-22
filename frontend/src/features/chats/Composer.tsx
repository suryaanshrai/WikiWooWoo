import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { Icon } from '../../app/Icon'
import { post, ApiError } from '../../lib/api/client'
import type { Mode } from '../../lib/types'
import { useDraft } from '../runs/draftStore'
import { chooseMode, useMode } from './mode'

/** The same limit as the API. */
const MAX_CHARS = 4000

interface Submitted { run_id: string; chat_id: string }

export function Composer({ chatId, hasMap }: { chatId?: string; hasMap?: boolean }) {
  const nav = useNavigate()
  const qc = useQueryClient()
  const [text, setText] = useState('')
  const chosenMode = useMode()
  const [retryMode, setRetryMode] = useState<Mode | null>(null) // "Try again" repeats a question in its own mode, once
  const mode = retryMode ?? chosenMode
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const requestId = useRef<string | null>(null) // stable across retries until the server accepts
  const taRef = useRef<HTMLTextAreaElement>(null)
  const draft = useDraft((s) => s.draft)
  const setDraft = useDraft((s) => s.setDraft)

  useEffect(() => {
    if (!draft) return
    setText(draft.text)
    setRetryMode(draft.mode ?? null)
    requestId.current = null // explicit retry always gets a new request_id
    setDraft(null)
    taRef.current?.focus()
  }, [draft, setDraft])

  const pickMode = (picked: Mode) => {
    setRetryMode(null)
    chooseMode(picked).catch(() => {}) // the choice still holds in this tab
  }
  const len = text.trim().length
  const tooLong = len - MAX_CHARS
  const valid = len >= 3 && tooLong <= 0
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
      setRetryMode(null)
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
    <div className={chatId ? 'composer-wrap' : 'composer-home'}>
      <form className="composer" onSubmit={submit} aria-label="Ask a question">
        <textarea
          ref={taRef}
          aria-label="Your question"
          placeholder={chatId ? 'Ask a follow-up…' : 'Ask anything English Wikipedia can answer…'}
          value={text}
          rows={chatId ? 1 : 2}
          aria-invalid={tooLong > 0}
          aria-describedby="question-limit"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) void submit(e as unknown as FormEvent) }}
        />
        <div className="controls">
          <div className="seg" role="group" aria-label="Research mode">
            <button type="button" aria-pressed={mode === 'fast'} title="Quick answer from a few articles" onClick={() => pickMode('fast')}>Fast</button>
            <button type="button" aria-pressed={mode === 'detailed'} title="Deeper research with answer checking; takes longer" onClick={() => pickMode('detailed')}>Detailed</button>
          </div>
          {!chatId && <span className="mode-note">{mode === 'fast' ? 'Quick answer from a few articles' : 'Deeper research with answer checking'}</span>}
          {hasMap && (
            <Link to={`/chats/${chatId}/map`} className="btn map-link" title="Research map of this chat" aria-label="Research map of this chat">
              <Icon name="map" /><span>Map</span>
            </Link>
          )}
          <button className="btn primary" disabled={!valid || busy}>{busy ? 'Asking…' : 'Ask'}</button>
        </div>
        <p id="question-limit" className={'limit' + (tooLong > 0 ? ' err' : '')} aria-live="polite">
          {tooLong > 0
            ? `Too long by ${tooLong.toLocaleString('en')} characters. The limit is ${MAX_CHARS.toLocaleString('en')}.`
            : len > MAX_CHARS * 0.9 && `${len.toLocaleString('en')} of ${MAX_CHARS.toLocaleString('en')} characters`}
        </p>
        {err && <p role="alert" className="err">{err}</p>}
      </form>
    </div>
  )
}
