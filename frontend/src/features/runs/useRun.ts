import { useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { get } from '../../lib/api/client'
import { fetchStream } from '../../lib/sse/fetchStream'
import { handleNotification } from '../../lib/notifications/coordinator'
import { isTerminal, type RunDetail, type RunEvent } from '../../lib/types'

const TERMINAL_EVENTS = ['run.finished', 'run.expired', 'run.cancelled']

type LiveState = 'idle' | 'open' | 'reconnecting' | 'limited'

/** Run detail (REST) + live events (SSE while non-terminal), deduped by seq. */
export function useRun(runId: string) {
  const qc = useQueryClient()
  const liveRef = useRef<LiveState>('idle')
  const q = useQuery({
    queryKey: ['run', runId],
    queryFn: () => get<RunDetail>(`/v1/runs/${runId}?include_events=true`),
    // 'limited' => 5s REST polling fallback (stream cap reached). After the run ends, follow the
    // notification until it is delivered or given up.
    refetchInterval: (s) => {
      if (liveRef.current === 'limited') return 5000
      const notification = s.state.data?.notification?.status ?? ''
      return /^(pending|sending)/.test(notification) ? 10_000 : false
    },
  })
  const [live, setLive] = useState<RunEvent[]>([])
  const [liveState, setLiveStateRaw] = useState<LiveState>('idle')
  const setLiveState = (s: LiveState) => ((liveRef.current = s), setLiveStateRaw(s))
  const detail = q.data
  const streaming = !!detail && !isTerminal(detail.status)
  const startSeq = useRef<number | null>(null)
  if (detail && startSeq.current === null) startSeq.current = detail.last_event_seq

  const notifyFinished = useEffectEvent((id: string, headline?: string | null) =>
    handleNotification({
      id,
      title: headline ?? 'Research finished',
      body: detail?.question.slice(0, 120) ?? '',
      targetPath: `/chats/${detail?.chat_id}?run=${runId}`,
    }),
  )

  useEffect(() => {
    if (!streaming) return
    const ctl = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const refresh = () => {
      clearTimeout(timer)
      timer = setTimeout(() => void qc.invalidateQueries({ queryKey: ['run', runId] }), 300)
    }
    void fetchStream({
      url: `/v1/runs/${runId}/events`,
      lastEventId: String(startSeq.current ?? 0),
      signal: ctl.signal,
      onState: (s) => setLiveState(s),
      onMessage: (m) => {
        let ev: RunEvent
        try {
          ev = JSON.parse(m.data)
        } catch {
          return
        }
        setLive((l) => (l.some((x) => x.seq === ev.seq) ? l : [...l, ev]))
        refresh()
        if (ev.type === 'run.finished' && typeof ev.payload.notification_id === 'string') {
          void notifyFinished(ev.payload.notification_id, ev.headline)
        }
      },
      isDone: (m) => TERMINAL_EVENTS.includes(m.event),
    }).finally(() => setLiveState('idle'))
    return () => {
      ctl.abort()
      clearTimeout(timer)
    }
    // Re-open only when streaming toggles; seq continuity is carried by startSeq/Last-Event-ID.
  }, [streaming, runId, qc])

  const events = useMemo(() => {
    const m = new Map<number, RunEvent>()
    for (const e of [...(detail?.events ?? []), ...live]) m.set(e.seq, e)
    return [...m.values()].sort((a, b) => a.seq - b.seq)
  }, [detail?.events, live])

  return { ...q, detail, events, liveState }
}
