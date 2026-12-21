import { useState } from 'react'
import { Link, NavLink, Outlet, useNavigate } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { usePublicConfig } from '../features/auth/Turnstile'
import { get, patch, post } from '../lib/api/client'
import { logout, useAuth } from '../lib/auth/authStore'
import { useToasts } from '../lib/notifications/coordinator'
import type { ChatSummary, Me } from '../lib/types'
import { CommandPalette } from '../features/palette/CommandPalette'
import { UserStream } from './UserStream'
import { useOnline } from './hooks'

function Sidebar() {
  const qc = useQueryClient()
  const nav = useNavigate()
  const { data } = useQuery({
    queryKey: ['chats'],
    queryFn: () => get<{ items: ChatSummary[] }>('/v1/chats?limit=100'),
  })
  const [editing, setEditing] = useState<string | null>(null)
  const upd = useMutation({
    mutationFn: ({ id, body }: { id: string; body: object }) => patch(`/v1/chats/${id}`, body),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['chats'] }),
  })
  const chats = (data?.items ?? []).filter((c) => c.status === 'active')
  return (
    <aside className="sidebar" aria-label="Chats">
      <Link to="/" className="btn primary" style={{ justifyContent: 'center', textDecoration: 'none' }}>New chat</Link>
      <nav aria-label="Chat list">
        {chats.map((c) =>
          editing === c.id ? (
            <input
              key={c.id}
              className="input"
              aria-label="Chat title"
              autoFocus
              defaultValue={c.title}
              onBlur={() => setEditing(null)}
              onKeyDown={(e) => {
                if (e.key === 'Escape') setEditing(null)
                if (e.key === 'Enter') {
                  upd.mutate({ id: c.id, body: { title: e.currentTarget.value.trim() || c.title } })
                  setEditing(null)
                }
              }}
            />
          ) : (
            <div key={c.id} style={{ display: 'flex', alignItems: 'center' }}>
              <NavLink to={`/chats/${c.id}`} className="chat-link" style={{ flex: 1, minWidth: 0 }}>
                <span>{c.title}</span>
                {c.active_run_count > 0 && <span className="pill" aria-label="running">●</span>}
              </NavLink>
              <button className="btn ghost" aria-label={`Rename ${c.title}`} title="Rename" onClick={() => setEditing(c.id)}>✎</button>
              <button
                className="btn ghost"
                aria-label={`Archive ${c.title}`}
                title="Archive"
                onClick={() => { upd.mutate({ id: c.id, body: { status: 'archived' } }); nav('/') }}
              >
                ▣
              </button>
            </div>
          ),
        )}
      </nav>
      <Link to="/settings" className="btn ghost" style={{ textDecoration: 'none' }}>Settings</Link>
    </aside>
  )
}

function Banners() {
  const user = useAuth((s) => s.user)
  const online = useOnline()
  const { data: me } = useQuery({ queryKey: ['me'], queryFn: () => get<Me>('/v1/me') })
  const [sent, setSent] = useState(false)
  const { email_verification } = usePublicConfig()
  return (
    <>
      {email_verification && user && !user.email_verified && (
        <div className="banner" role="status">
          Verify your email to start research.
          <button className="btn" disabled={sent} onClick={() => void post('/v1/auth/verify/resend').then(() => setSent(true))}>
            {sent ? 'Sent' : 'Resend link'}
          </button>
        </div>
      )}
      {me?.service.spend_capped && (
        <div className="banner" role="status">Research is paused until the daily budget resets{me.service.resumes_at ? ` (${new Date(me.service.resumes_at).toUTCString()})` : ''}.</div>
      )}
      {!online && <div className="banner" role="status">You are offline. Reconnecting when the network returns.</div>}
    </>
  )
}

function Toasts() {
  const { toasts, dismiss } = useToasts()
  return (
    <div className="toasts" role="status" aria-live="polite">
      {toasts.map((t) => (
        <div key={t.id} className="toast">
          <span>{t.text}</span>
          {t.href && <Link className="btn" to={t.href} onClick={() => dismiss(t.id)}>{t.action}</Link>}
          <button className="btn ghost" aria-label="Dismiss" onClick={() => dismiss(t.id)}>✕</button>
        </div>
      ))}
    </div>
  )
}

export function AppShell() {
  return (
    <div className="shell">
      <a className="skip" href="#main">Skip to content</a>
      <Sidebar />
      <main id="main" className="main">
        <Banners />
        <Outlet />
      </main>
      <Toasts />
      <CommandPalette onSignOut={() => void logout()} />
      <UserStream />
    </div>
  )
}
