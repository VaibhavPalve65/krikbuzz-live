import { useState } from 'react'
import { useAuth } from '../hooks/useAuth'
import { ApiError, api } from '../lib/api'
import type { MatchSummary, WsConnectionState } from '../types/api'

interface HeaderProps {
  selectedMatch: MatchSummary | null
  wsState: WsConnectionState
  onOpenAuth: (mode: 'login' | 'signup') => void
  onSimulated: () => void
}

const WS_LABELS: Record<WsConnectionState, string> = {
  idle: 'No Match',
  connecting: 'Connecting',
  connected: 'Live Sync',
  reconnecting: 'Reconnecting',
  disconnected: 'Offline',
  error: 'Sync Error',
}

export function Header({
  selectedMatch,
  wsState,
  onOpenAuth,
  onSimulated,
}: HeaderProps) {
  const { user, token, logout, handleUnauthorized } = useAuth()
  const [simulating, setSimulating] = useState(false)
  const [simError, setSimError] = useState<string | null>(null)

  const canSimulate =
    user?.role === 'admin' &&
    selectedMatch?.id === 'demo' &&
    selectedMatch.status !== 'completed'

  const handleSimulate = async () => {
    if (!token || !selectedMatch) return
    setSimulating(true)
    setSimError(null)
    try {
      await api.simulateBall(selectedMatch.id, token, handleUnauthorized)
      onSimulated()
    } catch (error) {
      if (error instanceof ApiError) {
        setSimError(error.detail)
      } else {
        setSimError('Could not simulate delivery.')
      }
    } finally {
      setSimulating(false)
    }
  }

  return (
    <header className="topbar">
      <div className="brand">
        <div className="brand-mark" aria-hidden="true">
          KL
        </div>
        <div>
          <h1 className="brand-title">Krikbuzz Live</h1>
          <span className="brand-sub">Real-Time Match Centre</span>
        </div>
      </div>

      <div className="topbar-right">
        {simError && (
          <span className="alert error topbar-error" role="alert">
            {simError}
          </span>
        )}

        {canSimulate && (
          <button
            type="button"
            className="btn btn-accent btn-sm"
            onClick={() => void handleSimulate()}
            disabled={simulating}
          >
            {simulating ? 'Simulating…' : 'Simulate Ball'}
          </button>
        )}

        <span className={`ws-pill ${wsState}`} aria-live="polite">
          <span
            className={`pulse-dot${wsState === 'connected' ? ' live' : ''}`}
            aria-hidden="true"
          />
          {WS_LABELS[wsState]}
        </span>

        {user ? (
          <>
            <span className="user-chip">
              <span className="user-name">{user.name}</span>
              <span className={`role-badge ${user.role}`}>{user.role}</span>
            </span>
            <button type="button" className="btn btn-sm" onClick={logout}>
              Sign Out
            </button>
          </>
        ) : (
          <>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => onOpenAuth('login')}
            >
              Sign In
            </button>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => onOpenAuth('signup')}
            >
              Sign Up
            </button>
          </>
        )}
      </div>
    </header>
  )
}
