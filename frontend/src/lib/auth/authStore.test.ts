import { http, HttpResponse } from 'msw'
import { expect, it, vi } from 'vitest'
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

it('waits for a server that is restarting instead of signing the user out', async () => {
  useAuth.setState({ status: 'booting', accessToken: null, expiresAt: 0, user: null })
  let calls = 0
  server.use(
    http.post('/v1/auth/refresh', () => {
      calls += 1
      if (calls === 1) return HttpResponse.error()
      return HttpResponse.json({ access_token: 'renewed', expires_in: 600, user: {} })
    }),
  )
  const started = boot()
  await vi.waitFor(() => expect(calls).toBe(1))
  expect(useAuth.getState().status).toBe('booting')
  await started
  expect(useAuth.getState()).toMatchObject({ status: 'authed', accessToken: 'renewed' })
})
