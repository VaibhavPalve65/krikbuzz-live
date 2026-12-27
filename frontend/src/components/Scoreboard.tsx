import {
  ballChipLabel,
  computeMatchResultText,
  deriveInningsScore,
  formatOrdinal,
  getCurrentCycleInnings,
  getLatestLiveInnings,
  groupBallsByOver,
} from '../lib/cricket'
import type { BallRecord, ScorecardResponse } from '../types/api'

interface ScoreboardProps {
  scorecard: ScorecardResponse
  balls: BallRecord[]
  activeInningsId: number | null
  onSelectInnings: (inningsId: number) => void
}

export function Scoreboard({
  scorecard,
  balls,
  activeInningsId,
  onSelectInnings,
}: ScoreboardProps) {
  const sortedInnings = scorecard.innings
    .slice()
    .sort((a, b) => a.innings_number - b.innings_number)

  const liveInnings =
    sortedInnings.find((i) => i.id === activeInningsId) ??
    getLatestLiveInnings(sortedInnings)

  const visibleInnings = getCurrentCycleInnings(sortedInnings, liveInnings?.id)
  const enrichedInnings = visibleInnings.map((inn) => {
    const innBalls = balls.filter((b) => b.innings_id === inn.id)
    if (innBalls.length === 0) return inn
    const derived = deriveInningsScore(innBalls)
    return {
      ...inn,
      score: derived.score,
      wickets: derived.wickets,
      legal_balls: derived.legalBalls,
      overs: derived.overs,
      run_rate: derived.runRate,
    }
  })

  const current = enrichedInnings.find((i) => i.id === liveInnings?.id)
  const firstInn = enrichedInnings.find((i) => i.innings_number % 2 === 1)
  const secondInn = enrichedInnings.find((i) => i.innings_number % 2 === 0)
  const banner = computeMatchResultText(firstInn, secondInn, scorecard.status)

  const currentBalls = current
    ? balls.filter((b) => b.innings_id === current.id)
    : []
  const derivedExtras = deriveInningsScore(currentBalls).extras
  const totalExtras =
    derivedExtras.wide +
    derivedExtras.noBall +
    derivedExtras.bye +
    derivedExtras.legBye

  const overGroups = groupBallsByOver(currentBalls)
  const currentOver = overGroups[overGroups.length - 1]
  const previousOver = overGroups.length >= 2 ? overGroups[overGroups.length - 2] : undefined

  const statusTone =
    scorecard.status === 'live'
      ? 'live'
      : scorecard.status === 'completed'
        ? 'completed'
        : 'other'

  return (
    <section className="scoreboard-hero" aria-label="Live Scoreboard">
      <div className="scoreboard-meta">
        <div>
          <h2 className="scoreboard-title">{scorecard.name}</h2>
          <span className="match-card-id">
            Match ID: {scorecard.match_id}
            {current && current.innings_number > 2
              ? ` · Cycle ${Math.ceil(current.innings_number / 2)}`
              : ''}
          </span>
        </div>
        <span className={`status-badge ${statusTone}`}>
          {scorecard.status === 'live' && (
            <span className="pulse-dot live" aria-hidden="true" />
          )}
          {scorecard.status}
        </span>
      </div>

      {enrichedInnings.length > 0 && (
        <div className="innings-tabs" role="tablist" aria-label="Innings">
          {enrichedInnings.map((inn) => {
            const isActive = inn.id === current?.id
            return (
              <button
                key={inn.id}
                type="button"
                role="tab"
                aria-selected={isActive}
                className={`innings-tab${isActive ? ' active' : ''}`}
                onClick={() => onSelectInnings(inn.id)}
              >
                {formatOrdinal(inn.innings_number)} · {inn.batting_team}{' '}
                <span className="tabular">
                  {inn.score}/{inn.wickets} ({inn.overs})
                </span>
              </button>
            )
          })}
        </div>
      )}

      {current ? (
        <>
          <div className="score-main-row">
            <div>
              <div className="score-team">
                {current.batting_team} batting vs {current.bowling_team}
              </div>
              <p className="score-big tabular">
                {current.score}/{current.wickets}
                <span className="score-overs">({current.overs} ov)</span>
              </p>
            </div>

            <div className="score-metrics">
              <div className="metric-box">
                <div className="metric-label">Run Rate</div>
                <div className="metric-value tabular">
                  {current.run_rate.toFixed(2)}
                </div>
              </div>
              <div className="metric-box">
                <div className="metric-label">Extras</div>
                <div className="metric-value tabular">{totalExtras}</div>
              </div>
              <div className="metric-box">
                <div className="metric-label">Legal Balls</div>
                <div className="metric-value tabular">{current.legal_balls}</div>
              </div>
            </div>
          </div>

          {banner.text && (
            <div className={`chase-banner${banner.kind === 'result' ? ' result' : ''}`}>
              {banner.text}
            </div>
          )}

          <div className="overs-strip">
            <div className="over-card">
              <div className="over-card-head">
                <span>
                  {currentOver
                    ? `Current Over · ${currentOver.overNumber + 1}`
                    : 'Current Over'}
                </span>
                {currentOver && (
                  <span className="tabular">
                    {currentOver.runs} runs · {currentOver.wickets} wkt
                  </span>
                )}
              </div>
              {currentOver ? (
                <div className="ball-chips">
                  {currentOver.balls.map((ball) => {
                    const chip = ballChipLabel(ball)
                    return (
                      <span
                        key={ball.seq}
                        className={`ball-chip ${chip.variant}`}
                        title={`Seq #${ball.seq} · Over ${ball.over_number}.${ball.delivery_number}`}
                      >
                        {chip.label}
                      </span>
                    )
                  })}
                </div>
              ) : (
                <p className="player-note" style={{ margin: 0 }}>
                  Waiting for the first delivery.
                </p>
              )}
            </div>

            <div className="over-card">
              <div className="over-card-head">
                <span>
                  {previousOver
                    ? `Previous Over · ${previousOver.overNumber + 1}`
                    : 'Previous Over'}
                </span>
                {previousOver && (
                  <span className="tabular">
                    {previousOver.runs} runs · {previousOver.wickets} wkt
                  </span>
                )}
              </div>
              {previousOver ? (
                <div className="ball-chips">
                  {previousOver.balls.map((ball) => {
                    const chip = ballChipLabel(ball)
                    return (
                      <span
                        key={ball.seq}
                        className={`ball-chip ${chip.variant}`}
                        title={`Seq #${ball.seq} · Over ${ball.over_number}.${ball.delivery_number}`}
                      >
                        {chip.label}
                      </span>
                    )
                  })}
                </div>
              ) : (
                <p className="player-note" style={{ margin: 0 }}>
                  No previous over completed yet.
                </p>
              )}
            </div>
          </div>
        </>
      ) : (
        <div className="empty-state">
          <p>No innings data available for this match yet.</p>
        </div>
      )}
    </section>
  )
}
