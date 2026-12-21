import '@testing-library/jest-dom/vitest'
import { afterAll, afterEach, beforeAll } from 'vitest'
import { cleanup } from '@testing-library/react'
import { server } from './src/test/server'

beforeAll(() => {
  server.listen()
  // App code fetches same-origin relative URLs; Node's fetch needs absolute ones.
  const f = globalThis.fetch
  globalThis.fetch = ((i: RequestInfo | URL, init?: RequestInit) =>
    f(typeof i === 'string' && i.startsWith('/') ? location.origin + i : i, init)) as typeof fetch
})
afterEach(() => {
  server.resetHandlers()
  cleanup()
  localStorage.clear()
})
afterAll(() => server.close())
