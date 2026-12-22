import { beforeEach, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import { http, HttpResponse } from 'msw'
import { clearSession, useAuth } from '../../lib/auth/authStore'
import type { MapOverview, ResearchMap } from '../../lib/types'
import { server } from '../../test/server'
import { useDraft } from '../runs/draftStore'
import { SIZE, buildGraph } from './graph'
import { MapPage } from './MapPage'

const question = (n: number, pageIds: number[]): ResearchMap['questions'][number] => ({
  run_id: `r${n}`,
  chat_id: 'c1',
  question: `Question ${n}?`,
  status: 'completed',
  created_at: '2026-01-02T10:00:00Z',
  summary: `Summary ${n}.`,
  page_ids: pageIds,
  topic_ids: ['t1'],
  claims: [{ text: `Claim ${n}.`, page_ids: pageIds }],
  gaps: [],
})
const map: ResearchMap = {
  chat_title: 'My chat',
  chat_archived: false,
  questions: [question(2, [7, 8]), question(1, [7])],
  articles: [
    { page_id: 7, title: 'Mars', url: 'https://en.wikipedia.org/wiki/Mars' },
    { page_id: 8, title: 'Orbit', url: 'https://en.wikipedia.org/wiki/Orbit' },
  ],
  topics: [{ id: 't1', label: 'Planets' }],
  relations: [],
  groups: [],
  total_questions: 2,
}

const overview: MapOverview = { status: 'none', outdated: false }
const written: MapOverview = {
  ...overview,
  status: 'ready',
  content: { findings: [{ text: 'Mars is small.', run_ids: ['r1'] }], connections: [], gaps: [], next_questions: [{ text: 'Is there water?', run_ids: ['r1'] }] },
}
const related: ResearchMap = { ...map, topics: [], relations: [{ run_ids: ['r1', 'r2'], score: 0.82 }], groups: [{ label: 'Planets', run_ids: ['r1', 'r2'] }] }

const open = (body: ResearchMap | null, path = '/chats/c1/map', saved = overview) => {
  server.use(http.get('/v1/map/overview', () => HttpResponse.json(saved)))
  server.use(http.get('/v1/map', () => (body ? HttpResponse.json(body) : HttpResponse.json({ error: { code: 'not_found', message: 'x' } }, { status: 404 }))))
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/chats/:chatId/map" element={<MapPage />} />
          <Route path="/map" element={<MapPage />} />
          <Route path="/chats/:chatId" element={<p>The chat</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener() {}, removeEventListener() {} }))
  clearSession(false)
  useAuth.setState({ status: 'authed', accessToken: 't', expiresAt: Date.now() + 600_000, user: null })
})

it('shows the details of a selected node and jumps between nodes', async () => {
  const user = userEvent.setup()
  open(map)
  await user.click(await screen.findByRole('button', { name: 'article: Mars' }))
  const details = screen.getByRole('region', { name: 'Details' })
  expect(within(details).getByRole('link', { name: 'Open on Wikipedia' })).toHaveAttribute('href', 'https://en.wikipedia.org/wiki/Mars')

  await user.click(within(details).getByRole('button', { name: /Question 2\?/ }))
  expect(within(details).getByText('Summary 2.')).toBeInTheDocument()
  expect(within(details).getByText('Claim 2.')).toBeInTheDocument()
  expect(within(details).getByRole('link', { name: 'Open answer' })).toHaveAttribute('href', '/chats/c1?run=r2')
  expect(screen.getByRole('button', { name: 'question: Question 2?' })).toHaveFocus()

  await user.click(within(details).getByRole('button', { name: 'Close details' }))
  expect(within(details).getByRole('heading', { name: 'Your research in numbers' })).toBeInTheDocument()
})

it('has one tab stop and moves between nodes with the arrow keys', async () => {
  const user = userEvent.setup()
  open(map)
  const nodes = await screen.findAllByRole('button', { name: /^(question|article|topic): / })
  expect(nodes.filter((n) => n.tabIndex === 0)).toHaveLength(1)
  nodes[0].focus()
  await user.keyboard('{ArrowRight}{ArrowLeft}{ArrowDown}{ArrowUp}')
  expect(nodes).toContain(document.activeElement)
  expect(nodes.filter((n) => n.tabIndex === 0)).toEqual([document.activeElement])
})

it('offers the same data as a list and says when older questions are left out', async () => {
  const user = userEvent.setup()
  open({ ...map, chat_title: null, total_questions: 80 }, '/map')
  expect(await screen.findByText('Showing the latest 2 of 80 answered questions.')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'List' }))
  expect(screen.getAllByRole('link', { name: 'Question 1?' })[0]).toHaveAttribute('href', '/chats/c1?run=r1')
  expect(screen.getByRole('link', { name: 'Orbit' })).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: 'Planets' })).toBeInTheDocument()
})

