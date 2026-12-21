import { http, HttpResponse } from 'msw'
import { expect, it } from 'vitest'
import { server } from '../../test/server'
import type { User } from '../types'
import { boot, setSession, useAuth } from './authStore'

it('keeps a sign-in that happens while the page-load refresh is still running', async () => {
  useAuth.setState({ status: 'booting', accessToken: null, expiresAt: 0, user: null })
  server.use(
    http.post('/v1/auth/refresh', () => {
      setSession('new-token', 600, {} as User, false) // the mailed link signs the user in first
      return HttpResponse.json({ error: { code: 'unauthorized', message: 'No session.' } }, { status: 401 })
    }),
  )
  await boot()
  expect(useAuth.getState()).toMatchObject({ status: 'authed', accessToken: 'new-token' })
})
