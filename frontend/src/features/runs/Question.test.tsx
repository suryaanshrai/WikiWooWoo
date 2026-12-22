import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Question } from './Question'

describe('Question', () => {
  it('shows a short question as a headline without a button', () => {
    render(<Question text="Who was Turing?" />)
    expect(screen.getByRole('heading', { name: 'Who was Turing?' })).toHaveClass('question')
    expect(screen.queryByRole('button')).toBeNull()
  })
  it('cuts a long question until the reader opens it with the keyboard', async () => {
    const u = userEvent.setup()
    render(<Question text={'Can you check this?\n\n' + 'Turing was born in London. '.repeat(40)} />)
    const heading = screen.getByRole('heading')
    expect(heading).not.toHaveClass('question')
    expect(heading).toHaveClass('cut')
    await u.tab()
    await u.keyboard('{Enter}')
    expect(screen.getByRole('button', { name: 'Show less', expanded: true })).toHaveFocus()
    expect(heading).not.toHaveClass('cut')
    expect(heading.textContent).toContain('this?\n\nTuring')
  })
})
