import { Navigate, Outlet, createBrowserRouter, useLocation } from 'react-router'
import { useAuth } from '../lib/auth/authStore'
import { Forgot, Login, Register, ResetPassword, Verify } from '../features/auth/AuthPages'
import { ChatPage, NewChat } from '../features/chats/ChatPage'
import { Settings } from '../features/settings/Settings'
import { AppShell } from './AppShell'

function Guard() {
  const status = useAuth((s) => s.status)
  const loc = useLocation()
  if (status === 'booting') return <p role="status" style={{ padding: 24 }}>Loading…</p>
  if (status === 'anon') return <Navigate to={`/login?next=${encodeURIComponent(loc.pathname + loc.search)}`} replace />
  return <Outlet />
}

function Public() {
  const status = useAuth((s) => s.status)
  const loc = useLocation()
  // Verify/reset pages must stay reachable (and scrub tokens) regardless of session.
  if (status === 'authed' && ['/login', '/register', '/forgot-password'].includes(loc.pathname)) return <Navigate to="/" replace />
  return <Outlet />
}

const NotFound = () => (
  <main className="auth"><div className="card"><h1>Page not found</h1><a href="/">Go home</a></div></main>
)

export const router = createBrowserRouter([
  {
    element: <Public />,
    children: [
      { path: '/login', element: <Login /> },
      { path: '/register', element: <Register /> },
      { path: '/verify', element: <Verify /> },
      { path: '/forgot-password', element: <Forgot /> },
      { path: '/reset-password', element: <ResetPassword /> },
    ],
  },
  {
    element: <Guard />,
    children: [
      {
        element: <AppShell />,
        children: [
          { path: '/', element: <NewChat /> },
          { path: '/chats/:chatId', element: <ChatPage /> },
          { path: '/settings', element: <Settings /> },
          { path: '*', element: <NotFound /> },
        ],
      },
    ],
  },
])
