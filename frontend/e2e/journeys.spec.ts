import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'
import { PASSWORD, ask, registerUser } from './helpers'

async function axe(page: Page) {
  const r = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']).analyze()
  expect(r.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(' | ')}`)).toEqual([])
}

test.use({ reducedMotion: 'reduce' }) // also exercises the reduced-motion path; avoids axe sampling mid-animation

test('register, verify, ask, live timeline, answer with citations and gaps', async ({ page }) => {
  const nesting: string[] = []
  page.on('console', (m) => m.type() === 'error' && /cannot be a descendant|cannot contain a nested|validateDOMNesting/.test(m.text()) && nesting.push(m.text()))
  await page.goto('/login')
  await axe(page)
  await page.goto('/register')
  await axe(page)
  const email = await registerUser(page)
  await axe(page)

  await ask(page, 'Who was Alan Turing?')
  await expect(page).toHaveURL(/\/chats\/.+\?run=/)
  await expect(page.getByLabel('Research progress').getByText(/^Searched Wikipedia for/).first()).toBeVisible()
  await expect(page.getByText('Alan Turing was an English mathematician.')).toBeVisible({ timeout: 30_000 })
  await expect(page.getByText('Gaps and limitations')).toBeVisible()

  // Evidence trace: hover chip highlights claim (marker yellow) and source; click opens popover.
  const chip = page.getByRole('button', { name: /Source 1: Alan Turing/ }).first()
  await chip.hover()
  await expect(page.locator('.claim.trace').first()).toContainText('Alan Turing was an English mathematician.')
  await chip.click()
  const pop = page.getByRole('dialog', { name: 'Source 1' })
  await expect(pop).toContainText('Maida Vale')
  await expect(pop.getByRole('link', { name: 'Open passage' })).toHaveAttribute('href', /^https:\/\/en\.wikipedia\.org\//)
  await axe(page)
  await page.keyboard.press('Escape')

  // The top row shows the articles of the question, the sidebar the chat; the desktop-notification toast arrives and the run was ACKed.
  await expect(page.getByRole('navigation', { name: 'Chat list' }).getByRole('link')).toHaveCount(1)
  await page.getByRole('button', { name: /^Articles/ }).hover()
  await expect(page.getByRole('dialog', { name: 'Articles of this question' })).toContainText('Alan Turing')
  await axe(page)
  await expect(page.getByText(/Research finished/).first()).toBeVisible()
  await expect(page.getByText('Notification delivered in the browser')).toBeVisible({ timeout: 15_000 })
  // The toast must not sit on the composer.
  const hit = await page.getByRole('button', { name: 'Ask', exact: true }).evaluate((b) => {
    const r = b.getBoundingClientRect()
    return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === b
  })
  expect(hit).toBe(true)
  expect(nesting).toEqual([])

  // Sign out then log back in.
  await page.keyboard.press('Control+k')
  await page.getByRole('combobox', { name: 'Type a command' }).fill('sign')
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/\/login/)
  await page.getByLabel('Email').fill(email)
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page).toHaveURL(/\/chats\//) // login follows ?next= back to the chat
  await expect(page.getByRole('heading', { name: 'Who was Alan Turing?', level: 1 })).toBeVisible()
})

test('a long question is easy to read, shows its parts and the picture of the cited article', async ({ page }) => {
  await page.route('https://upload.wikimedia.org/**', (r) => r.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="250" height="333"><rect width="250" height="333" fill="#789"/></svg>' }))
  await registerUser(page)
  const question = 'Can you check these claims? Be slow.\n\n' + 'Alan Turing was born in London and wrote On Computable Numbers in 1936.\n\n'.repeat(16)
  await ask(page, question)
  const progress = page.getByLabel('Research progress')
  await expect(progress.getByText('Split into 3 parts')).toBeVisible({ timeout: 15_000 })
  await expect(progress.getByText('Where was Alan Turing born?')).toBeVisible()
  await expect(page.getByText('Alan Turing was an English mathematician.')).toBeVisible({ timeout: 40_000 })

  // The answer starts on the first screen, also under a long question.
  const answer = await page.locator('.answer').boundingBox()
  expect(answer!.y).toBeLessThan(page.viewportSize()!.height)
  const heading = page.locator('.question-long h2')
  const short = (await heading.boundingBox())!.height
  await page.getByRole('button', { name: 'Show full question' }).press('Enter')
  expect((await heading.boundingBox())!.height).toBeGreaterThan(short * 2)
  await expect(page.getByRole('button', { name: 'Show less' })).toHaveAttribute('aria-expanded', 'true')

  const picture = page.getByRole('img', { name: 'Lead image of the Wikipedia article Alan Turing' })
  await expect(picture).toBeVisible()
  await axe(page)
})

test('reload mid-run resumes the stream without duplicate events', async ({ page }) => {
  await registerUser(page)
  await ask(page, 'slow question about Turing')
  const steps = page.getByLabel('Research progress').getByRole('listitem')
  await expect(steps.first()).toBeVisible()
  await page.reload()
  await expect(page.getByLabel('Research progress').getByText(/^Searched Wikipedia for/).first()).toBeVisible()
  await expect(page.getByText('Alan Turing was an English mathematician.')).toBeVisible({ timeout: 40_000 })
  const texts = await page.getByLabel('Research progress').getByRole('listitem').allTextContents().catch(() => [])
  expect(new Set(texts).size).toBe(texts.length)
})

test('failed run offers Try again that prefills the composer', async ({ page }) => {
  await registerUser(page)
  await ask(page, 'please fail this run')
  await page.getByRole('button', { name: 'Try again' }).click({ timeout: 30_000 })
  await expect(page.getByLabel('Your question')).toHaveValue('please fail this run')
  await expect(page.getByRole('button', { name: 'Fast', exact: true })).toHaveAttribute('aria-pressed', 'true')
})

test('the chosen mode stays for the next question, a new chat and after a reload', async ({ page }) => {
  await registerUser(page)
  const mode = (name: string) => page.getByRole('button', { name, exact: true })
  await expect(mode('Fast')).toHaveAttribute('aria-pressed', 'true')
  await ask(page, 'Who was Alan Turing?', 'Detailed')
  await expect(page.getByText('Alan Turing was an English mathematician.')).toBeVisible({ timeout: 30_000 })
  await expect(mode('Detailed')).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('link', { name: 'New question' }).click()
  await expect(mode('Detailed')).toHaveAttribute('aria-pressed', 'true')
  await page.reload()
  await expect(mode('Detailed')).toHaveAttribute('aria-pressed', 'true')
})

test('dark mode via OS preference and settings, settings page is accessible', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  await registerUser(page)
  const bg = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor)
  expect(await bg()).toBe('rgb(10, 16, 51)')
  await axe(page)
  await page.goto('/settings')
  await expect(page.getByRole('heading', { name: 'Settings' })).toBeVisible()
  await axe(page)
  await page.getByLabel('Theme').selectOption('light')
  await expect.poll(bg).toBe('rgb(245, 248, 255)')
  await page.reload()
  await expect.poll(bg).toBe('rgb(245, 248, 255)') // persisted before first paint via theme-init.js
  // API token create + revoke.
  await page.getByLabel('Token name').fill('ci')
  await page.getByRole('button', { name: 'Create token' }).click()
  await expect(page.getByText('shown only once')).toBeVisible()
  await page.getByRole('button', { name: 'Revoke ci' }).click()
  await expect(page.getByRole('button', { name: 'Revoke ci' })).toHaveCount(0)
})

test('research map: open it from the prompt bar, explore the graph, read an overview, ask next', async ({ page }) => {
  await registerUser(page)
  await ask(page, 'Who was Alan Turing?')
  await expect(page.getByText('Alan Turing was an English mathematician.')).toBeVisible({ timeout: 30_000 })
  await ask(page, 'How did the Enigma machine work?')
  await expect(page.getByText('Alan Turing was an English mathematician.')).toHaveCount(2, { timeout: 30_000 })
  await page.getByRole('link', { name: 'Research map of this chat' }).click()
  await expect(page.getByRole('heading', { name: 'Research map', level: 1 })).toBeVisible()
  await axe(page)

  // Pointing at a node shows a card and lights up its neighbours; the related question has a score.
  const enigma = page.getByRole('button', { name: 'question: How did the Enigma' })
  await enigma.hover()
  await expect(page.locator('.map-preview')).toContainText('1 source, 1 open gap')
  await expect(page.getByRole('button', { name: 'article: Enigma machine' })).toHaveClass(/lit/)
  await expect(page.getByRole('button', { name: 'article: Alan Turing' })).not.toHaveClass(/lit/)
  await expect(page.locator('.map-stage text')).toHaveText('76%') // from the cited passages
  await page.getByRole('button', { name: 'Related in content' }).click()
  await expect(page.locator('.map-stage [data-kind="related"]')).toHaveCount(0)

  const details = page.getByRole('region', { name: 'Details' })
  await details.getByRole('button', { name: '2 questions answered' }).click()
  await expect(details.getByRole('list').getByRole('button')).toHaveCount(2)
  await details.getByRole('button', { name: 'Close details' }).click()

  await page.getByRole('searchbox', { name: 'Find in the map' }).fill('enigma machine')
  await page.keyboard.press('Enter')
  await expect(details.getByRole('link', { name: 'Open on Wikipedia' })).toHaveAttribute('href', 'https://en.wikipedia.org/wiki/Enigma_machine')
  await axe(page)

  // The keyboard moves to the question and selects it.
  for (const key of ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown']) {
    if (await page.getByRole('button', { name: 'question: Who was' }).evaluate((b) => b === document.activeElement)) break
    await page.keyboard.press(key)
  }
  await page.keyboard.press('Enter')
  await expect(details).toContainText('Turing was a pioneering mathematician.')
  await axe(page)

  // The overview is written on request; its numbers lead to the questions.
  await details.getByRole('button', { name: 'Close details' }).click()
  await details.getByRole('button', { name: 'Write it from 2 answers' }).click()
  await expect(details.getByText('Reading your answers and writing…')).toBeVisible()
  await expect(details.getByText('Turing laid the ground for computer science.')).toBeVisible({ timeout: 15_000 })
  await axe(page)
  await details.getByRole('button', { name: /^Question 1:/ }).first().click()
  await expect(details.getByRole('link', { name: 'Open answer' })).toBeVisible()
  await details.getByRole('button', { name: 'Close details' }).click()
  await details.getByRole('button', { name: 'What is the Turing test?' }).click()
  await expect(page.getByLabel('Your question')).toHaveValue('What is the Turing test?')
  await page.goBack()

  await page.getByRole('button', { name: 'List', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Articles' })).toBeVisible()
  await axe(page)

  await page.getByRole('link', { name: 'Research map' }).click()
  await page.getByRole('button', { name: 'All your chats' }).click()
  const turing = page.getByRole('checkbox', { name: 'Who was Alan Turing? (2)' })
  // The box follows the address of the page, so its state changes a moment after the click.
  await turing.click()
  await expect(turing).toBeChecked()
  await axe(page)
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog', { name: 'Filter the map' })).toBeHidden()
  await expect(page).toHaveURL(/chats=/)
  await page.getByRole('button', { name: 'question: Who was' }).click()
  await details.getByRole('link', { name: 'Open answer' }).click()
  await expect(page).toHaveURL(/\/chats\/.+\?run=/)
})
