import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import type { ChatSummary } from '../../lib/types'
import { toggleTheme } from '../settings/theme'

interface Cmd { id: string; label: string; run: () => void }

/** Ctrl/Cmd+K palette: new chat, jump to a chat, research map, settings, theme, sign out. */
export function CommandPalette({ onSignOut }: { onSignOut: () => void }) {
  const nav = useNavigate()
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const [sel, setSel] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const opener = useRef<Element | null>(null)

  useEffect(() => {
    const show = (toggle: boolean) => {
      // inside the palette the focused element is its own input, never the thing to return to
      if (!document.activeElement?.closest('.palette')) opener.current = document.activeElement
      setOpen((o) => (toggle ? !o : true))
      setQ('')
      setSel(0)
    }
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        show(true)
      }
    }
    const onOpen = () => show(false)
    window.addEventListener('keydown', onKey)
    window.addEventListener('wk:palette', onOpen)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('wk:palette', onOpen)
    }
  }, [])
  useEffect(() => {
    if (open) inputRef.current?.focus()
    else (opener.current as HTMLElement | null)?.focus?.()
  }, [open])
  const cmds = useMemo<Cmd[]>(() => {
    if (!open) return [] // each opening reads the chats anew
    const chats = qc.getQueryData<{ items: ChatSummary[] }>(['chats'])?.items ?? []
    return [
      { id: 'new', label: 'New question', run: () => nav('/') },
      ...chats.filter((c) => c.status === 'active').map((c) => ({ id: c.id, label: `Open: ${c.title}`, run: () => nav(`/chats/${c.id}`) })),
      { id: 'map', label: 'Research map', run: () => nav('/map') },
      { id: 'settings', label: 'Settings', run: () => nav('/settings') },
      { id: 'theme', label: 'Toggle theme', run: toggleTheme },
      { id: 'out', label: 'Sign out', run: onSignOut },
    ]
  }, [open, qc, nav, onSignOut])
  const shown = cmds.filter((c) => c.label.toLowerCase().includes(q.toLowerCase()))
  const selected = shown[sel]?.id
  useEffect(() => {
    document.getElementById(`pal-${selected}`)?.scrollIntoView?.({ block: 'nearest' })
  }, [selected])
  if (!open) return null
  const go = (c?: Cmd) => { if (c) { setOpen(false); c.run() } }
  return (
    <div className="palette-bg" onMouseDown={(e) => e.target === e.currentTarget && setOpen(false)}>
      <div className="palette" role="dialog" aria-modal="true" aria-label="Command palette">
        <input
          ref={inputRef}
          role="combobox"
          aria-expanded="true"
          aria-controls="palette-list"
          aria-activedescendant={shown[sel] ? `pal-${shown[sel].id}` : undefined}
          aria-label="Type a command"
          placeholder="Type a command…"
          value={q}
          onChange={(e) => { setQ(e.target.value); setSel(0) }}
          onKeyDown={(e) => {
            if (e.key === 'Tab') e.preventDefault() // the input is the dialog's only stop
            else if (e.key === 'Escape') setOpen(false)
            else if (e.key === 'ArrowDown') { e.preventDefault(); setSel((s) => Math.min(shown.length - 1, s + 1)) }
            else if (e.key === 'ArrowUp') { e.preventDefault(); setSel((s) => Math.max(0, s - 1)) }
            else if (e.key === 'Enter') go(shown[sel])
          }}
        />
        <ul id="palette-list" role="listbox" aria-label="Commands">
          {shown.map((c, i) => (
            <li key={c.id} id={`pal-${c.id}`} role="option" aria-selected={i === sel} onMouseEnter={() => setSel(i)} onClick={() => go(c)}>
              {c.label}
            </li>
          ))}
          {!shown.length && <li role="option" aria-selected="false" className="muted">No matches</li>}
        </ul>
      </div>
    </div>
  )
}
