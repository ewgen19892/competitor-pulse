import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { snapshot } from '../test/factories'
import { SnapshotCard } from './SnapshotCard'

describe('SnapshotCard', () => {
  it('shows the listing fields, the changed fields and the summary of a changed snapshot', () => {
    render(
      <SnapshotCard
        snapshot={snapshot({
          title: 'Acme CRM',
          tagline: 'The CRM small teams love',
          price: '$29/mo',
          description: 'Track leads & deals in one place.',
          changed: true,
          changeKind: 'content',
          changedFields: [{ field: 'price', from: '$39/mo', to: '$29/mo' }],
          summaryStatus: 'ready',
          summary: 'Price dropped from $39/mo to $29/mo.',
        })}
      />,
    )
    expect(screen.getByText('Acme CRM — The CRM small teams love')).toBeInTheDocument()
    expect(screen.getByText('$29/mo')).toBeInTheDocument()
    expect(screen.getByText('Track leads & deals in one place.')).toBeInTheDocument()
    expect(screen.getByText('price: $39/mo → $29/mo')).toBeInTheDocument()
    expect(screen.getByText('Price dropped from $39/mo to $29/mo.')).toBeInTheDocument()
  })

  it('shows a failed poll with its detail and no listing fields', () => {
    render(
      <SnapshotCard
        snapshot={snapshot({
          outcome: 'http_error',
          detail: 'HTTP 503',
          summaryStatus: 'none',
          summaryReason: 'poll_failed',
        })}
      />,
    )
    expect(screen.getByText('The poll failed: HTTP 503.')).toBeInTheDocument()
    expect(screen.queryByTestId('listing')).not.toBeInTheDocument()
  })

  it('shows the pending sentence together with the changed fields', () => {
    render(
      <SnapshotCard
        snapshot={snapshot({
          title: 'Acme CRM',
          tagline: 'Tag',
          price: '$29/mo',
          description: 'd',
          changed: true,
          changeKind: 'content',
          changedFields: [{ field: 'price', from: '$39/mo', to: '$29/mo' }],
          summaryStatus: 'pending',
          summaryReason: 'daily_cap_reached',
        })}
      />,
    )
    expect(screen.getByText('price: $39/mo → $29/mo')).toBeInTheDocument()
    expect(
      screen.getByText('Daily LLM budget is used up; the summary will be generated after 00:00 UTC.'),
    ).toBeInTheDocument()
  })

  it('renders third-party text as text, not HTML', () => {
    const { container } = render(
      <SnapshotCard snapshot={snapshot({ title: '<img src=x>', tagline: 't', price: 'p', description: '<b>d</b>' })} />,
    )
    expect(container.querySelector('img, b')).toBeNull()
    expect(screen.getByText('<b>d</b>')).toBeInTheDocument()
  })
})
