import { create } from 'zustand'

export type Theme = 'system' | 'light' | 'dark'

export const currentTheme = (): Theme => (localStorage.getItem('wk_theme') as Theme) || 'system'

/** The theme this device shows, so Settings stays in step with the toggle and the palette. */
export const useTheme = create<{ theme: Theme }>(() => ({ theme: currentTheme() }))

export function applyTheme(t: Theme) {
  const v = t === 'system' ? 'light dark' : t
  if (t === 'system') document.documentElement.removeAttribute('data-theme')
  else document.documentElement.setAttribute('data-theme', t)
  document.querySelector('meta[name="color-scheme"]')?.setAttribute('content', v)
  if (t === 'system') localStorage.removeItem('wk_theme')
  else localStorage.setItem('wk_theme', t)
  useTheme.setState({ theme: t })
}

export function toggleTheme() {
  const dark = document.documentElement.getAttribute('data-theme') === 'dark' || (currentTheme() === 'system' && matchMedia('(prefers-color-scheme: dark)').matches)
  applyTheme(dark ? 'light' : 'dark')
}
