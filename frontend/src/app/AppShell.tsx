import { useEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { usePublicConfig } from '../features/auth/publicConfig'
import { get, patch, post } from '../lib/api/client'
import { logout, useAuth } from '../lib/auth/authStore'
import type { ChatSummary, Me } from '../lib/types'
import { CommandPalette } from '../features/palette/CommandPalette'
import { toggleTheme } from '../features/settings/theme'
import { Icon, Wordmark } from './Icon'
import { Toasts, toastError } from './Toasts'
import { UserStream } from './UserStream'
import { useMedia, useOnline } from './hooks'

const DAY = 86_400_000

function groupByDate(chats: ChatSummary[]) {
  const today = new Date().setHours(0, 0, 0, 0)
  const groups: [string, ChatSummary[]][] = [['Today', []], ['Previous 7 days', []], ['Older', []]]
  for (const c of chats) {
    const at = Date.parse(c.last_run_at ?? c.updated_at)
    groups[at >= today ? 0 : at >= today - 7 * DAY ? 1 : 2][1].push(c)
  }
  return groups.filter(([, list]) => list.length)
}

function ChatList() {
  const qc = useQueryClient()
  const nav = useNavigate()
  const { pathname } = useLocation()
  const path = useRef(pathname)
  path.current = pathname
  const { data } = useQuery({
    queryKey: ['chats'],
    queryFn: () => get<{ items: ChatSummary[] }>('/v1/chats?limit=100'),
  })
  const [editing, setEditing] = useState<string | null>(null)
  const upd = useMutation({
    mutationFn: ({ id, body }: { id: string; body: { title?: string; status?: 'archived' } }) => patch(`/v1/chats/${id}`, body),
    onSuccess: (_r, { id, body }) => {
      void qc.invalidateQueries({ queryKey: ['chats'] })
      void qc.invalidateQueries({ queryKey: ['chat', id] })
      if (body.status === 'archived' && path.current === `/chats/${id}`) nav('/')
    },
    onError: (e) => toastError('Couldn’t update the chat', e),
  })
  const chats = (data?.items ?? []).filter((c) => c.status === 'active')
  return (
    <nav className="chat-list" aria-label="Chat list">
      {groupByDate(chats).map(([label, list]) => (
        <section key={label}>
          <h2>{label}</h2>
          <ul>
            {list.map((c) => (
              <li key={c.id} className="chat-row">
                {editing === c.id ? (
                  <input
                    className="chat-edit"
                    aria-label="Chat title"
                    autoFocus
                    defaultValue={c.title}
                    onBlur={() => setEditing(null)}
                    onKeyDown={(e) => {
                      if (e.key === 'Escape') {
                        e.stopPropagation()
                        setEditing(null)
                      }
                      if (e.key === 'Enter') {
                        upd.mutate({ id: c.id, body: { title: e.currentTarget.value.trim() || c.title } })
                        setEditing(null)
                      }
                    }}
                  />
                ) : (
                  <>
                    <NavLink to={`/chats/${c.id}`} className="chat-link" title={c.title}>
                      <span className="chat-title">{c.title}</span>
                      {c.active_run_count > 0 && (
                        <>
                          <span className="running-dot" aria-hidden="true" />
                          <span className="sr-only">running</span>
                        </>
                      )}
                    </NavLink>
                    <span className="chat-actions">
                      <button className="icon-btn" aria-label={`Rename ${c.title}`} title="Rename" onClick={() => setEditing(c.id)}><Icon name="rename" size={16} /></button>
                      <button className="icon-btn" aria-label={`Archive ${c.title}`} title="Archive" onClick={() => upd.mutate({ id: c.id, body: { status: 'archived' } })}>
                        <Icon name="archive" size={16} />
                      </button>
                    </span>
                  </>
                )}
              </li>
            ))}
          </ul>
        </section>
      ))}
    </nav>
  )
}

function Banners() {
  const user = useAuth((s) => s.user)
  const online = useOnline()
  const { data: me } = useQuery({ queryKey: ['me'], queryFn: () => get<Me>('/v1/me') })
  const [sent, setSent] = useState(false)
  const { email_verification } = usePublicConfig()
  const resend = () =>
    post('/v1/auth/verify/resend').then(() => setSent(true)).catch((e) => toastError('Couldn’t resend the link', e))
  return (
    <>
      {email_verification && user && !user.email_verified && (
        <div className="banner" role="status">
          Verify your email to start research.
          <button className="btn" disabled={sent} onClick={() => void resend()}>{sent ? 'Sent' : 'Resend link'}</button>
        </div>
      )}
      {me?.service.spend_capped && (
        <div className="banner" role="status">Research is paused until the daily budget resets{me.service.resumes_at ? ` (${new Date(me.service.resumes_at).toUTCString()})` : ''}.</div>
      )}
      {!online && <div className="banner" role="status">You are offline. Reconnecting when the network returns.</div>}
    </>
  )
}

export function AppShell() {
  const mobile = useMedia('(max-width: 899px)')
  const [menu, setMenu] = useState(false)
  const open = mobile && menu
  const { key } = useLocation()
  const menuBtn = useRef<HTMLButtonElement>(null)
  const aside = useRef<HTMLElement>(null)
  const wasOpen = useRef(false)

  useEffect(() => setMenu(false), [key])
  useEffect(() => {
    if (!open) {
      if (wasOpen.current) menuBtn.current?.focus()
      wasOpen.current = false
      return
    }
    wasOpen.current = true
    aside.current?.querySelector<HTMLElement>('a')?.focus()
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setMenu(false)
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open])

  const openPalette = () => {
    const fire = () => window.dispatchEvent(new CustomEvent('wk:palette'))
    if (!open) return fire()
    setMenu(false)
    // after the drawer has handed focus back to the menu button, so the palette can return it there
    setTimeout(fire)
  }

  return (
    <div className="shell">
      <a className="skip" href="#main">Skip to content</a>
      {mobile && (
        <header className="topbar" inert={open}>
          <button ref={menuBtn} className="icon-btn" aria-label="Open menu" aria-expanded={open} onClick={() => setMenu(true)}><Icon name="menu" size={22} /></button>
          <Link to="/" className="home-link"><Wordmark /></Link>
        </header>
      )}
      {open && <div className="backdrop" onClick={() => setMenu(false)} />}
      <aside ref={aside} className={'sidebar' + (open ? ' open' : '')} aria-label="Chats">
        <div className="side-head">
          <Link to="/" className="home-link"><Wordmark /></Link>
          {mobile && <button className="icon-btn" aria-label="Close menu" onClick={() => setMenu(false)}><Icon name="close" /></button>}
        </div>
        <Link to="/" className="btn new-btn">New question</Link>
        <ChatList />
        <div className="side-foot">
          <Link to="/map" className="side-item"><Icon name="map" />Research map</Link>
          <button className="side-item" onClick={openPalette}><Icon name="search" />Search<kbd>Ctrl K</kbd></button>
          <button className="side-item" onClick={toggleTheme}><Icon name="theme" />Switch light or dark</button>
          <Link to="/settings" className="side-item"><Icon name="settings" />Settings</Link>
          <button className="side-item" onClick={() => void logout()}><Icon name="signout" />Sign out</button>
        </div>
      </aside>
      <main id="main" className="main" inert={open}>
        <Banners />
        <Outlet />
      </main>
      <Toasts />
      <CommandPalette onSignOut={() => void logout()} />
      <UserStream />
    </div>
  )
}
