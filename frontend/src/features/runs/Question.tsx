import { useId, useState } from 'react'

const HEADLINE_CHARS = 140
const PREVIEW_CHARS = 300
const PREVIEW_LINES = 4

/** One line of a longer text, for labels and progress steps. */
export function shorten(text: string, max: number) {
  const line = text.replace(/\s+/g, ' ').trim()
  return line.length > max ? line.slice(0, max - 1).trimEnd() + '…' : line
}

/** A short question is a headline; a long one is text to read, cut to a few lines until it is opened. */
export function Question({ text }: { text: string }) {
  const [open, setOpen] = useState(false)
  const id = useId()
  if (text.length <= HEADLINE_CHARS && !text.includes('\n')) return <h2 className="question">{text}</h2>
  const canCut = text.length > PREVIEW_CHARS || text.split('\n').length > PREVIEW_LINES
  return (
    <div className="question-long">
      <h2 id={id} className={canCut && !open ? 'cut' : undefined}>{text}</h2>
      {canCut && (
        <button type="button" className="btn" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
          {open ? 'Show less' : 'Show full question'}
        </button>
      )}
    </div>
  )
}
