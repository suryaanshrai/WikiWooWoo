import { useEffect, useRef } from 'react'

const SITE_KEY = import.meta.env.VITE_TURNSTILE_SITE_KEY as string | undefined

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

/** Cloudflare Turnstile widget. Renders nothing when VITE_TURNSTILE_SITE_KEY is unset (backend captcha kill switch). */
export function Turnstile({ onToken }: { onToken: (t: string | undefined) => void }) {
  const ref = useRef<HTMLDivElement>(null)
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
  }, [onToken])
  return SITE_KEY ? <div ref={ref} aria-label="Human verification" /> : null
}
export const turnstileRequired = !!SITE_KEY
