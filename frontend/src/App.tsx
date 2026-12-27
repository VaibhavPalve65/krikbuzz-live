import { useCallback, useEffect, useState } from 'react'
import { AskMatchPanel } from './components/AskMatchPanel'
import { AuthModal } from './components/AuthModal'
import { ChatPanel } from './components/ChatPanel'
import { CommentaryPanel } from './components/CommentaryPanel'
import { Header } from './components/Header'
import { MatchSidebar } from './components/MatchSidebar'
import { PredictionsPanel } from './components/PredictionsPanel'
import { Scoreboard } from './components/Scoreboard'
import { StatsTables } from './components/StatsTables'
import { useAuth } from './hooks/useAuth'
import { useMatchRealtime } from './hooks/useMatchRealtime'
import { ApiError, api } from './lib/api'
import { getLatestLiveInnings } from './lib/cricket'
import type { MatchSummary } from './types/api'

type RightTab = 'chat' | 'ask' | 'predict'

export function App() {
  const { sessionMessage, clearSessionMessage } = useAuth()
  const [matches, setMatches] = useState<MatchSummary[]>([])
  const [matchesLoading, setMatchesLoading] = useState(true)
  const [matchesError, setMatchesError] = useState<string | null>(null)
  const [selectedMatchId, setSelectedMatchId] = useState<string | null>(null)
  const [activeInningsId, setActiveInningsId] = useState<number | null>(null)
  const [rightTab, setRightTab] = useState<RightTab>('chat')
  const [authModalMode, setAuthModalMode] = useState<'login' | 'signup' | null>(null)

  const loadMatches = useCallback(async (signal?: AbortSignal) => {
    setMatchesLoading(true)
    setMatchesError(null)
    try {
      const response = await api.getMatches(signal)
      setMatches(response.matches)
      setSelectedMatchId((prev) => {
        if (prev && response.matches.some((m) => m.id === prev)) return prev
        const firstLive = response.matches.find((m) => m.status === 'live')
        return firstLive?.id ?? response.matches[0]?.id ?? null
      })
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return
      setMatchesError(
        err instanceof ApiError ? err.detail : 'Unable to fetch matches.',
      )
    } finally {
      setMatchesLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void loadMatches(controller.signal)
    return () => controller.abort()
  }, [loadMatches])

  const selectedMatch =
    matches.find((match) => match.id === selectedMatchId) ?? null

  const realtime = useMatchRealtime(selectedMatchId, () => {
    void loadMatches()
  })

  const inningsList = realtime.scorecard?.innings ?? []
  const latestLiveInnings = getLatestLiveInnings(inningsList)
  const latestLiveInningsId = latestLiveInnings?.id ?? null

  // Reset manual innings selection when switching matches or when a new live innings starts.
  useEffect(() => {
    setActiveInningsId(null)
  }, [selectedMatchId, latestLiveInningsId])

  const resolvedInnings =
    inningsList.find((i) => i.id === activeInningsId) ?? latestLiveInnings
  const resolvedInningsBalls = resolvedInnings
    ? realtime.balls.filter((b) => b.innings_id === resolvedInnings.id)
    : []

  return (
    <div className="app-shell">
      <Header
        selectedMatch={selectedMatch}
        wsState={realtime.wsState}
        onOpenAuth={(mode) => setAuthModalMode(mode)}
        onSimulated={() => {
          void realtime.refreshScorecard()
        }}
      />

      {sessionMessage && (
        <div className="session-banner-wrap">
          <div className="alert error session-banner" role="alert">
            <span>{sessionMessage}</span>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={clearSessionMessage}
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      <main className="workspace">
        <MatchSidebar
          matches={matches}
          selectedMatchId={selectedMatchId}
          loading={matchesLoading}
          error={matchesError}
          onSelectMatch={(matchId) => setSelectedMatchId(matchId)}
          onRefresh={() => void loadMatches()}
        />

        <div className="center-stack">
          {!selectedMatchId ? (
            <section className="panel">
              <div className="panel-body empty-state">
                <h3>Welcome to Krikbuzz Live</h3>
                <p>
                  No match is selected. Once matches are created in the backend,
                  select one from the sidebar to follow live scores, AI
                  commentary, chat, predictions, and grounded Q&amp;A.
                </p>
              </div>
            </section>
          ) : realtime.loading && !realtime.scorecard ? (
            <section className="panel">
              <div className="panel-body empty-state">
                <p>Loading live scorecard and history…</p>
              </div>
            </section>
          ) : realtime.error && !realtime.scorecard ? (
            <section className="panel">
              <div className="panel-body form-stack">
                <div className="alert error" role="alert">
                  {realtime.error}
                </div>
                <button
                  type="button"
                  className="btn btn-sm"
                  style={{ alignSelf: 'flex-start' }}
                  onClick={realtime.refreshAll}
                >
                  Retry
                </button>
              </div>
            </section>
          ) : realtime.scorecard ? (
            <>
              <Scoreboard
                scorecard={realtime.scorecard}
                balls={realtime.balls}
                activeInningsId={resolvedInnings?.id ?? null}
                onSelectInnings={(inningsId) => setActiveInningsId(inningsId)}
              />

              <CommentaryPanel
                balls={realtime.balls}
                commentary={realtime.commentary}
                commentaryStatuses={realtime.commentaryStatuses}
              />

              {resolvedInnings && (
                <StatsTables
                  balls={resolvedInningsBalls}
                  inningsLabel={`Inn ${resolvedInnings.innings_number} · ${resolvedInnings.batting_team}`}
                />
              )}
            </>
          ) : null}
        </div>

        <aside className="right-stack" aria-label="Interactive Match Panels">
          <div className="right-tabs" role="tablist" aria-label="Interactive tools">
            <button
              type="button"
              role="tab"
              aria-selected={rightTab === 'chat'}
              className={`right-tab-btn${rightTab === 'chat' ? ' active' : ''}`}
              onClick={() => setRightTab('chat')}
            >
              Chat
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={rightTab === 'ask'}
              className={`right-tab-btn${rightTab === 'ask' ? ' active' : ''}`}
              onClick={() => setRightTab('ask')}
            >
              Ask Match
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={rightTab === 'predict'}
              className={`right-tab-btn${rightTab === 'predict' ? ' active' : ''}`}
              onClick={() => setRightTab('predict')}
            >
              Predict
            </button>
          </div>

          {selectedMatchId ? (
            <>
              {rightTab === 'chat' && (
                <ChatPanel
                  matchId={selectedMatchId}
                  messages={realtime.chat}
                  onMessageSent={realtime.appendChatMessage}
                  onOpenAuth={(mode) => setAuthModalMode(mode)}
                />
              )}
              {rightTab === 'ask' && (
                <AskMatchPanel
                  matchId={selectedMatchId}
                  onOpenAuth={(mode) => setAuthModalMode(mode)}
                />
              )}
              {rightTab === 'predict' && (
                <PredictionsPanel
                  matchId={selectedMatchId}
                  scorecard={realtime.scorecard}
                  balls={realtime.balls}
                  onOpenAuth={(mode) => setAuthModalMode(mode)}
                />
              )}
            </>
          ) : (
            <section className="panel">
              <div className="panel-body empty-state">
                <p>Select a match to open chat, grounded Q&amp;A, and predictions.</p>
              </div>
            </section>
          )}
        </aside>
      </main>

      {authModalMode && (
        <AuthModal
          initialMode={authModalMode}
          onClose={() => setAuthModalMode(null)}
        />
      )}
    </div>
  )
}
