import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { post } from '../../lib/api/client'
import { isTerminal, type Answer, type Clarification, type Mode } from '../../lib/types'
import { AnswerView } from './AnswerView'
import { useDraft } from './draftStore'
import { useRun } from './useRun'

const DONE_LABEL: Record<string, string> = {
  completed: 'Answered',
  completed_with_gaps: 'Answered with gaps',
  failed: 'Failed',
  cancelled: 'Cancelled',
  expired: 'Expired',
}

function ClarificationCard({ runId, c }: { runId: string; c: Clarification }) {
  const qc = useQueryClient()
  const [text, setText] = useState('')
  const [err, setErr] = useState('')
  const raw = c.options as unknown
  const options = (Array.isArray(raw) ? raw : ((raw as { items?: Clarification['options'] })?.items ?? [])) as Clarification['options']
  const send = async (body: object) => {
    setErr('')
    try {
      await post(`/v1/runs/${runId}/clarification`, body)
      void qc.invalidateQueries({ queryKey: ['run', runId] })
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  return (
    <div className="card" role="group" aria-label="Clarification needed">
      <h2>{c.prompt}</h2>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', margin: '10px 0' }}>
        {options.map((o) => (
          <button key={o.id ?? o.label} className="btn" onClick={() => send({ option_id: o.id ?? o.option_id })}>{o.label}</button>
        ))}
      </div>
      <form onSubmit={(e) => { e.preventDefault(); if (text.trim()) void send({ free_text: text.trim() }) }} style={{ display: 'flex', gap: 8 }}>
        <input className="input" aria-label="Your clarification" placeholder="Or type your own answer" value={text} onChange={(e) => setText(e.target.value)} />
        <button className="btn primary" disabled={!text.trim()}>Send</button>
      </form>
      {err && <p role="alert" className="err">{err}</p>}
    </div>
  )
}

function NotifyPrompt() {
  const [hidden, setHidden] = useState(() => localStorage.getItem('wk_notif_dismissed') === '1')
  if (hidden || typeof Notification === 'undefined' || Notification.permission !== 'default') return null
  return (
    <div className="banner" style={{ borderRadius: 10 }}>
      <span>Want a desktop alert when research finishes?</span>
      <button className="btn" onClick={() => void Notification.requestPermission().then(() => setHidden(true))}>Enable notifications</button>
      <button className="btn ghost" onClick={() => { localStorage.setItem('wk_notif_dismissed', '1'); setHidden(true) }}>Not now</button>
    </div>
  )
}

export function RunBlock({ runId, showNotifyPrompt }: { runId: string; showNotifyPrompt?: boolean }) {
  const qc = useQueryClient()
  const setDraft = useDraft((s) => s.setDraft)
  const { detail, events, liveState, error } = useRun(runId)
  const [showDetail, setShowDetail] = useState(false)
  if (error && !detail) return <p role="alert" className="err">Could not load this run.</p>
  if (!detail) return <div className="skeleton" aria-busy="true" />
  const terminal = isTerminal(detail.status)
  const visible = events.filter((e) => showDetail || e.visibility === 'headline')
  const detailCount = events.filter((e) => e.visibility === 'detail').length
  const b = detail.budget
  const answer = detail.answer as unknown as Answer | null
  const retry = () => setDraft({ text: detail.question, mode: detail.mode as Mode })
  const timeline = (
    <ol className="timeline" aria-label="Research progress">
      {visible.map((e, i) => (
        <li key={e.seq} className={!terminal && i === visible.length - 1 ? 'active' : ''}>
          {e.headline ?? e.type}
        </li>
      ))}
    </ol>
  )
  return (
    <section className="run" aria-label={`Run: ${detail.question}`} data-status={detail.status}>
      <h2 className="q">{detail.question}</h2>
      <div className="meter" aria-live="polite">
        <span className="pill">{detail.mode}</span>
        <span>Searches {b.searches_used}/{b.searches_max}</span>
        <span>Articles {b.fetches_used}/{b.fetches_max}</span>
        {!terminal && <span>{detail.status === 'queued' ? `Queued${detail.queue_position ? ` (position ${detail.queue_position})` : ''}` : detail.status === 'awaiting_clarification' ? 'Waiting for you' : (detail.phase ?? 'Working')}</span>}
        {liveState === 'reconnecting' && <span>Reconnecting…</span>}
        {liveState === 'limited' && <span>Live stream limit reached across open tabs; updating every 5 seconds.</span>}
        {terminal && <span className={detail.status === 'failed' ? 'status-failed' : 'status-ok'}>{DONE_LABEL[detail.status]}</span>}
      </div>
      {!terminal && showNotifyPrompt && <NotifyPrompt />}
      {detail.status === 'awaiting_clarification' && detail.clarification && (
        <ClarificationCard runId={runId} c={detail.clarification as unknown as Clarification} />
      )}
      {terminal ? (
        <details>
          <summary>Research steps ({events.filter((e) => e.visibility === 'headline').length})</summary>
          {timeline}
        </details>
      ) : (
        timeline
      )}
      {detailCount > 0 && (
        <button className="btn ghost" style={{ justifySelf: 'start' }} aria-pressed={showDetail} onClick={() => setShowDetail((v) => !v)}>
          {showDetail ? 'Hide details' : `Show details (${detailCount})`}
        </button>
      )}
      {!terminal && (
        <button className="btn" style={{ justifySelf: 'start' }} onClick={() => void post(`/v1/runs/${runId}/cancel`).then(() => qc.invalidateQueries({ queryKey: ['run', runId] }))}>
          Cancel run
        </button>
      )}
      {(detail.status === 'completed' || detail.status === 'completed_with_gaps') && <AnswerView answer={answer} />}
      {detail.status === 'failed' && (
        <div role="alert" className="card">
          <p className="status-failed">This run failed{detail.error && typeof detail.error.message === 'string' ? `: ${detail.error.message}` : '.'}</p>
          <button className="btn primary" onClick={retry}>Try again</button>
        </div>
      )}
      {detail.status === 'cancelled' && detail.end_reason === 'inactivity_timeout' && (
        <button className="btn" style={{ justifySelf: 'start' }} onClick={retry}>Ask again</button>
      )}
    </section>
  )
}
