import { defineConfig } from '@playwright/test'

// Backend: real API + worker + email dispatcher around the real agent; only Wikipedia and the models are scripted (no external services).
// DB: wikiwoowoo_e2e (recreated on start). Needs dev Postgres + Mailpit up (compose.dev.yaml).
export default defineConfig({
  testDir: './e2e',
  testMatch: '**/*.spec.ts',
  timeout: 60_000,
  workers: 1,
  reporter: [['list']],
  use: {
    baseURL: 'http://localhost:5173',
    trace: 'retain-on-failure',
    // Optional: reuse an already-installed Chromium instead of `npx playwright install`.
    launchOptions: { executablePath: process.env.WK_PW_CHROMIUM || undefined },
  },
  webServer: [
    {
      command: 'uv run python ../frontend/e2e/backend/serve.py',
      cwd: '../backend',
      url: 'http://127.0.0.1:18080/healthz',
      timeout: 120_000,
      reuseExistingServer: false,
    },
    {
      command: 'npm run build && npx vite preview',
      url: 'http://localhost:5173/login',
      timeout: 120_000,
      reuseExistingServer: false,
    },
  ],
})
