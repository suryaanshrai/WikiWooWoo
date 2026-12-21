import { useCallback, useEffect, useId, useState, type FormEvent, type ReactNode } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { api, post, ApiError } from '../../lib/api/client'
import { setSession } from '../../lib/auth/authStore'
import { Icon, Wordmark } from '../../app/Icon'
import { Turnstile, loadConfig, useSiteKey } from './Turnstile'

/** The signature in miniature: a claim, the thread, and the sentence that proves it. Decoration only. */
const Specimen = () => (
  <div className="specimen" aria-hidden="true">
    <p className="specimen-claim"><span>A year on Mercury lasts about 88 Earth days.</span></p>
    <svg width="360" height="120" viewBox="0 0 360 120">
      <circle cx="12" cy="8" r="6" />
      <path className="draw" pathLength="1" d="M 12 8 C 12 96 290 24 290 120" />
    </svg>
    <div className="specimen-source">
      <strong>Mercury (planet)</strong>
      <p>It takes 87.969 Earth days to complete an orbit.</p>
    </div>
  </div>
)

function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="auth">
      <div className="auth-field">
        <Wordmark />
        <Specimen />
      </div>
      <main className="auth-main">
        <div className="auth-form">
          <h1>{title}</h1>
          {children}
        </div>
      </main>
    </div>
  )
}

function Field({ label, type, ...p }: { label: string } & React.InputHTMLAttributes<HTMLInputElement>) {
  const id = useId()
  const [show, setShow] = useState(false)
  const secret = type === 'password'
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <span className="input-wrap">
        <input id={id} className="input" type={secret && show ? 'text' : type} {...p} />
        {secret && (
          <button type="button" className="icon-btn" aria-label="Show characters" aria-pressed={show} onClick={() => setShow((v) => !v)}>
            <Icon name={show ? 'eyeoff' : 'eye'} />
          </button>
        )}
      </span>
    </div>
  )
}

async function signIn(email: string, password: string) {
  const r = await post<{ access_token: string; expires_in: number; user: never }>('/v1/auth/login', { email, password })
  setSession(r.access_token, r.expires_in, r.user)
}

function useSubmit(fn: () => Promise<void>) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError('')
    setBusy(true)
    try {
      await fn()
    } catch (err) {
      const a = err as ApiError
      setError(a.retryAfter ? `${a.message} Try again in ${a.retryAfter}s.` : (a.message ?? 'Something went wrong'))
    } finally {
      setBusy(false)
    }
  }
  return { error, busy, submit }
}

const Err = ({ text }: { text: string }) => (text ? <p role="alert" className="err">{text}</p> : null)

export function Login() {
  const nav = useNavigate()
  const [sp] = useSearchParams()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const { error, busy, submit } = useSubmit(async () => {
    await signIn(email, password)
    const next = sp.get('next')
    nav(next && next.startsWith('/') && !next.startsWith('//') ? next : '/', { replace: true })
  })
  return (
    <Card title="Sign in">
      <form className="stack" onSubmit={submit}>
        <Field label="Email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <Field label="Password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
        <Err text={error} />
        <button className="btn primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
      </form>
      <p className="auth-links"><Link to="/forgot-password">Forgot password?</Link><Link to="/register">Create account</Link></p>
    </Card>
  )
}

export function Register() {
  const nav = useNavigate()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [token, setToken] = useState<string>()
  const [sent, setSent] = useState(false)
  const onToken = useCallback((t: string | undefined) => setToken(t), [])
  const siteKey = useSiteKey()
  const { error, busy, submit } = useSubmit(async () => {
    await post('/v1/auth/register', { email, password, display_name: name || undefined, turnstile_token: token })
    if ((await loadConfig()).email_verification) return setSent(true)
    await signIn(email, password)
    nav('/', { replace: true })
  })
  if (sent)
    return (
      <Card title="Check your email">
        <p>We sent a verification link to {email}. Open it to finish signing up.</p>
      </Card>
    )
  return (
    <Card title="Create account">
      <form className="stack" onSubmit={submit}>
        <Field label="Name (optional)" autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} />
        <Field label="Email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <Field label="Password (10+ characters)" type="password" autoComplete="new-password" minLength={10} required value={password} onChange={(e) => setPassword(e.target.value)} />
        <Turnstile onToken={onToken} />
        <Err text={error} />
        <button className="btn primary" disabled={busy || (!!siteKey && !token)}>{busy ? 'Creating account…' : 'Create account'}</button>
      </form>
      <p className="auth-links"><span>Already registered? <Link to="/login">Sign in</Link></span></p>
    </Card>
  )
}

/** Reads ?token= once and scrubs it from the URL/history. */
function useScrubbedToken(): string {
  const [token] = useState(() => {
    const p = new URLSearchParams(window.location.search.slice(1) || window.location.hash.slice(1))
    return p.get('token') ?? ''
  })
  useEffect(() => {
    window.history.replaceState({}, '', window.location.pathname)
  }, [])
  return token
}

export function Verify() {
  const nav = useNavigate()
  const token = useScrubbedToken()
  const [state, setState] = useState<'working' | 'error'>('working')
  const [msg, setMsg] = useState('')
  useEffect(() => {
    if (!token) return void (setState('error'), setMsg('This verification link is missing its token.'))
    let live = true
    post<{ access_token: string; expires_in: number; user: never }>('/v1/auth/verify', { token })
      .then((r) => {
        if (!live) return
        setSession(r.access_token, r.expires_in, r.user)
        nav('/', { replace: true })
      })
      .catch((e: ApiError) => live && (setState('error'), setMsg(e.message)))
    return () => {
      live = false
    }
  }, [token, nav])
  return (
    <Card title="Verify email">
      {state === 'working' ? <p role="status">Verifying…</p> : <><p role="alert" className="err">{msg}</p><Link to="/login">Back to sign in</Link></>}
    </Card>
  )
}

export function Forgot() {
  const [email, setEmail] = useState('')
  const [token, setToken] = useState<string>()
  const [sent, setSent] = useState(false)
  const onToken = useCallback((t: string | undefined) => setToken(t), [])
  const siteKey = useSiteKey()
  const { error, busy, submit } = useSubmit(async () => {
    await post('/v1/auth/password-reset/request', { email, turnstile_token: token })
    setSent(true)
  })
  return (
    <Card title="Reset password">
      {sent ? (
        <p role="status">If that address has an account, a reset link is on its way.</p>
      ) : (
        <form className="stack" onSubmit={submit}>
          <Field label="Email" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          <Turnstile onToken={onToken} />
          <Err text={error} />
          <button className="btn primary" disabled={busy || (!!siteKey && !token)}>{busy ? 'Sending…' : 'Send reset link'}</button>
        </form>
      )}
      <p className="auth-links"><Link to="/login">Back to sign in</Link></p>
    </Card>
  )
}

export function ResetPassword() {
  const nav = useNavigate()
  const token = useScrubbedToken()
  const [pw, setPw] = useState('')
  const { error, busy, submit } = useSubmit(async () => {
    await api('POST', '/v1/auth/password-reset/confirm', { token, new_password: pw })
    nav('/login', { replace: true })
  })
  return (
    <Card title="Choose a new password">
      <form className="stack" onSubmit={submit}>
        <Field label="New password (10+ characters)" type="password" autoComplete="new-password" minLength={10} required value={pw} onChange={(e) => setPw(e.target.value)} />
        <Err text={error} />
        <button className="btn primary" disabled={busy || !token}>{busy ? 'Saving…' : 'Set password'}</button>
      </form>
    </Card>
  )
}
