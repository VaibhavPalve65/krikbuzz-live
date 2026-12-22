import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './styles.css'

function App() {
  return (
    <main className="shell">
      <div className="eyebrow">India AI Open 2026</div>
      <h1>Krikbuzz Live</h1>
      <p className="tagline">Your real-time cricket match centre is ready to be built.</p>
      <section className="status-card" aria-label="Application status">
        <span className="status-dot" aria-hidden="true" />
        <div>
          <strong>Foundation online</strong>
          <p>React, Vite and TypeScript frontend scaffolded.</p>
        </div>
      </section>
    </main>
  )
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
