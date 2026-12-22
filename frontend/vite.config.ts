/// <reference types="vitest/config" />
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const api = process.env.WK_API_URL ?? 'http://127.0.0.1:18080'
const target = { target: api, changeOrigin: false }
const proxy = { '/v1': target, '/architecture': target }

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy },
  preview: { port: 5173, strictPort: true, proxy },
  test: { environment: 'jsdom', setupFiles: ['./vitest.setup.ts'], include: ['src/**/*.test.{ts,tsx}'], css: false },
})
