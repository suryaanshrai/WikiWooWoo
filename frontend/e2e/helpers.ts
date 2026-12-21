import { expect, type Page } from '@playwright/test'

export const PASSWORD = 'correct-horse-battery-9'

export const uniqueEmail = () => `e2e-${Date.now()}-${Math.random().toString(36).slice(2, 8)}@example.test`

/** Register through the UI, which signs the user in (email verification is off by default). */
export async function registerUser(page: Page, email = uniqueEmail()) {
  await page.goto('/register')
  await page.getByLabel('Email').fill(email)
  await page.getByLabel(/^Password/).fill(PASSWORD)
  await page.getByRole('button', { name: 'Create account' }).click()
  await expect(page.getByRole('heading', { name: 'What do you want to research?' })).toBeVisible()
  return email
}

export async function ask(page: Page, question: string, mode: 'Fast' | 'Detailed' = 'Fast') {
  await page.getByRole('button', { name: mode, exact: true }).click()
  await page.getByLabel('Your question').fill(question)
  await page.getByRole('button', { name: 'Ask', exact: true }).click()
}
