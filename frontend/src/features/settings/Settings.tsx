import { useState, type FormEvent, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { del, get, patch, post } from '../../lib/api/client'
import { logout } from '../../lib/auth/authStore'
import type { Me, Mode, PersonalTokenItem } from '../../lib/types'
import { Icon } from '../../app/Icon'
import { chooseMode, useMode } from '../chats/mode'
import { applyTheme, useTheme, type Theme } from './theme'

const SCOPES = ['runs:write', 'runs:read', 'stream'] as const

function Section({ id, title, about, children }: { id: string; title: string; about: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id}>
      <div>
        <h2 id={id}>{title}</h2>
        <p className="muted">{about}</p>
      </div>
      <div className="controls">{children}</div>
    </section>
  )
}

function Tokens() {
  const qc = useQueryClient()
  const { data } = useQuery({ queryKey: ['tokens'], queryFn: () => get<{ items: PersonalTokenItem[] }>('/v1/tokens') })
  const [name, setName] = useState('')
  const [scopes, setScopes] = useState<string[]>(['runs:write', 'runs:read'])
  const [created, setCreated] = useState('')
  const [err, setErr] = useState('')
  const [copied, setCopied] = useState(false)
  const create = async (e: FormEvent) => {
    e.preventDefault()
    setErr('')
    try {
      const r = await post<{ token: string }>('/v1/tokens', { name, scopes, expires_in_days: 90 })
      setCreated(r.token)
      setCopied(false)
      setName('')
      void qc.invalidateQueries({ queryKey: ['tokens'] })
    } catch (e2) {
      setErr((e2 as Error).message)
    }
  }
  const revoke = useMutation({
    mutationFn: (id: string) => del(`/v1/tokens/${id}`),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['tokens'] }),
    onError: (e) => setErr(e.message),
  })
  return (
    <Section id="tok-h" title="API tokens" about="Use WikiWooWoo from your own scripts.">
      {data && !data.items.length && <p className="muted">No API tokens yet.</p>}
      {!!data?.items.length && (
        <div className="table-wrap" role="region" aria-label="Token list" tabIndex={0}>
          <table>
            <caption className="sr-only">Personal API tokens</caption>
            <thead><tr><th>Name</th><th>Scopes</th><th>Expires</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>
              {data.items.map((t) => (
                <tr key={t.id}>
                  <td>{t.name} <span className="mono muted">{t.prefix}…</span></td>
                  <td>{t.scopes.join(', ')}</td>
                  <td>{t.expires_at ? new Date(t.expires_at).toLocaleDateString() : 'never'}</td>
                  <td><button className="btn danger" aria-label={`Revoke ${t.name}`} onClick={() => revoke.mutate(t.id)}>Revoke</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <form className="stack" onSubmit={create}>
        <label className="field"><span>Token name</span><input className="input" required maxLength={64} value={name} onChange={(e) => setName(e.target.value)} /></label>
        <fieldset className="checks">
          <legend>Scopes</legend>
          {SCOPES.map((s) => (
            <label key={s} className="check">
              <input type="checkbox" checked={scopes.includes(s)} onChange={(e) => setScopes((x) => (e.target.checked ? [...x, s] : x.filter((y) => y !== s)))} /> {s}
            </label>
          ))}
        </fieldset>
        <button className="btn" disabled={!name || !scopes.length}>Create token</button>
      </form>
      {err && <p role="alert" className="err">{err}</p>}
      {created && (
        <div className="token">
          <p role="status">Copy your token now; it is shown only once: <code className="mono">{created}</code></p>
          <button type="button" className="btn" onClick={() => void navigator.clipboard.writeText(created).then(() => setCopied(true), () => setErr('Couldn’t copy. Select the token and copy it by hand.'))}>
            <Icon name="copy" size={16} />{copied ? 'Copied' : 'Copy'}
          </button>
        </div>
      )}
    </Section>
  )
}

function Notifications({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const [perm, setPerm] = useState(typeof Notification === 'undefined' ? 'unsupported' : Notification.permission)
  return (
    <Section id="notif-h" title="Notifications" about="How you hear that research has finished.">
      {perm === 'unsupported' && <p className="muted">Desktop alerts are not supported in this browser. You will still get in-app alerts and an email fallback.</p>}
      {perm === 'default' && (
        <button className="btn" onClick={() => void Notification.requestPermission().then(setPerm)}>Enable desktop notifications</button>
      )}
      {perm === 'denied' && <p>Blocked in browser. Allow notifications for this site in your browser's address bar. You will still receive in-app alerts and email fallback.</p>}
      {perm === 'granted' && (
        <>
          <label className="field">
            <span>Desktop alerts</span>
            <select className="input" value={value} onChange={(e) => onChange(e.target.value)}>
              <option value="background_only">Only while the tab is in the background</option>
              <option value="always">Always</option>
              <option value="off">Off</option>
            </select>
          </label>
          <button className="btn" onClick={() => new Notification('WikiWooWoo', { body: 'Test notification' })}>Send test notification</button>
        </>
      )}
    </Section>
  )
}

export function Settings() {
  const qc = useQueryClient()
  const theme = useTheme((s) => s.theme)
  const { data: me } = useQuery({ queryKey: ['me'], queryFn: () => get<Me>('/v1/me') })
  const [name, setName] = useState<string | null>(null)
  const [pw, setPw] = useState({ cur: '', next: '' })
  const [msg, setMsg] = useState({ text: '', bad: false })
  const save = useMutation({
    mutationFn: (body: object) => patch<Me>('/v1/me', body),
    onSuccess: (m) => qc.setQueryData(['me'], (old: Me | undefined) => (old ? { ...old, ...m } : m)),
  })
  const mode = useMode()
  const saveMode = useMutation({ mutationFn: chooseMode })
  const saveError = save.error ?? saveMode.error
  if (!me) return <div className="settings" aria-busy="true"><div className="skeleton title" /><div className="skeleton" /></div>
  const s = me.settings
  const setSetting = (k: string, v: unknown) => save.mutate({ settings: { [k]: v } })
  const changePassword = async (e: FormEvent) => {
    e.preventDefault()
    try {
      await post('/v1/me/password', { current_password: pw.cur, new_password: pw.next })
      setMsg({ text: 'Password changed.', bad: false })
      setPw({ cur: '', next: '' })
    } catch (e2) {
      setMsg({ text: (e2 as Error).message, bad: true })
    }
  }
  return (
    <div className="settings">
      <h1>Settings</h1>
      {saveError && <p role="alert" className="err">Couldn’t save: {saveError.message}</p>}
      <Section id="acc-h" title="Account" about={`${me.email}, ${me.quota.daily_runs_used} of ${me.quota.daily_runs_limit} runs used today`}>
        <label className="field">
          <span>Display name</span>
          <input className="input" value={name ?? me.display_name ?? ''} onChange={(e) => setName(e.target.value)} onBlur={() => name !== null && name !== (me.display_name ?? '') && save.mutate({ display_name: name })} />
        </label>
        <form className="stack" onSubmit={changePassword}>
          <label className="field"><span>Current password</span><input className="input" type="password" autoComplete="current-password" required value={pw.cur} onChange={(e) => setPw({ ...pw, cur: e.target.value })} /></label>
          <label className="field"><span>New password</span><input className="input" type="password" autoComplete="new-password" minLength={10} required value={pw.next} onChange={(e) => setPw({ ...pw, next: e.target.value })} /></label>
          <button className="btn">Change password</button>
          {msg.text && <p role={msg.bad ? 'alert' : 'status'} className={msg.bad ? 'err' : 'ok'}>{msg.text}</p>}
        </form>
        <div className="btn-row">
          <button className="btn" onClick={() => void logout(false)}>Sign out</button>
          <button className="btn danger" onClick={() => void logout(true)}>Sign out everywhere</button>
        </div>
      </Section>
      <Section id="pref-h" title="Preferences" about="How research starts and how the app looks.">
        <label className="field">
          <span>Research mode</span>
          <select className="input" value={mode} onChange={(e) => saveMode.mutate(e.target.value as Mode)}>
            <option value="fast">Fast</option><option value="detailed">Detailed</option>
          </select>
        </label>
        <label className="check"><input type="checkbox" checked={s.interactive_clarification} onChange={(e) => setSetting('interactive_clarification', e.target.checked)} /> Ask me to clarify ambiguous questions</label>
        <label className="field">
          <span>Theme</span>
          <select className="input" value={theme} onChange={(e) => { applyTheme(e.target.value as Theme); setSetting('theme', e.target.value) }}>
            <option value="system">System</option><option value="light">Light</option><option value="dark">Dark</option>
          </select>
        </label>
      </Section>
      <Notifications value={s.desktop_notifications} onChange={(v) => setSetting('desktop_notifications', v)} />
      <Tokens />
    </div>
  )
}
