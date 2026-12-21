import { useAuth, ensureFreshToken } from '../auth/authStore'
import { SseParser, type SseMessage } from './parser'

export interface StreamOptions {
  url: string
  lastEventId?: string
  onMessage: (m: SseMessage) => void
  /** Return true to stop (terminal event seen). Checked after every message. */
  isDone?: (m: SseMessage) => boolean
  onState?: (s: 'open' | 'reconnecting' | 'limited') => void
  signal: AbortSignal
  watchdogMs?: number
}

const sleep = (ms: number, signal: AbortSignal) =>
  new Promise<void>((res) => {
    const t = setTimeout(res, ms)
    signal.addEventListener('abort', () => (clearTimeout(t), res()), { once: true })
  })

/**
 * Fetch-based SSE client (EventSource cannot send Authorization).
 * Reconnects with Last-Event-ID, 35s stall watchdog, 0ms reconnect on `reauth`,
 * exp backoff 3-30s, and a 5s retry on 429 (caller falls back to REST polling via onState('limited')).
 */
export async function fetchStream(o: StreamOptions): Promise<void> {
  let lastId = o.lastEventId ?? ''
  let attempt = 0
  let retryMs: number | undefined
  const watchdogMs = o.watchdogMs ?? 35_000

  while (!o.signal.aborted) {
    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      await sleep(1000, o.signal)
      continue
    }
    const ctl = new AbortController()
    const abort = () => ctl.abort()
    o.signal.addEventListener('abort', abort, { once: true })
    let dog: ReturnType<typeof setTimeout> | undefined
    const kick = () => {
      clearTimeout(dog)
      dog = setTimeout(() => ctl.abort(), watchdogMs)
    }
    let done = false
    let reauth = false
    let delay = 0
    try {
      const headers: Record<string, string> = { Accept: 'text/event-stream' }
      const token = useAuth.getState().accessToken
      if (token) headers.Authorization = `Bearer ${token}`
      if (lastId) headers['Last-Event-ID'] = lastId
      kick()
      const res = await fetch(o.url, { headers, signal: ctl.signal })
      if (res.status === 401) {
        await ensureFreshToken(true) // throws (and signs out) if refresh fails
        continue
      }
      if (res.status === 429) {
        o.onState?.('limited')
        delay = 5000
      } else if (!res.ok || !res.body) {
        throw new Error('stream http ' + res.status)
      } else {
        o.onState?.('open')
        const parser = new SseParser((m) => {
          attempt = 0
          if (m.id) lastId = m.id
          if (m.event === 'reauth') reauth = true
          else o.onMessage(m)
          if (o.isDone?.(m)) done = true
        })
        const reader = res.body.getReader()
        const dec = new TextDecoder()
        for (;;) {
          const { value, done: eof } = await reader.read()
          if (eof) break
          kick()
          parser.feed(dec.decode(value, { stream: true }))
          if (parser.retry) retryMs = parser.retry
          if (done) break
        }
        if (done) {
          void reader.cancel().catch(() => {})
          return
        }
        if (reauth) {
          await ensureFreshToken(true)
          continue // 0ms reconnect, no UI flash
        }
        delay = 500 // server closed without terminal event: quick reconnect
      }
    } catch {
      if (o.signal.aborted) return
      if (useAuth.getState().status === 'anon') return
      o.onState?.('reconnecting')
      const base = retryMs ?? 3000
      delay = Math.min(30_000, base * 2 ** attempt) * (0.8 + Math.random() * 0.4)
      attempt++
    } finally {
      clearTimeout(dog)
      o.signal.removeEventListener('abort', abort)
    }
    if (delay) await sleep(delay, o.signal)
  }
}
