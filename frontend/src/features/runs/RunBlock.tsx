import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { post } from '../../lib/api/client'
import { isTerminal, type Answer, type Clarification, type Mode } from '../../lib/types'
import { Icon, type IconName } from '../../app/Icon'
import { toastError } from '../../app/Toasts'
import { ArticleCards } from './ArticleCards'
import { AnswerView } from './AnswerView'
import { toSteps } from './describeEvent'
import { useDraft } from './draftStore'
import { Question, shorten } from './Question'
import { useRun } from './useRun'

const DONE_LABEL: Record<string, string> = {
  completed: 'Answered',
  completed_with_gaps: 'Answered with gaps',
  failed: 'Failed',
  cancelled: 'Cancelled',
  expired: 'Expired',
}

/** Whether the finish notification arrived or is waiting for another attempt. */
function notificationText(n: { status: string; attempts: number }): string | null {
  switch (n.status) {
    case 'delivered_browser':
      return 'Notification delivered in the browser'
    case 'delivered_email':
      return 'Notification delivered by email'
    case 'pending_browser':
      return 'Notification waiting for an open tab'
    case 'pending_retry':
      return 'Notification not delivered yet, trying again'
    case 'pending_email':
    case 'sending':
      return n.attempts > 0 ? 'Notification not delivered yet, trying again' : 'Notification email on its way'
    case 'failed':
      return 'Notification could not be delivered'
  }
  return null
}

function stepIcon(type: string, text: string): IconName {
  const s = `${type} ${text}`
  if (/search|retrieval/i.test(s)) return 'search'
  if (/judge|citations|check|review|verif/i.test(s)) return 'check'
  if (/answer|writ|draft/i.test(s)) return 'write'
  if (/article|^\S+ read/i.test(s)) return 'article'
  return 'dot'
}

function ClarificationCard({ runId, c }: { runId: string; c: Clarification }) {
  const qc = useQueryClient()
  const [text, setText] = useState('')
  const [err, setErr] = useState('')
  const raw = c.options as unknown as Clarification['options'] | { items?: Clarification['options']; allow_free_text?: boolean } | null
  const options = Array.isArray(raw) ? raw : (raw?.items ?? [])
  const freeText = Array.isArray(raw) || raw?.allow_free_text !== false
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
    <div className="clarify" role="group" aria-label="Clarification needed">
      <h3>{c.prompt}</h3>
      <div className="options">
        {options.map((o) => (
          <button key={o.id ?? o.label} className="btn large" onClick={() => send({ option_id: o.id ?? o.option_id })}>{o.label}</button>
        ))}
      </div>
      {freeText && (
        <form onSubmit={(e) => { e.preventDefault(); if (text.trim()) void send({ free_text: text.trim() }) }}>
          <input className="input" aria-label="Your clarification" placeholder="Or type your own answer" value={text} onChange={(e) => setText(e.target.value)} />
          <button className="btn" disabled={!text.trim()}>Send</button>
        </form>
      )}
      {err && <p role="alert" className="err">{err}</p>}
    </div>
  )
}

function NotifyPrompt() {
  const [hidden, setHidden] = useState(() => localStorage.getItem('wk_notif_dismissed') === '1')
  if (hidden || typeof Notification === 'undefined' || Notification.permission !== 'default') return null
  return (
    <div className="notify">
      <span>Want a desktop alert when research finishes?</span>
      <button className="btn" onClick={() => void Notification.requestPermission().then(() => setHidden(true))}>Enable notifications</button>
      <button className="btn ghost" onClick={() => { localStorage.setItem('wk_notif_dismissed', '1'); setHidden(true) }}>Not now</button>
    </div>
  )
}

function Meter({ label, used, max }: { label: string; used: number; max: number }) {
  return (
    <span className="meter">
      {label}
      <span className="ticks" aria-hidden="true">
        {Array.from({ length: max }, (_, i) => <i key={i} className={i < used ? 'on' : ''} />)}
      </span>
      <span>{used} of {max}</span>
    </span>
  )
}

