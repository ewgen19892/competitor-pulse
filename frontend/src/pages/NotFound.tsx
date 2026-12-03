import { Link } from 'react-router'

export function NotFound() {
  return (
    <main>
      <h1>CompetitorPulse</h1>
      <p>Page not found.</p>
      <p>
        <Link to="/">← Back to competitors</Link>
      </p>
    </main>
  )
}
