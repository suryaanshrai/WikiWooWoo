import { beforeEach, describe, expect, it } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/server'
import { clearSession, useAuth } from '../auth/authStore'
import { api, ApiError } from './client'

beforeEach(() => {
  clearSession(false)
  useAuth.setState({ status: 'authed', accessToken: 'old', expiresAt: Date.now() + 600_000, user: null })
})

describe('api client', () => {
  it('refreshes once on 401 and retries the request with the new token', async () => {
    let refreshes = 0
    server.use(
      http.post('/v1/auth/refresh', ({ request }) => {
        refreshes++
        expect(request.headers.get('x-wk-csrf')).toBe('1')
        return HttpResponse.json({ access_token: 'new', expires_in: 600, user: { id: 'u' } })
      }),
      http.get('/v1/me', ({ request }) =>
        request.headers.get('authorization') === 'Bearer new'
          ? HttpResponse.json({ ok: true })
          : HttpResponse.json({ error: { code: 'token_expired', message: 'expired' } }, { status: 401 }),
      ),
    )
    expect(await api('GET', '/v1/me')).toEqual({ ok: true })
    expect(refreshes).toBe(1)
    expect(useAuth.getState().accessToken).toBe('new')
  })

  it('signs out when refresh itself fails', async () => {
    server.use(
      http.post('/v1/auth/refresh', () => HttpResponse.json({ error: { code: 'token_expired', message: 'gone' } }, { status: 401 })),
      http.get('/v1/me', () => HttpResponse.json({ error: { code: 'token_expired', message: 'x' } }, { status: 401 })),
    )
    await expect(api('GET', '/v1/me')).rejects.toBeInstanceOf(ApiError)
    expect(useAuth.getState().status).toBe('anon')
  })

  it('maps error envelope and Retry-After', async () => {
    server.use(http.post('/v1/runs', () => HttpResponse.json({ error: { code: 'rate_limited', message: 'slow down' } }, { status: 429, headers: { 'Retry-After': '12' } })))
    await expect(api('POST', '/v1/runs', {})).rejects.toMatchObject({ status: 429, code: 'rate_limited', retryAfter: 12 })
  })
})