export function RunBlock({ runId, showNotifyPrompt, scrollTo, meta }: { runId: string; showNotifyPrompt?: boolean; scrollTo?: boolean; meta?: React.ReactNode }) {
  const qc = useQueryClient()
  const setDraft = useDraft((s) => s.setDraft)
  const { detail, events, liveState, error } = useRun(runId)
  const [showDetail, setShowDetail] = useState(false)
  const root = useRef<HTMLElement>(null)
  const scrolled = useRef(false)
  const loaded = !!detail
  useEffect(() => {
    if (!scrollTo) scrolled.current = false
    else if (loaded && !scrolled.current) {
      scrolled.current = true
      root.current?.scrollIntoView?.({ block: 'start' })
    }
  }, [scrollTo, loaded])
  if (error && !detail) return <p role="alert" className="err">Couldn’t load this run.</p>
  if (!detail) return <div className="skeleton" aria-busy="true" />
  const terminal = isTerminal(detail.status)
  const steps = toSteps(events)
  const visible = steps.filter((e) => showDetail || e.visibility === 'headline')
  const detailCount = steps.filter((e) => e.visibility === 'detail').length
  const headlines = steps.filter((e) => e.visibility === 'headline')
  const b = detail.budget
  const answer = detail.answer as unknown as Answer | null
  const retry = () => setDraft({ text: detail.question, mode: detail.mode as Mode })
  const waiting = detail.status === 'awaiting_clarification'
  const queued = detail.status === 'queued'
  const now = waiting ? 'Waiting for you' : queued ? 'Waiting in the queue' : (headlines.at(-1)?.text ?? 'Getting started')
  const cancel = () =>
    post(`/v1/runs/${runId}/cancel`)
      .then(() => qc.invalidateQueries({ queryKey: ['run', runId] }))
      .catch((e) => toastError('Couldn’t cancel the run', e))
  const timeline = (
    <ol className="timeline" aria-label="Research progress">
      {visible.map((e, i) => (
        <li key={e.seq} className={(e.visibility === 'detail' ? 'detail ' : '') + (!terminal && i === visible.length - 1 ? 'active' : '')}>
          <span className="node"><Icon name={stepIcon(e.type, e.text)} size={14} /></span>
          {e.type === 'question.split' ? (
            <>{e.text}<ul>{e.parts.map((part) => <li key={part}>{part}</li>)}</ul></>
          ) : e.parts.length > 1 ? (
            <details><summary>{e.text}</summary><ul>{e.parts.map((part) => <li key={part}>{part}</li>)}</ul></details>
          ) : e.text}
        </li>
      ))}
    </ol>
  )
  const toggle = detailCount > 0 && (
    <button className="btn ghost" aria-pressed={showDetail} onClick={() => setShowDetail((v) => !v)}>
      {showDetail ? 'Hide details' : `Show details (${detailCount})`}
    </button>
  )
  return (
    <section ref={root} className="run" aria-label={`Run: ${shorten(detail.question, 100)}`} data-status={detail.status}>
      <Question text={detail.question} />
      {!terminal && (
        <p className="live" aria-live="polite">
          <span className="running-dot" aria-hidden="true" />
          {now}
        </p>
      )}
      <div className="meta">
        {terminal && <span className={detail.status === 'failed' ? 'err' : 'done'}>{DONE_LABEL[detail.status]}</span>}
        <span>{detail.mode === 'fast' ? 'Fast mode' : 'Detailed mode'}</span>
        <Meter label="Searches" used={b.searches_used} max={b.searches_max} />
        <ArticleCards runIds={[runId]}><Meter label="Articles" used={b.fetches_used} max={b.fetches_max} /></ArticleCards>
        {meta}
        {terminal && detail.notification && notificationText(detail.notification) && <span>{notificationText(detail.notification)}</span>}
        {queued && <span>Queued{detail.queue_position ? ` (position ${detail.queue_position})` : ''}</span>}
        {liveState === 'reconnecting' && <span>Reconnecting…</span>}
        {liveState === 'limited' && <span>Live stream limit reached across open tabs; updating every 5 seconds.</span>}
      </div>
      {!terminal && showNotifyPrompt && <NotifyPrompt />}
      {waiting && detail.clarification && <ClarificationCard runId={runId} c={detail.clarification as unknown as Clarification} />}
      {terminal ? (
        <details className="steps">
          <summary>Research steps ({headlines.length})</summary>
          {timeline}
          {toggle}
        </details>
      ) : (
        <>
          {timeline}
          <div className="run-actions">
            <button className="btn" onClick={() => void cancel()}>Cancel run</button>
            {toggle}
          </div>
        </>
      )}
      {(detail.status === 'completed' || detail.status === 'completed_with_gaps') && <AnswerView answer={answer} />}
      {detail.status === 'failed' && (
        <div role="alert" className="failed">
          <p>This run failed{detail.error && typeof detail.error.message === 'string' ? `: ${detail.error.message}` : '.'}</p>
          <button className="btn primary" onClick={retry}>Try again</button>
        </div>
      )}
      {detail.status === 'cancelled' && detail.end_reason === 'inactivity_timeout' && (
        <button className="btn start" onClick={retry}>Ask again</button>
      )}
    </section>
  )
}
