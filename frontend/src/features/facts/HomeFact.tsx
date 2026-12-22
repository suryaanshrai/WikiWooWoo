import { useState } from 'react'
import { useDraft } from '../runs/draftStore'
import { FACTS } from './facts'
import { pick } from './pick'

/** One fact per visit. A click puts a question about it in the composer. */
export function HomeFact() {
  const setDraft = useDraft((s) => s.setDraft)
  const [fact] = useState(() => pick(FACTS, 1)[0])
  return (
    <button type="button" className="home-fact" onClick={() => setDraft({ text: fact.ask })}>
      <span>Did you know?</span> <u>{fact.claim}</u>
    </button>
  )
}
