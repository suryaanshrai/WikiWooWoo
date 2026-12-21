import { create } from 'zustand'
import { post } from '../api/client'

export interface Toast {
  id: string
  text: string
  href?: string
  action?: string
  /** Stays until dismissed. */
  sticky?: boolean
}
export const useToasts = create<{ toasts: Toast[]; push: (t: Toast) => void; dismiss: (id: string) => void }>((set) => ({
  toasts: [],
  push: (t) => set((s) => ({ toasts: [...s.toasts.filter((x) => x.id !== t.id), t] })),
  dismiss: (id) => set((s) => ({ toasts: s.toasts.filter((x) => x.id !== id) })),
}))

export interface DueNotification {
  id: string
  title: string
  body: string
  targetPath: string
  /** false for clarification reminders: never ACK, never email. */
  ack?: boolean
}

const RING = 'wk_seen_notifications'
const bc = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('wk-notifications') : null
export const ackDelays = { retry: [2000, 5000] as number[] }

/** Claim an id in the shared localStorage ring (last 50, pruned after 10 min). True if this tab won. */
function claim(id: string): boolean {
  const now = Date.now()
  let ring: { id: string; ts: number }[] = []
  try {
    ring = JSON.parse(localStorage.getItem(RING) ?? '[]')
  } catch {
    /* corrupt ring */
  }
  ring = ring.filter((r) => now - r.ts < 600_000)
  if (ring.some((r) => r.id === id)) return false
  ring.push({ id, ts: now })
  localStorage.setItem(RING, JSON.stringify(ring.slice(-50)))
  return true
}

const lock = <T,>(id: string, fn: () => Promise<T>): Promise<T> =>
  typeof navigator !== 'undefined' && navigator.locks ? (navigator.locks.request('wk-notif-' + id, fn) as Promise<T>) : fn()

async function sendAck(id: string) {
  for (let i = 0; ; i++) {
    try {
      await post(`/v1/notifications/${id}/ack`)
      bc?.postMessage({ type: 'notif_claimed', id })
      return
    } catch (e) {
      const status = (e as { status?: number }).status
      if (i >= ackDelays.retry.length || (status && status < 500 && status !== 429)) return
      await new Promise((r) => setTimeout(r, ackDelays.retry[i]))
    }
  }
}

/** Deduplicate across tabs, ACK once, toast, and fire an OS notification when hidden and permitted. */
export async function handleNotification(n: DueNotification): Promise<void> {
  const key = (n.ack === false ? 'reminder:' : '') + n.id
  await lock(key, async () => {
    if (!claim(key)) return
    if (n.ack !== false) void sendAck(n.id)
    useToasts.getState().push({ id: key, text: `${n.title}: ${n.body}`, href: n.targetPath, action: n.ack === false ? 'Reply now' : 'Open chat', sticky: n.ack === false })
    if (typeof Notification !== 'undefined' && Notification.permission === 'granted' && document.visibilityState === 'hidden') {
      const o = new Notification(n.title, { body: n.body, tag: 'wk-' + key })
      o.onclick = () => {
        window.focus()
        window.location.assign(n.targetPath)
      }
    }
  })
}
