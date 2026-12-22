import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AnswerView } from './AnswerView'
import type { Answer } from '../../lib/types'

const answer: Answer = {
  interpretation: null, assumptions: [], other_interpretations: [], summary: '',
  sections: [{ heading: 'Overview', claims: [
    { text: 'Turing was English.', evidence_labels: ['E1'] },
    { text: 'Unrelated claim.', evidence_labels: ['E2'] },
  ] }],
  citations: [
    { citation_no: 1, page_id: 1, rev_id: 1, title: 'Alan Turing', url: 'https://en.wikipedia.org/wiki/Alan_Turing#x', permalink: 'https://evil.example/x', section_path: ['Early life'], passage_text: 'Born in London.', evidence_label: 'E1' },
    { citation_no: 2, page_id: 2, rev_id: 2, title: 'Other', url: 'https://en.wikipedia.org/wiki/Other', permalink: 'https://en.wikipedia.org/w/index.php?oldid=2', section_path: [], passage_text: 'Other text.', evidence_label: 'E2' },
  ],
  gaps: [{ kind: 'no_evidence', detail: 'Nothing on later life.' }],
}

describe('AnswerView evidence trace', () => {
  it('highlights the claim and source on hover and pins a popover on click', async () => {
    const u = userEvent.setup()
    render(<AnswerView answer={answer} />)
    const chip = screen.getByRole('button', { name: /Source 1/ })
    await u.hover(chip)
    expect(screen.getByText('Turing was English.')).toHaveAttribute('data-trace', 'true')
    expect(screen.getByText('Unrelated claim.')).toHaveAttribute('data-trace', 'false')
    expect(screen.getByText(/\[1\] Alan Turing/).closest('.source')).toHaveAttribute('data-trace', 'true')
    await u.click(chip)
    const pop = screen.getByRole('dialog', { name: 'Source 1' })
    expect(pop).toHaveTextContent('Born in London.')
    // Non-Wikipedia link is never rendered; Wikipedia one is, with safe rel.
    expect(pop.querySelector('a[href^="https://evil"]')).toBeNull()
    expect(pop.querySelector('a')).toHaveAttribute('rel', 'noopener noreferrer')
    await u.keyboard('{Escape}')
    expect(screen.queryByRole('dialog', { name: 'Source 1' })).toBeNull()
  })
  it('shows gaps and a skeleton while the answer is pending', () => {
    const { rerender } = render(<AnswerView answer={answer} />)
    expect(screen.getByText('Nothing on later life.')).toBeInTheDocument()
    rerender(<AnswerView answer={null} />)
    expect(screen.getByLabelText('Preparing answer')).toBeInTheDocument()
  })
  it('shows the lead image of a cited article once in the rail and hides it when it does not load', () => {
    const picture = { url: 'https://upload.wikimedia.org/t.jpg', width: 250, height: 333, page_url: 'https://en.wikipedia.org/wiki/File:T.jpg' }
    const [first, second] = answer.citations
    render(<AnswerView answer={{ ...answer, citations: [
      { ...first, picture }, { ...first, citation_no: 3, evidence_label: 'E3', picture },
      { ...second, picture: { ...picture, url: 'https://evil.example/t.jpg' } },
    ] }} />)
    const image = screen.getByRole('img', { name: 'Lead image of the Wikipedia article Alan Turing' })
    expect(image).toHaveAttribute('loading', 'lazy')
    expect(image).toHaveAttribute('referrerpolicy', 'no-referrer')
    expect(image).toHaveAttribute('width', '250')
    expect(image.closest('a')).toHaveAttribute('href', picture.page_url)
    expect(image.closest('a')).toHaveTextContent('Author and licence')
    fireEvent.error(image)
    expect(screen.queryByRole('img')).toBeNull()
    expect(screen.queryByText('Author and licence')).toBeNull()
  })
})
