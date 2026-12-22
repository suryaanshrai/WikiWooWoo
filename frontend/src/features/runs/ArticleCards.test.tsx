import { expect, it } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/server'
import { useAuth } from '../../lib/auth/authStore'
import { ArticleCards } from './ArticleCards'

const article = (page_id: number, title: string, ...relations: string[]) =>
  ({ page_id, title, url: `https://en.wikipedia.org/wiki/${title}`, relations })

it('shows each article of the chat once on hover, with how it was used', async () => {
  useAuth.setState({ status: 'authed', accessToken: 't', expiresAt: Date.now() + 600_000, user: null })
  server.use(
    http.get('/v1/runs/r1', () => HttpResponse.json({ articles: [article(1, 'Honeycomb', 'added', 'cited'), article(2, 'Beeswax', 'added', 'retrieved'), article(3, 'Bee', 'failed')] })),
    http.get('/v1/runs/r2', () => HttpResponse.json({ articles: [article(1, 'Honeycomb', 'reused'), article(4, 'Wasp', 'skipped')] })),
  )
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ArticleCards runIds={['r1', 'r2']} />
    </QueryClientProvider>,
  )
  const button = await screen.findByRole('button', { name: '3 articles in this chat' })
  const u = userEvent.setup()
  await u.hover(button)
  const cards = within(screen.getByRole('dialog', { name: 'Articles in this chat' }))
  expect(cards.getAllByText(/Cited|Read|Could/).map((n) => n.parentElement!.textContent)).toEqual([
    'HoneycombCited', 'BeeswaxRead, not cited', 'BeeCould not be read',
  ])
  await u.keyboard('{Escape}')
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('shows the articles of one question on its own button, also those read for an earlier question', async () => {
  server.use(http.get('/v1/runs/r2', () => HttpResponse.json({ articles: [article(1, 'Honeycomb', 'reused', 'cited'), article(5, 'Wasp', 'retrieved')] })))
  render(<QueryClientProvider client={new QueryClient()}><ArticleCards runIds={['r2']}>Articles 0 of 3</ArticleCards></QueryClientProvider>)
  await userEvent.click(await screen.findByRole('button', { name: 'Articles 0 of 3' }))
  expect(screen.getByRole('dialog', { name: 'Articles of this question' })).toHaveTextContent('HoneycombCited, already savedWaspRead, not cited, already saved')
})
