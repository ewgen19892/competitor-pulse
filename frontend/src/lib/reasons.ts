import type { Snapshot } from '../api/client'

const FAILURE_CAUSE = {
  llm_timeout: 'timed out',
  llm_error: 'failed',
  llm_unusable_output: 'returned an unusable answer',
} as const

// Sentences for every summary state; the API sends machine codes only.
export function summaryLine(s: Snapshot): string {
  if (s.summaryStatus === 'ready' && s.summary) return s.summary
  switch (s.summaryReason) {
    case 'no_change':
      return 'No change since the previous snapshot.'
    case 'first_snapshot':
      return 'First snapshot — nothing to compare with yet.'
    case 'poll_failed':
      return s.detail ? `The poll failed: ${s.detail}.` : 'The poll failed.'
    case 'listing_unavailable':
      return 'The source has no listing for this id (404).'
    case 'queued':
      return 'Summary is being generated.'
    case 'retry_scheduled':
      return s.summaryDetail ? `The LLM call failed (${s.summaryDetail}); retrying.` : 'The LLM call failed; retrying.'
    case 'daily_cap_reached':
      return 'Daily LLM budget is used up; the summary will be generated after 00:00 UTC.'
    case 'llm_timeout':
    case 'llm_error':
    case 'llm_unusable_output': {
      const n = s.summaryAttempts
      return `No summary: the LLM ${FAILURE_CAUSE[s.summaryReason]} after ${n} ${n === 1 ? 'attempt' : 'attempts'}.`
    }
    case 'expired':
      return 'No summary: the change was not summarised within 24 hours.'
    default:
      return 'No summary available.'
  }
}
