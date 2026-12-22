import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useDraft } from '../runs/draftStore'
import { FACTS } from './facts'
import { HomeFact } from './HomeFact'
import { pick } from './pick'
import { FACT_MS, Specimen } from './Specimen'

const shown = () => document.querySelector('.specimen-claim')!.textContent
const wait = (ms = FACT_MS) => act(() => vi.advanceTimersByTime(ms))
const reducedMotion = (matches: boolean) =>
  vi.stubGlobal('matchMedia', () => ({ matches, addEventListener: () => {}, removeEventListener: () => {} }))

describe('Specimen', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    reducedMotion(false)
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('shows every fact once before it repeats, hidden from screen readers', () => {
    render(<Specimen />)
    const seen = new Set<string | null>()
    for (let i = 0; i < FACTS.length; i++) {
      seen.add(shown())
      wait()
    }
    expect(seen.size).toBe(FACTS.length)
    expect(document.querySelector('.specimen-fact')).toHaveAttribute('aria-hidden', 'true')
  })

  it('stops with the pause button and goes on afterwards', () => {
    render(<Specimen />)
    const button = screen.getByRole('button', { name: 'Pause the changing facts' })
    const first = shown()
    fireEvent.click(button)
    wait(FACT_MS * 3)
    expect(shown()).toBe(first)
    fireEvent.click(button)
    wait()
    expect(shown()).not.toBe(first)
  })

  it('stops under the pointer and with keyboard focus', () => {
    render(<Specimen />)
    const first = shown()
    const fact = document.querySelector('.specimen-fact')!
    fireEvent.pointerEnter(fact)
    wait(FACT_MS * 2)
    expect(shown()).toBe(first)
    fireEvent.pointerLeave(fact)

    const button = screen.getByRole('button')
    fireEvent.keyDown(document.body, { key: 'Tab' })
    act(() => button.focus())
    wait(FACT_MS * 2)
    expect(shown()).toBe(first)
    act(() => button.blur())
    wait()
    expect(shown()).not.toBe(first)
  })

  it('stops while the tab is hidden', () => {
    render(<Specimen />)
    const first = shown()
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
    wait(FACT_MS * 2)
    expect(shown()).toBe(first)
    hidden.mockReturnValue(false)
    wait()
    expect(shown()).not.toBe(first)
  })

  it('keeps one fact under reduced motion and needs no pause button', () => {
    reducedMotion(true)
    render(<Specimen />)
    const first = shown()
    wait(FACT_MS * 3)
    expect(shown()).toBe(first)
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('clears its timer', () => {
    const { unmount } = render(<Specimen />)
    unmount()
    expect(vi.getTimerCount()).toBe(0)
  })
})

it('HomeFact puts a question about the fact in the composer', () => {
  render(<HomeFact />)
  const button = screen.getByRole('button', { name: /Did you know/ })
  fireEvent.click(button)
  const fact = FACTS.find((f) => button.textContent!.includes(f.claim))!
  expect(useDraft.getState().draft).toEqual({ text: fact.ask })
})

it('pick returns different items and leaves the list alone', () => {
  const list = [1, 2, 3, 4, 5]
  expect(new Set(pick(list, 3)).size).toBe(3)
  expect(list).toEqual([1, 2, 3, 4, 5])
})
