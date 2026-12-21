import { useAuth, ensureFreshToken } from '../auth/authStore'
import { ApiError, toApiError } from './errors'

export { ApiError }

export async function api<T = unknown>(method: string, path: string, body?: unknown): Promise<T> {
  const send = () => {
    const token = useAuth.getState().accessToken
    return fetch(path, {
      method,
      headers: {
        ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    })
  }
  let res = await send()
  // Single silent refresh + one retry on 401 (token expired between proactive refreshes).
  if (res.status === 401 && useAuth.getState().status === 'authed') {
    await ensureFreshToken(true)
    res = await send()
  }
  if (!res.ok) throw await toApiError(res)
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

export const get = <T,>(p: string) => api<T>('GET', p)
export const post = <T,>(p: string, b?: unknown) => api<T>('POST', p, b ?? {})
export const patch = <T,>(p: string, b: unknown) => api<T>('PATCH', p, b)
export const del = <T,>(p: string) => api<T>('DELETE', p)
