import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { del, get, patch, post } from '../../lib/api/client'
import { logout } from '../../lib/auth/authStore'
import type { Me, PersonalTokenItem } from '../../lib/types'
import { applyTheme, type Theme } from './theme'

const SCOPES = ['runs:write', 'runs:read', 'stream'] as const

function Tokens() {
  const qc = useQueryClient()
  const { data } = useQuery({ queryKey: ['tokens'], queryFn: () => get<{ items: PersonalTokenItem[] }>('/v1/tokens') })
  const [name, setName] = useState('')
  const [scopes, setScopes] = useState<string[]>(['runs:write', 'runs:read'])
  const [created, setCreated] = useState('')
  const [err, setErr] = useState('')
  const create = async (e: FormEvent) => {
    e.preventDefault()
    setErr('')
    try {
      const r = await post<{ token: string }>('/v1/tokens', { name, scopes, expires_in_days: 90 })
      setCreated(r.token)
      setName('')
      void qc.invalidateQueries({ queryKey: ['tokens'] })
    } catch (e2) {
      setErr((e2 as Error).message)
    }
  }
  const revoke = useMutation({
    mutationFn: (id: string) => del(`/v1/tokens/${id}`),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['tokens'] }),
  })
  return (
    <section aria-labelledby="tok-h">
      <h2 id="tok-h">API tokens</h2>
      <table>
        <caption className="sr-only">Personal API tokens</caption>
        <thead><tr><th>Name</th><th>Scopes</th><th>Expires</th><th><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>
          {(data?.items ?? []).map((t) => (
            <tr key={t.id}>
              <td>{t.name} <span className="mono muted">{t.prefix}…</span></td>
              <td>{t.scopes.join(', ')}</td>
              <td>{t.expires_at ? new Date(t.expires_at).toLocaleDateString() : 'never'}</td>
              <td><button className="btn danger" aria-label={`Revoke ${t.name}`} onClick={() => revoke.mutate(t.id)}>Revoke</button></td>
            </tr>
          ))}
        </tbody>
      </table>
      <form onSubmit={create}>
        <label className="field"><span>Token name</span><input required maxLength={64} value={name} onChange={(e) => setName(e.target.value)} /></label>
        <fieldset style={{ border: 0, padding: 0, margin: '0 0 12px' }}>
          <legend>Scopes</legend>
          {SCOPES.map((s) => (
            <label key={s} style={{ marginRight: 12 }}>
              <input type="checkbox" checked={scopes.includes(s)} onChange={(e) => setScopes((x) => (e.target.checked ? [...x, s] : x.filter((y) => y !== s)))} /> {s}
            </label>
          ))}
        </fieldset>
        <button className="btn" disabled={!name || !scopes.length}>Create token</button>
      </form>
      {err && <p role="alert" className="err">{err}</p>}
      {created && <p role="status">Copy your token now; it is shown only once: <code className="mono">{created}</code></p>}
    </section>
  )
}

function Notifications({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const [perm, setPerm] = useState(typeof Notification === 'undefined' ? 'unsupported' : Notification.permission)
  return (
    <section aria-labelledby="notif-h">
      <h2 id="notif-h">Notifications</h2>
      {perm === 'unsupported' && <p className="muted">Desktop alerts are not supported in this browser. You will still get in-app alerts and an email fallback.</p>}
      {perm === 'default' && (
        <button className="btn" onClick={() => void Notification.requestPermission().then(setPerm)}>Enable desktop notifications</button>
      )}
      {perm === 'denied' && <p>Blocked in browser. Allow notifications for this site in your browser's address bar. You will still receive in-app alerts and email fallback.</p>}
      {perm === 'granted' && (
        <>
          <label className="field">
            <span>Desktop alerts</span>
            <select value={value} onChange={(e) => onChange(e.target.value)}>
              <option value="background_only">Only while the tab is in the background</option>
              <option value="always">Always</option>
              <option value="off">Off</option>
            </select>
          </label>
          <button className="btn" style={{ justifySelf: 'start' }} onClick={() => new Notification('WikiWooWoo', { body: 'Test notification' })}>Send test notification</button>
        </>
      )}
    </section>
  )
}

export function Settings() {
  const qc = useQueryClient()
  const { data: me } = useQuery({ queryKey: ['me'], queryFn: () => get<Me>('/v1/me') })
  const [name, setName] = useState<string | null>(null)
  const [pw, setPw] = useState({ cur: '', next: '' })
  const [msg, setMsg] = useState('')
  const save = useMutation({
    mutationFn: (body: object) => patch<Me>('/v1/me', body),
    onSuccess: (m) => qc.setQueryData(['me'], (old: Me | undefined) => (old ? { ...old, ...m } : m)),
  })
  if (!me) return <div className="settings"><div className="skeleton" /></div>
  const s = me.settings
  const setSetting = (k: string, v: unknown) => save.mutate({ settings: { [k]: v } })
  return (
    <div className="settings">
      <h1>Settings</h1>
      <section aria-labelledby="acc-h">
        <h2 id="acc-h">Account</h2>
        <p className="muted">{me.email} · {me.quota.daily_runs_used}/{me.quota.daily_runs_limit} runs today</p>
        <label className="field">
          <span>Display name</span>
          <input value={name ?? me.display_name ?? ''} onChange={(e) => setName(e.target.value)} onBlur={() => name !== null && save.mutate({ display_name: name })} />
        </label>
        <form onSubmit={async (e) => {
          e.preventDefault()
          try { await post('/v1/me/password', { current_password: pw.cur, new_password: pw.next }); setMsg('Password changed.'); setPw({ cur: '', next: '' }) }
          catch (e2) { setMsg((e2 as Error).message) }
        }}>
          <label className="field"><span>Current password</span><input type="password" autoComplete="current-password" required value={pw.cur} onChange={(e) => setPw({ ...pw, cur: e.target.value })} /></label>
          <label className="field"><span>New password</span><input type="password" autoComplete="new-password" minLength={10} required value={pw.next} onChange={(e) => setPw({ ...pw, next: e.target.value })} /></label>
          <button className="btn">Change password</button>
          {msg && <p role="status">{msg}</p>}
        </form>
        <div style={{ display: 'flex', gap: 8 }}>
          <button className="btn" onClick={() => void logout(false)}>Sign out</button>
          <button className="btn danger" onClick={() => void logout(true)}>Sign out everywhere</button>
        </div>
      </section>
      <section aria-labelledby="pref-h">
        <h2 id="pref-h">Preferences</h2>
        <label className="field">
          <span>Default mode</span>
          <select value={s.default_mode} onChange={(e) => setSetting('default_mode', e.target.value)}>
            <option value="fast">Fast</option><option value="detailed">Detailed</option>
          </select>
        </label>
        <label><input type="checkbox" checked={s.interactive_clarification} onChange={(e) => setSetting('interactive_clarification', e.target.checked)} /> Ask me to clarify ambiguous questions</label>
        <label className="field">
          <span>Theme</span>
          <select value={s.theme} onChange={(e) => { applyTheme(e.target.value as Theme); setSetting('theme', e.target.value) }}>
            <option value="system">System</option><option value="light">Light</option><option value="dark">Dark</option>
          </select>
        </label>
      </section>
      <Notifications value={s.desktop_notifications} onChange={(v) => setSetting('desktop_notifications', v)} />
      <Tokens />
    </div>
  )
}
