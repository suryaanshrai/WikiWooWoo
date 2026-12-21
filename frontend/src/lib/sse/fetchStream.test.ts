import { beforeEach, describe, expect, it } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/server'
import { clearSession, useAuth } from '../auth/authStore'
import { fetchStream } from './fetchStream'

const enc = new TextEncoder()
const frame = (id: number, type: string, payload = {}) =>
  `id: ${id}\nevent: ${type}\ndata: ${JSON.stringify({ seq: id, type, payload })}\n\n`
const sse = (...parts: string[]) =>
  new HttpResponse(new ReadableStream({ start(c) { parts.forEach((p) => c.enqueue(enc.encode(p))); c.close() } }), {
    headers: { 'Content-Type': 'text/event-stream' },
  })

beforeEach(() => {
  clearSession(false)
  useAuth.setState({ status: 'authed', accessToken: 'tok1', expiresAt: Date.now() + 600_000, user: null })
})

describe('fetchStream', () => {
  it('reconnects on reauth with a fresh token and Last-Event-ID, dedupes by caller and stops on terminal event', async () => {
    const seen: { auth: string | null; last: string | null }[] = []
    server.use(
      http.post('/v1/auth/refresh', () => HttpResponse.json({ access_token: 'tok2', expires_in: 600, user: { id: 'u' } })),
      http.get('/v1/runs/r1/events', ({ request }) => {
        seen.push({ auth: request.headers.get('authorization'), last: request.headers.get('last-event-id') })
        return seen.length === 1
          ? sse(frame(1, 'stage.started'), frame(2, 'search.completed'), 'event: reauth\ndata: {"reason":"token_expiring"}\n\n')
          : sse(frame(3, 'answer.ready'), frame(4, 'run.finished'))
      }),
    )
    const got: string[] = []
    await fetchStream({
      url: '/v1/runs/r1/events',
      signal: new AbortController().signal,
      onMessage: (m) => got.push(m.event),
      isDone: (m) => m.event === 'run.finished',
    })
    expect(got).toEqual(['stage.started', 'search.completed', 'answer.ready', 'run.finished'])
    expect(seen).toEqual([{ auth: 'Bearer tok1', last: null }, { auth: 'Bearer tok2', last: '2' }])
  })

  it('on 401 refreshes once and retries with the new token', async () => {
    const auths: (string | null)[] = []
    server.use(
      http.post('/v1/auth/refresh', () => HttpResponse.json({ access_token: 'tok2', expires_in: 600, user: { id: 'u' } })),
      http.get('/v1/stream', ({ request }) => {
        auths.push(request.headers.get('authorization'))
        return auths.length === 1 ? new HttpResponse(null, { status: 401 }) : sse(frame(1, 'run.finished'))
      }),
    )
    await fetchStream({ url: '/v1/stream', signal: new AbortController().signal, onMessage: () => {}, isDone: (m) => m.event === 'run.finished' })
    expect(auths).toEqual(['Bearer tok1', 'Bearer tok2'])
  })

  it('reports the 429 stream cap as limited instead of tight-looping', async () => {
    let hits = 0
    server.use(http.get('/v1/stream', () => (hits++, new HttpResponse(null, { status: 429 }))))
    const ctl = new AbortController()
    const states: string[] = []
    void fetchStream({ url: '/v1/stream', signal: ctl.signal, onMessage: () => {}, onState: (s) => states.push(s) })
    await new Promise((r) => setTimeout(r, 300))
    ctl.abort()
    expect(states).toContain('limited')
    expect(hits).toBe(1)
  })
})
