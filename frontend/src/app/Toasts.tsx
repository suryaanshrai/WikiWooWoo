import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { useToasts, type Toast } from '../lib/notifications/coordinator'
import { Icon } from './Icon'

function ToastItem({ t }: { t: Toast }) {
  const dismiss = useToasts((s) => s.dismiss)
  const [hover, setHover] = useState(false)
  const [focus, setFocus] = useState(false)
  useEffect(() => {
    if (t.sticky || hover || focus) return
    const timer = setTimeout(() => dismiss(t.id), 8000)
    return () => clearTimeout(timer)
  }, [t, hover, focus, dismiss])
  return (
    <div className="toast" onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)} onFocus={() => setFocus(true)} onBlur={() => setFocus(false)}>
      <span className="toast-text">{t.text}</span>
      {t.href && <Link className="btn" to={t.href} onClick={() => dismiss(t.id)}>{t.action}</Link>}
      <button className="icon-btn" aria-label="Dismiss" onClick={() => dismiss(t.id)}><Icon name="close" /></button>
    </div>
  )
}

export function Toasts() {
  const toasts = useToasts((s) => s.toasts)
  return (
    <div className="toasts" role="status" aria-live="polite">
      {toasts.map((t) => <ToastItem key={t.id} t={t} />)}
    </div>
  )
}

/** Surface a failed action that has no place of its own to show an error. */
export const toastError = (what: string, e: unknown) =>
  useToasts.getState().push({ id: 'err:' + what, text: `${what}: ${(e as Error).message || 'something went wrong'}` })
