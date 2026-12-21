import { create } from 'zustand'

/** Evidence trace: hovered/focused (active) or click-pinned citation number, shared by claims, chips and sources. */
export const useTrace = create<{
  active: number | null
  pinned: number | null
  setActive: (n: number | null) => void
  setPinned: (n: number | null) => void
}>((set) => ({
  active: null,
  pinned: null,
  setActive: (n) => set({ active: n }),
  setPinned: (n) => set({ pinned: n }),
}))
