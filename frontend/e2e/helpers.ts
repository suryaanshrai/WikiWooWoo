import { expect, type Page } from '@playwright/test'

const MAILPIT = 'http://127.0.0.1:8025'
export const PASSWORD = 'correct-horse-battery-9'

export const uniqueEmail = () => `e2e-${Date.now()}-${Math.random().toString(36).slice(2, 8)}@example.test`

/** Poll Mailpit for the newest message to `to` and return the first link containing `path`. */
export async function mailLink(to: string, path: string): Promise<string> {
  for (let i = 0; i < 40; i++) {
    const list = await (await fetch(`${MAILPIT}/api/v1/search?query=${encodeURIComponent('to:' + to)}`)).json()
    for (const m of list.messages ?? []) {
      const full = await (await fetch(`${MAILPIT}/api/v1/message/${m.ID}`)).json()
      const hit = `${full.Text} ${full.HTML}`.match(new RegExp(`https?://[^\\s"'<>]*${path}[^\\s"'<>]*`))
      if (hit) return hit[0].replace(/&amp;/g, '&')
    }
    await new Promise((r) => setTimeout(r, 500))
  }
  throw new Error(`no mail with ${path} for ${to}`)
}

/** Register through the UI, verify via the Mailpit link; the verify page signs the user in. */
export async function registerAndVerify(page: Page, email = uniqueEmail()) {
  await page.goto('/register')
  await page.getByLabel('Email').fill(email)
  await page.getByLabel(/^Password/).fill(PASSWORD)
  await page.getByRole('button', { name: 'Create account' }).click()
  await expect(page.getByRole('heading', { name: 'Check your email' })).toBeVisible()
  const link = await mailLink(email, '/verify')
  await page.goto(link)
  await expect(page.getByRole('heading', { name: 'What do you want to research?' })).toBeVisible()
  return email
}

export async function ask(page: Page, question: string, mode: 'Fast' | 'Detailed' = 'Fast') {
  await page.getByRole('button', { name: mode, exact: true }).click()
  await page.getByLabel('Your question').fill(question)
  await page.getByRole('button', { name: 'Ask', exact: true }).click()
}
