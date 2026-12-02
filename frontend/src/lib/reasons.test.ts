import { describe, expect, it } from 'vitest'
import { snapshot } from '../test/factories'
import { summaryLine } from './reasons'

describe('summaryLine', () => {
  it.each([
    [{ summaryStatus: 'none', summaryReason: 'no_change' }, 'No change since the previous snapshot.'],
    [{ summaryStatus: 'none', summaryReason: 'first_snapshot' }, 'First snapshot — nothing to compare with yet.'],
    [{ summaryStatus: 'none', summaryReason: 'poll_failed', detail: 'HTTP 503' }, 'The poll failed: HTTP 503.'],
    [{ summaryStatus: 'none', summaryReason: 'listing_unavailable' }, 'The source has no listing for this id (404).'],
    [{ summaryStatus: 'pending', summaryReason: 'queued' }, 'Summary is being generated.'],
    [
      { summaryStatus: 'pending', summaryReason: 'retry_scheduled', summaryDetail: 'HTTP 500' },
      'The LLM call failed (HTTP 500); retrying.',
    ],
    [
      { summaryStatus: 'pending', summaryReason: 'daily_cap_reached' },
      'Daily LLM budget is used up; the summary will be generated after 00:00 UTC.',
    ],
    [
      { summaryStatus: 'failed', summaryReason: 'llm_timeout', summaryAttempts: 3 },
      'No summary: the LLM timed out after 3 attempts.',
    ],
    [
      { summaryStatus: 'failed', summaryReason: 'llm_error', summaryAttempts: 1 },
      'No summary: the LLM failed after 1 attempt.',
    ],
    [
      { summaryStatus: 'failed', summaryReason: 'llm_unusable_output', summaryAttempts: 3 },
      'No summary: the LLM returned an unusable answer after 3 attempts.',
    ],
    [
      { summaryStatus: 'failed', summaryReason: 'expired' },
      'No summary: the change was not summarised within 24 hours.',
    ],
  ] as const)('explains %o', (partial, sentence) => {
    expect(summaryLine(snapshot(partial))).toBe(sentence)
  })

  it('returns the summary when there is one', () => {
    const s = snapshot({ summaryStatus: 'ready', summary: 'Price dropped from $39/mo to $29/mo.' })
    expect(summaryLine(s)).toBe('Price dropped from $39/mo to $29/mo.')
  })

  it('falls back to a generic sentence for an unknown reason', () => {
    const s = snapshot({ summaryStatus: 'none', summaryReason: 'something_new' as never })
    expect(summaryLine(s)).toBe('No summary available.')
  })
})
