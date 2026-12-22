import type { components } from './api/generated'

type S = components['schemas']
export type User = S['UserResponse']
export type Me = S['MeResponse']
export type ChatSummary = S['ChatSummary']
export type ChatDetail = S['ChatDetail']
export type RunDetail = S['RunDetailResponse']
export type ResearchMap = S['ResearchMapResponse']
export type MapOverview = S['MapOverviewResponse']
export type RunEvent = S['RunEventItem']
export type PersonalTokenItem = S['PersonalTokenItem']
export type Mode = 'fast' | 'detailed'

// `answer` is an untyped dict in OpenAPI; shape from backend runs_repo.get_run_detail.
export interface Citation {
  citation_no: number
  page_id: number
  rev_id: number
  title: string
  url: string
  permalink: string
  section_path: string[]
  passage_text: string
  evidence_label: string
  /** Lead image of the article on Wikipedia, if it has a free one. */
  picture?: { url: string; width: number; height: number; page_url: string } | null
}
interface AnswerClaim {
  text: string
  material?: boolean
  is_key?: boolean
  evidence_labels: string[]
}
export interface Answer {
  interpretation: string | null
  assumptions: string[]
  other_interpretations: string[]
  sections: { heading: string; claims: AnswerClaim[] }[]
  citations: Citation[]
  gaps: { sub_question_id?: string; kind: string; detail: string }[]
  summary: string
}
export interface Clarification {
  prompt: string
  options: { id?: string; option_id?: string; label: string }[]
  status: string
  expires_at: string
}

const TERMINAL = ['completed', 'completed_with_gaps', 'failed', 'cancelled', 'expired']
export const isTerminal = (s: string) => TERMINAL.includes(s)
