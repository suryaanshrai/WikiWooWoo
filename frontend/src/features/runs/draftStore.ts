import { create } from 'zustand'
import type { Mode } from '../../lib/types'

/** "Try again" / "Ask again" prefill for the composer (D-77). */
export const useDraft = create<{ draft: { text: string; mode?: Mode } | null; setDraft: (d: { text: string; mode?: Mode } | null) => void }>((set) => ({
  draft: null,
  setDraft: (draft) => set({ draft }),
}))
