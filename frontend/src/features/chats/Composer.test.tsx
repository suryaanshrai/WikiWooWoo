import { beforeEach, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { http, HttpResponse } from 'msw'
import { clearSession, useAuth } from '../../lib/auth/authStore'
import { server } from '../../test/server'
import { useDraft } from '../runs/draftStore'
import { Composer } from './Composer'

const open = (chatId?: string, hasMap = false) =>
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><Composer chatId={chatId} hasMap={hasMap} /></MemoryRouter></QueryClientProvider>)
const pressed = () => screen.getByRole('group', { name: 'Research mode' }).querySelector('[aria-pressed="true"]')!.textContent

beforeEach(() => {
  clearSession(false)
  useAuth.setState({ status: 'authed', accessToken: 't', expiresAt: Date.now() + 600_000, user: { settings: { default_mode: 'fast' } } as never })
})

it('keeps the chosen mode in the next prompt bar and saves it', async () => {
  const saved: unknown[] = []
  server.use(http.patch('/v1/me', async ({ request }) => HttpResponse.json(saved.push(await request.json()))))
  const first = open()
  expect(pressed()).toBe('Fast')
  await userEvent.click(screen.getByRole('button', { name: 'Detailed' }))
  first.unmount()
  open('c1')
  expect(pressed()).toBe('Detailed')
  await vi.waitFor(() => expect(saved).toEqual([{ settings: { default_mode: 'detailed' } }]))
})

it('still asks in the chosen mode when saving it fails', async () => {
  const modes: string[] = []
  server.use(
    http.patch('/v1/me', () => HttpResponse.error()),
    http.post('/v1/runs', async ({ request }) => {
      modes.push(((await request.json()) as { mode: string }).mode)
      return HttpResponse.json({ run_id: 'r1', chat_id: 'c1' }, { status: 201 })
    }),
  )
  open()
  await userEvent.click(screen.getByRole('button', { name: 'Detailed' }))
  await userEvent.type(screen.getByLabelText('Your question'), 'Who was Turing?')
  await userEvent.click(screen.getByRole('button', { name: 'Ask' }))
  await vi.waitFor(() => expect(modes).toEqual(['detailed']))
  expect(pressed()).toBe('Detailed')
})

it('repeats a question in its own mode without changing the choice', async () => {
  server.use(http.post('/v1/runs', () => HttpResponse.json({ run_id: 'r1', chat_id: 'c1' }, { status: 201 })))
  useDraft.setState({ draft: { text: 'Who was Turing?', mode: 'detailed' } })
  open('c1')
  expect(pressed()).toBe('Detailed')
  await userEvent.click(screen.getByRole('button', { name: 'Ask' }))
  await vi.waitFor(() => expect(pressed()).toBe('Fast'))
})

it('leads to the map of a chat that has an answer', () => {
  open('c1').unmount()
  expect(screen.queryByRole('link')).toBeNull()
  open('c1', true)
  expect(screen.getByRole('link', { name: 'Research map of this chat' })).toHaveAttribute('href', '/chats/c1/map')
})
