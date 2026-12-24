import type { MatchSummary } from '../types/api'

interface MatchSidebarProps {
  matches: MatchSummary[]
  selectedMatchId: string | null
  loading: boolean
  error: string | null
  onSelectMatch: (matchId: string) => void
  onRefresh: () => void
}

function statusClass(status: string): string {
  if (status === 'live') return 'live'
  if (status === 'completed') return 'completed'
  return 'other'
}

export function MatchSidebar({
  matches,
  selectedMatchId,
  loading,
  error,
  onSelectMatch,
  onRefresh,
}: MatchSidebarProps) {
  return (
    <aside className="panel sidebar-panel" aria-label="Match Centre">
      <div className="panel-header">
        <h2 className="panel-title">Matches</h2>
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={onRefresh}
          disabled={loading}
        >
          {loading ? 'Loading…' : 'Refresh'}
        </button>
      </div>
      <div className="panel-body">
        {error && (
          <div className="alert error" role="alert" style={{ marginBottom: '0.75rem' }}>
            {error}
          </div>
        )}

        {loading && matches.length === 0 ? (
          <div className="empty-state">
            <p>Fetching matches from backend…</p>
          </div>
        ) : matches.length === 0 ? (
          <div className="empty-state">
            <h3>No matches available</h3>
            <p>
              No matches have been persisted yet. Start the backend simulator
              worker to stream live deliveries.
            </p>
          </div>
        ) : (
          <div className="match-list">
            {matches.map((match) => {
              const latestInnings = match.innings
                .slice()
                .sort((a, b) => b.innings_number - a.innings_number)[0]
              const isSelected = match.id === selectedMatchId
              return (
                <button
                  key={match.id}
                  type="button"
                  className={`match-card${isSelected ? ' active' : ''}`}
                  onClick={() => onSelectMatch(match.id)}
                  aria-pressed={isSelected}
                >
                  <div className="match-card-top">
                    <span className={`status-badge ${statusClass(match.status)}`}>
                      {match.status === 'live' && (
                        <span className="pulse-dot live" aria-hidden="true" />
                      )}
                      {match.status}
                    </span>
                    <span className="match-card-id">{match.id}</span>
                  </div>
                  <p className="match-card-name">{match.name}</p>
                  <div className="match-card-teams">
                    {latestInnings
                      ? `${latestInnings.batting_team} vs ${latestInnings.bowling_team}`
                      : 'Innings not started'}
                  </div>
                </button>
              )
            })}
          </div>
        )}
      </div>
    </aside>
  )
}
