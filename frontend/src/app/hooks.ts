import { useEffect, useState } from 'react'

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
