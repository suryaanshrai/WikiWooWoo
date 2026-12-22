import { create } from 'zustand'
import type { User } from '../types'
import { toApiError } from '../api/errors'

interface AuthState {
  status: 'booting' | 'authed' | 'anon'
  accessToken: string | null
  expiresAt: number // epoch ms
  user: User | null
}

export const useAuth = create<AuthState>(() => ({
  status: 'booting',
  accessToken: null,
  expiresAt: 0,
  user: null,
}))

const bc = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('wk-auth') : null
let timer: ReturnType<typeof setTimeout> | undefined

function schedule() {
  clearTimeout(timer)
  const { expiresAt, status } = useAuth.getState()
  if (status !== 'authed') return
  // Proactive refresh 90s before expiry.
  timer = setTimeout(() => void ensureFreshToken(true).catch(() => {}), Math.max(1000, expiresAt - Date.now() - 90_000))
}

export function setSession(accessToken: string, expiresIn: number, user: User, broadcast = true) {
  const expiresAt = Date.now() + expiresIn * 1000
  useAuth.setState({ status: 'authed', accessToken, expiresAt, user })
  schedule()
  if (broadcast) bc?.postMessage({ type: 'token_refreshed', accessToken, expiresAt, user })
}

export function clearSession(broadcast = true) {
  clearTimeout(timer)
  useAuth.setState({ status: 'anon', accessToken: null, expiresAt: 0, user: null })
  if (broadcast) bc?.postMessage({ type: 'signed_out' })
}

bc?.addEventListener('message', (e) => {
  const m = e.data
  if (m?.type === 'token_refreshed') {
    useAuth.setState({ status: 'authed', accessToken: m.accessToken, expiresAt: m.expiresAt, user: m.user })
    schedule()
  } else if (m?.type === 'signed_out') clearSession(false)
})

const withLock = <T>(fn: () => Promise<T>): Promise<T> =>
  typeof navigator !== 'undefined' && navigator.locks
    ? (navigator.locks.request('wk-auth-refresh', fn) as Promise<T>)
    : fn()

let inflight: Promise<void> | null = null

/** Refresh the access token. Single-flight per tab, serialized across tabs via Web Locks. */
export function ensureFreshToken(force = false): Promise<void> {
  const s = useAuth.getState()
  if (!force && s.status === 'authed' && s.expiresAt - Date.now() > 120_000) return Promise.resolve()
  inflight ??= withLock(async () => {
    // Another tab may have refreshed while we waited for the lock.
    const cur = useAuth.getState()
    if (cur.status === 'authed' && cur.expiresAt - Date.now() > 120_000 && cur.accessToken !== s.accessToken) return
    const res = await fetch('/v1/auth/refresh', { method: 'POST', headers: { 'X-WK-CSRF': '1' }, credentials: 'same-origin' })
    if (!res.ok) {
      const err = await toApiError(res)
      // The user signed in while this request was running: its answer is about the old session.
      if (useAuth.getState().accessToken !== cur.accessToken) return
      if (res.status === 401 || res.status === 403) clearSession()
      throw err
    }
    const j = await res.json()
    setSession(j.access_token, j.expires_in, j.user)
  }).finally(() => {
    inflight = null
  })
  return inflight
}

export async function boot() {
  // Only the server can say that a session is over. While it does not answer, keep asking.
  for (let wait = 500; useAuth.getState().status === 'booting'; wait = Math.min(wait * 2, 4000)) {
    try {
      await ensureFreshToken(true)
    } catch {
      if (useAuth.getState().status === 'booting') await new Promise((resolve) => setTimeout(resolve, wait))
    }
  }
}

export async function logout(all = false) {
  try {
    await fetch('/v1/auth/logout', {
      method: 'POST',
      headers: { 'X-WK-CSRF': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify({ all_sessions: all }),
    })
  } finally {
    clearSession()
  }
}
