import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider } from 'react-router/dom'
import { boot, useAuth } from './lib/auth/authStore'
import { applyTheme, currentTheme } from './features/settings/theme'
import { router } from './app/router'
import './styles/tokens.css'
import './styles/app.css'
import './styles/map.css'

const qc = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false, staleTime: 5000 } } })
// Clear caches when the session ends (sign-out in any tab).
useAuth.subscribe((s, prev) => s.status === 'anon' && prev.status === 'authed' && qc.clear())
applyTheme(currentTheme())
void boot()

// No StrictMode: the verify/reset effects consume one-time tokens and must run once.
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={qc}>
    <RouterProvider router={router} />
  </QueryClientProvider>,
)
