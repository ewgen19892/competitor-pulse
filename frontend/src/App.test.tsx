import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import App from './App'

describe('App', () => {
  afterEach(() => window.history.pushState({}, '', '/'))

  it('offers a way back from an address that is not a page', () => {
    window.history.pushState({}, '', '/no-such-page')
    render(<App />)

    expect(screen.getByText('Page not found.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '← Back to competitors' })).toHaveAttribute('href', '/')
  })
})
