import { useEffect, useRef, useState } from 'react'

const ENV_KEY = (import.meta.env.VITE_TURNSTILE_SITE_KEY as string | undefined) ?? ''
let keyPromise: Promise<string> | undefined

/** Site key from GET /v1/config, falling back to the build-time VITE_TURNSTILE_SITE_KEY. */
function loadSiteKey(): Promise<string> {
  keyPromise ??= fetch('/v1/config')
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error('config'))))
    .then((c: { turnstile_site_key?: string }) => c.turnstile_site_key ?? '')
    .catch(() => ENV_KEY)
  return keyPromise
}

export function useSiteKey(): string {
  const [key, setKey] = useState(ENV_KEY)
  useEffect(() => {
    let live = true
    void loadSiteKey().then((k) => live && setKey(k))
    return () => {
      live = false
    }
  }, [])
  return key
}

declare global {
  interface Window {
    turnstile?: { render: (el: HTMLElement, o: Record<string, unknown>) => string; remove: (id: string) => void }
  }
}

function loadScript(): Promise<void> {
  if (window.turnstile) return Promise.resolve()
  return new Promise((res, rej) => {
    const s = document.createElement('script')
    s.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit'
    s.async = true
    s.onload = () => res()
    s.onerror = () => rej(new Error('turnstile load failed'))
    document.head.appendChild(s)
  })
}

/** Cloudflare Turnstile widget. Renders nothing when no site key is configured (backend captcha kill switch). */
export function Turnstile({ onToken }: { onToken: (t: string | undefined) => void }) {
  const ref = useRef<HTMLDivElement>(null)
  const SITE_KEY = useSiteKey()
  useEffect(() => {
    if (!SITE_KEY || !ref.current) return
    let id: string | undefined
    let dead = false
    void loadScript().then(() => {
      if (dead || !ref.current || !window.turnstile) return
      id = window.turnstile.render(ref.current, {
        sitekey: SITE_KEY,
        callback: (t: string) => onToken(t),
        'expired-callback': () => onToken(undefined),
        'error-callback': () => onToken(undefined),
      })
    })
    return () => {
      dead = true
      if (id) window.turnstile?.remove(id)
    }
  }, [onToken, SITE_KEY])
  return SITE_KEY ? <div ref={ref} aria-label="Human verification" /> : null
}
