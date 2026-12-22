import { useEffect, useState, type RefObject } from 'react'

/** Online state; reports offline only after 3s of disconnection to avoid flashes. */
export function useOnline() {
  const [online, setOnline] = useState(true)
  useEffect(() => {
    let t: ReturnType<typeof setTimeout> | undefined
    const off = () => (t = setTimeout(() => setOnline(false), 3000))
    const on = () => (clearTimeout(t), setOnline(true))
    if (!navigator.onLine) off()
    window.addEventListener('offline', off)
    window.addEventListener('online', on)
    return () => {
      clearTimeout(t)
      window.removeEventListener('offline', off)
      window.removeEventListener('online', on)
    }
  }, [])
  return online
}

/** Close a popover on a click outside or Escape; Escape gives the focus back to its button. */
export function useDismiss(ref: RefObject<HTMLElement | null>, open: boolean, close: () => void) {
  useEffect(() => {
    if (!open) return
    const onDoc = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && close()
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      if (ref.current?.contains(document.activeElement)) ref.current.querySelector('button')?.focus()
      close()
    }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onKey)
    }
  }, [ref, open, close])
}

export function useMedia(query: string) {
  const [match, setMatch] = useState(() => matchMedia(query).matches)
  useEffect(() => {
    const m = matchMedia(query)
    const on = () => setMatch(m.matches)
    on()
    m.addEventListener('change', on)
    return () => m.removeEventListener('change', on)
  }, [query])
  return match
}