it('explains an empty map and a chat that does not exist', async () => {
  open({ ...map, questions: [], articles: [], topics: [], total_questions: 0 })
  expect(await screen.findByText(/no answered question yet/)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Back to the chat' })).toHaveAttribute('href', '/chats/c1')
})

it('says when the chat is not found', async () => {
  open(null)
  expect(await screen.findByRole('alert')).toHaveTextContent('This chat doesn’t exist or was removed.')
})

it('places the nodes without overlapping labels', () => {
  const questions = Array.from({ length: 15 }, (_, i) => question(i, [i, i + 1]))
  const articles = Array.from({ length: 16 }, (_, i) => ({ page_id: i, title: `Article ${i}`, url: '' }))
  const { nodes } = buildGraph({ ...map, questions, articles })
  for (const a of nodes)
    for (const b of nodes.slice(nodes.indexOf(a) + 1)) {
      const apart =
        Math.abs(a.x - b.x) >= (SIZE[a.kind].width + SIZE[b.kind].width) / 2 || Math.abs(a.y - b.y) >= (SIZE[a.kind].height + SIZE[b.kind].height) / 2
      expect(apart, `${a.label} and ${b.label}`).toBe(true)
    }
})

it('lights up the neighbours of the node under the pointer or the focus and shows a card', async () => {
  const user = userEvent.setup()
  open(map)
  const orbit = await screen.findByRole('button', { name: 'article: Orbit' })
  await user.hover(orbit)
  expect(document.querySelector('.map-preview')).toHaveTextContent('Question 2?')
  expect(screen.getByRole('button', { name: 'question: Question 2?' })).toHaveClass('lit')
  expect(screen.getByRole('button', { name: 'question: Question 1?' })).not.toHaveClass('lit')
  await user.unhover(orbit)
  expect(document.querySelector('.map-preview, .lit')).toBeNull()
})

it('draws related questions with their score until they are switched off', async () => {
  const user = userEvent.setup()
  open(related)
  await user.click(await screen.findByRole('button', { name: 'question: Question 1?' }))
  const details = screen.getByRole('region', { name: 'Details' })
  expect(within(details).getByText('Related in content, 82%')).toBeInTheDocument()
  expect(document.querySelector('svg [data-kind="related"]')).toHaveTextContent('82%')
  await user.click(screen.getByRole('button', { name: 'Related in content', pressed: true }))
  expect(document.querySelector('svg [data-kind="related"]')).toBeNull()
})

it('selects what a number counts and finds nodes by their text', async () => {
  const user = userEvent.setup()
  open(related)
  const details = await screen.findByRole('region', { name: 'Details' })
  await user.click(within(details).getByRole('button', { name: /1 article supports several questions/ }))
  expect(within(details).getByRole('button', { name: /Mars/ })).toBeInTheDocument()
  expect(within(details).queryByRole('button', { name: /Orbit/ })).toBeNull()

  await user.type(screen.getByRole('searchbox', { name: 'Find in the map' }), 'orb{Enter}')
  expect(within(details).getByRole('heading', { name: 'Orbit' })).toBeInTheDocument()
})

it('puts a question about an article into the prompt bar of the chat', async () => {
  const user = userEvent.setup()
  open(map)
  await user.click(await screen.findByRole('button', { name: 'article: Mars' }))
  await user.click(screen.getByRole('button', { name: 'Ask about this' }))
  expect(screen.getByText('The chat')).toBeInTheDocument()
  expect(useDraft.getState().draft?.text).toContain('Mars')
})

it('writes an overview on request and links it to its questions', async () => {
  const user = userEvent.setup()
  open(map)
  server.use(http.post('/v1/map/overview', () => HttpResponse.json(written)))
  await user.click(await screen.findByRole('button', { name: 'Write an overview' }))
  expect(await screen.findByText('Mars is small.')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Question 1: Question 1?' }))
  expect(screen.getByText('Summary 1.')).toBeInTheDocument()
})

it.each<[string, MapOverview, string]>([
  ['being written', { ...overview, status: 'writing' }, 'Reading your answers and writing…'],
  ['outdated', { ...written, outdated: true }, 'You have newer answers than this overview.'],
  ['failed', { ...overview, status: 'failed', error: 'failed' }, 'The overview could not be written.'],
  ['stopped by the budget', { ...overview, status: 'failed', error: 'spend_capped' }, 'The daily budget of this site is used up. It starts again at 00:00 UTC.'],
])('says when the overview is %s', async (_, saved, text) => {
  open(map, '/map', saved)
  expect(await screen.findByText(text)).toBeInTheDocument()
})

it('asks for more research before an overview', async () => {
  open({ ...map, questions: [question(1, [7])], total_questions: 1 })
  expect(await screen.findByText('It needs at least two answered questions.')).toBeInTheDocument()
})
