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
  it('Try again prefills the composer and submits with a fresh request_id', async () => {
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
