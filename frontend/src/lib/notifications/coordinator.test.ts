import { describe, expect, it } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/server'
import { clearSession, useAuth } from '../auth/authStore'
import { handleNotification, useToasts } from './coordinator'

const n = { id: 'n1', title: 'Research finished', body: 'q', targetPath: '/chats/c?run=r' }

describe('notification coordinator', () => {
  it('ACKs a notification once even when several tabs/streams deliver it, and toasts once', async () => {
    clearSession(false)
    useAuth.setState({ status: 'authed', accessToken: 't', expiresAt: Date.now() + 600_000, user: null })
    let acks = 0
    server.use(http.post('/v1/notifications/n1/ack', () => (acks++, HttpResponse.json({ id: 'n1', status: 'delivered_browser' }))))
    await Promise.all([handleNotification(n), handleNotification(n), handleNotification(n)])
    await new Promise((r) => setTimeout(r, 100))
    expect(acks).toBe(1)
    expect(useToasts.getState().toasts.filter((t) => t.id === 'n1')).toHaveLength(1)
  })
  it('never ACKs clarification reminders', async () => {
    let acks = 0
    server.use(http.post('/v1/notifications/:id/ack', () => (acks++, HttpResponse.json({}))))
    await handleNotification({ ...n, id: 'r9', ack: false })
    await new Promise((r) => setTimeout(r, 50))
    expect(acks).toBe(0)
  })
})
