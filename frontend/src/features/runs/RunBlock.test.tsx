import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/server'
import { clearSession, useAuth } from '../../lib/auth/authStore'
import { Composer } from '../chats/Composer'
import { RunBlock } from './RunBlock'

const detail = {
  run_id: 'r1', chat_id: 'c1', question: 'Who was Turing?', mode: 'fast', status: 'failed', end_reason: 'internal_error',
  budget: { searches_used: 1, searches_max: 3, fetches_used: 0, fetches_max: 3 }, last_event_seq: 2, events: [
    { seq: 1, type: 'stage.started', visibility: 'headline', headline: 'Searching Wikipedia', payload: {} },
  ], error: { message: 'boom' }, answer: null,
}
const wrap = (ui: React.ReactNode) => (
  <QueryClientProvider client={new QueryClient()}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>
)

describe('failed run', () => {
  it('Try again prefills the composer; a resend after a server error reuses its request_id', async () => {
    clearSession(false)
    useAuth.setState({ status: 'authed', accessToken: 't', expiresAt: Date.now() + 600_000, user: { settings: { default_mode: 'detailed' } } as never })
    const ids: string[] = []
    server.use(
      http.get('/v1/runs/r1', () => HttpResponse.json(detail)),
      http.post('/v1/runs', async ({ request }) => {
        const b = (await request.json()) as { request_id: string; question: string; mode: string }
        ids.push(b.request_id)
        expect(b.question).toBe('Who was Turing?')
        expect(b.mode).toBe('fast')
        return ids.length === 1 ? HttpResponse.json({ error: { code: 'internal', message: 'try later' } }, { status: 503 }) : HttpResponse.json({ run_id: 'r2', chat_id: 'c1' }, { status: 201 })
      }),
    )
    const u = userEvent.setup()
    render(wrap(<><RunBlock runId="r1" /><Composer /></>))
    await u.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(screen.getByLabelText('Your question')).toHaveValue('Who was Turing?')
    expect(screen.getByRole('button', { name: 'Fast' })).toHaveAttribute('aria-pressed', 'true')
    await u.click(screen.getByRole('button', { name: 'Ask' }))
    expect(await screen.findByText('try later')).toBeInTheDocument()
    await u.click(screen.getByRole('button', { name: 'Ask' })) // retry after network/5xx error reuses request_id
    await vi.waitFor(() => expect(ids).toHaveLength(2))
    expect(ids).toHaveLength(2)
    expect(ids[0]).toBe(ids[1])
  })
})

const authed = () => {
  clearSession(false)
  useAuth.setState({ status: 'authed', accessToken: 't', expiresAt: Date.now() + 600_000, user: null })
}

describe('question length', () => {
  it('says how much too long a pasted text is instead of cutting it', async () => {
    authed()
    const u = userEvent.setup()
    render(wrap(<Composer />))
    const box = screen.getByLabelText('Your question')
    await u.click(box)
    await u.paste('One.\n\n' + 'x'.repeat(4000))
    expect(box).toHaveValue('One.\n\n' + 'x'.repeat(4000))
    expect(screen.getByText('Too long by 6 characters. The limit is 4,000.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled()
    await u.type(box, '{Backspace>6}')
    expect(screen.getByText('4,000 of 4,000 characters')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled()
  })
  it('shows the parts of a split question', async () => {
    authed()
    const split = { seq: 2, type: 'question.split', visibility: 'headline', headline: 'Split into 2 parts', payload: { parts: ['Who designed Go?', 'Who started Rust?'] } }
    server.use(http.get('/v1/runs/r1', () => HttpResponse.json({ ...detail, events: [split] })))
    render(wrap(<RunBlock runId="r1" />))
    expect(await screen.findByText('Who started Rust?')).toBeInTheDocument()
  })
})

describe('finish notification', () => {
  it.each([
    ['delivered_browser', 0, 'Notification delivered in the browser'],
    ['delivered_email', 1, 'Notification delivered by email'],
    ['pending_email', 0, 'Notification email on its way'],
    ['pending_retry', 2, 'Notification not delivered yet, trying again'],
    ['failed', 5, 'Notification could not be delivered'],
  ])('shows %s after %i attempts', async (status, attempts, text) => {
    authed()
    server.use(http.get('/v1/runs/r1', () => HttpResponse.json({ ...detail, notification: { id: 'n', status, attempts } })))
    render(wrap(<RunBlock runId="r1" />))
    expect(await screen.findByText(text)).toBeInTheDocument()
  })
})

describe('live events', () => {
  it('keeps one stream open when the run detail is fetched again', async () => {
    authed()
    let fetches = 0
    let streams = 0
    const event = { seq: 3, type: 'stage.started', visibility: 'headline', headline: 'Reading', payload: {} }
    server.use(
      http.get('/v1/runs/r1', () => HttpResponse.json({ ...detail, status: 'running', end_reason: null, error: null, last_event_seq: 2 + fetches++ })),
      http.get('/v1/runs/r1/events', () => {
        streams++
        const body = new ReadableStream({ start: (c) => c.enqueue(new TextEncoder().encode(`id: 3\nevent: stage.started\ndata: ${JSON.stringify(event)}\n\n`)) })
        return new HttpResponse(body, { headers: { 'Content-Type': 'text/event-stream' } })
      }),
    )
    const { unmount } = render(wrap(<RunBlock runId="r1" />))
    await vi.waitFor(() => expect(fetches).toBe(2))
    await new Promise((r) => setTimeout(r, 100)) // time for a wrong second stream to open
    expect(streams).toBe(1)
    unmount()
  })
})

describe('clarification', () => {
  it('sends the chosen option and shows why a reply was refused', async () => {
    authed()
    const sent: unknown[] = []
    server.use(
      http.get('/v1/runs/r1', () =>
        HttpResponse.json({
          ...detail, status: 'awaiting_clarification', end_reason: null, error: null,
          clarification: { prompt: 'Which Mercury?', status: 'open', options: { items: [{ option_id: 'o1', label: 'Planet' }, { option_id: 'o2', label: 'Element' }], allow_free_text: true } },
        }),
      ),
      http.get('/v1/runs/r1/events', () => new HttpResponse(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } })),
      http.post('/v1/runs/r1/clarification', async ({ request }) => {
        sent.push(await request.json())
        return HttpResponse.json({ error: { code: 'run_expired', message: 'Clarification window has expired.' } }, { status: 409 })
      }),
    )
    const u = userEvent.setup()
    const { unmount } = render(wrap(<RunBlock runId="r1" />))
    await u.click(await screen.findByRole('button', { name: 'Element' }))
    expect(await screen.findByText('Clarification window has expired.')).toBeInTheDocument()
    await u.type(screen.getByLabelText('Your clarification'), 'the Roman god')
    await u.click(screen.getByRole('button', { name: 'Send' }))
    await vi.waitFor(() => expect(sent).toEqual([{ option_id: 'o2' }, { free_text: 'the Roman god' }]))
    unmount()
  })
})
