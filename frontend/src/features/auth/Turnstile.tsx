import { useEffect, useRef, useState } from 'react'

const ENV_KEY = (import.meta.env.VITE_TURNSTILE_SITE_KEY as string | undefined) ?? ''
interface PublicConfig { turnstile_site_key: string; email_verification: boolean }
const FALLBACK: PublicConfig = { turnstile_site_key: ENV_KEY, email_verification: false }
let configPromise: Promise<PublicConfig> | undefined

/** GET /v1/config once, falling back to build-time defaults. */
export function loadConfig(): Promise<PublicConfig> {
  configPromise ??= fetch('/v1/config')
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error('config'))))
    .catch(() => FALLBACK)
  return configPromise
}

export function usePublicConfig(): PublicConfig {
  const [config, setConfig] = useState(FALLBACK)
  useEffect(() => {
    let live = true
    void loadConfig().then((c) => live && setConfig(c))
    return () => {
      live = false
    }
  }, [])
  return config
}

export const useSiteKey = () => usePublicConfig().turnstile_site_key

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
