export type Theme = 'system' | 'light' | 'dark'

export function applyTheme(t: Theme) {
  const v = t === 'system' ? 'light dark' : t
  if (t === 'system') document.documentElement.removeAttribute('data-theme')
  else document.documentElement.setAttribute('data-theme', t)
  document.querySelector('meta[name="color-scheme"]')?.setAttribute('content', v)
  if (t === 'system') localStorage.removeItem('wk_theme')
  else localStorage.setItem('wk_theme', t)
}

export const currentTheme = (): Theme => (localStorage.getItem('wk_theme') as Theme) || 'system'

export function toggleTheme() {
  const dark = document.documentElement.getAttribute('data-theme') === 'dark' || (currentTheme() === 'system' && matchMedia('(prefers-color-scheme: dark)').matches)
  applyTheme(dark ? 'light' : 'dark')
}
