import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { useAuth } from '../hooks/useAuth'
import { ApiError, api } from '../lib/api'
import {
  MAX_INNINGS_OVERS,
  classifyBucket,
  getCompletedOversKey,
  getCurrentCycleInnings,
  getLatestLiveInnings,
  scorePredictionBucket,
  shouldRefreshLeaderboardForOvers,
} from '../lib/cricket'
import type {
  BallRecord,
  LeaderboardEntry,
  PredictionBucket,
  PredictionResponse,
  ScorecardResponse,
} from '../types/api'

interface PredictionsPanelProps {
  matchId: string
  scorecard: ScorecardResponse | null
  balls: BallRecord[]
  onOpenAuth: (mode: 'login' | 'signup') => void
}

const BUCKETS: readonly PredictionBucket[] = ['0-5', '6-10', '11+']

export function PredictionsPanel({
  matchId,
  scorecard,
  balls,
  onOpenAuth,
}: PredictionsPanelProps) {
  const { user, token, handleUnauthorized } = useAuth()
  const userId = user?.id ?? null
  const [boardScope, setBoardScope] = useState<'match' | 'global'>('match')
  const [leaderboard, setLeaderboard] = useState<LeaderboardEntry[]>([])
  const [boardLoading, setBoardLoading] = useState(false)
  const [boardError, setBoardError] = useState<string | null>(null)

  const [selectedInnings, setSelectedInnings] = useState<number>(1)
  const [selectedOver, setSelectedOver] = useState<number>(0)
  const [bucket, setBucket] = useState<PredictionBucket>('6-10')
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [submitSuccess, setSubmitSuccess] = useState<string | null>(null)
  const [submitted, setSubmitted] = useState<PredictionResponse[]>([])

  const liveInningsList = useMemo(
    () =>
      scorecard
        ? scorecard.innings
            .slice()
            .sort((a, b) => a.innings_number - b.innings_number)
        : [],
    [scorecard],
  )

  const prevOversKeyRef = useRef<string>('')
  const sessionKeyRef = useRef(0)

  useEffect(() => {
    sessionKeyRef.current += 1
    setSubmitted([])
    setSubmitError(null)
    setSubmitSuccess(null)
    setSubmitting(false)
  }, [matchId, userId])

  useEffect(() => {
    prevOversKeyRef.current = getCompletedOversKey(balls)
    // Reset only when switching matches so initial hydration does not double-fetch.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [matchId])

  const cycleInningsList = useMemo(
    () => getCurrentCycleInnings(liveInningsList),
    [liveInningsList],
  )

  useEffect(() => {
    const active = getLatestLiveInnings(liveInningsList)
    if (active) {
      setSelectedInnings(active.innings_number)
    }
  }, [liveInningsList, matchId])

  const startedOvers = useMemo(() => {
    const targetInn = liveInningsList.find(
      (i) => i.innings_number === selectedInnings,
    )
    const started = new Set<number>()
    if (!targetInn) return started
    for (const ball of balls) {
      if (ball.innings_id === targetInn.id) {
        started.add(ball.over_number)
      }
    }
    return started
  }, [balls, liveInningsList, selectedInnings])

  const availableOvers = useMemo(() => {
    const list: number[] = []
    for (let ov = 0; ov < MAX_INNINGS_OVERS; ov += 1) {
      if (!startedOvers.has(ov)) list.push(ov)
    }
    return list
  }, [startedOvers])

  useEffect(() => {
    if (availableOvers.length > 0 && !availableOvers.includes(selectedOver)) {
      setSelectedOver(availableOvers[0])
    }
  }, [availableOvers, selectedOver])

  const loadLeaderboard = useCallback(
    async (signal?: AbortSignal) => {
      setBoardLoading(true)
      setBoardError(null)
      try {
        const rows =
          boardScope === 'global'
            ? await api.getGlobalLeaderboard(signal)
            : await api.getMatchLeaderboard(matchId, signal)
        setLeaderboard(rows)
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return
        setBoardError(
          err instanceof ApiError
            ? err.detail
            : 'Unable to load leaderboard.',
        )
      } finally {
        setBoardLoading(false)
      }
    },
    [boardScope, matchId],
  )

  useEffect(() => {
    const controller = new AbortController()
    void loadLeaderboard(controller.signal)
    return () => controller.abort()
  }, [loadLeaderboard])

  // Refresh leaderboard only when an innings completes a new legal over.
  const completedOversKey = useMemo(
    () => getCompletedOversKey(balls),
    [balls],
  )
  useEffect(() => {
    const decision = shouldRefreshLeaderboardForOvers(
      prevOversKeyRef.current,
      balls,
    )
    prevOversKeyRef.current = decision.nextKey
    if (decision.shouldRefresh) {
      void loadLeaderboard()
    }
  }, [completedOversKey, balls, loadLeaderboard])

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!token) {
      onOpenAuth('login')
      return
    }
    const requestKey = sessionKeyRef.current
    setSubmitting(true)
    setSubmitError(null)
    setSubmitSuccess(null)
    try {
      const created = await api.submitPrediction(
        matchId,
        selectedInnings,
        selectedOver,
        bucket,
        token,
        handleUnauthorized,
      )
      if (sessionKeyRef.current !== requestKey) return
      setSubmitted((prev) => [created, ...prev])
      setSubmitSuccess(
        `Predicted ${created.bucket} runs for Innings ${created.innings_number}, Over ${created.over_number + 1}.`,
      )
    } catch (err) {
      if (sessionKeyRef.current !== requestKey) return
      if (err instanceof ApiError) {
        setSubmitError(err.detail)
      } else {
        setSubmitError('Failed to submit prediction.')
      }
    } finally {
      if (sessionKeyRef.current === requestKey) {
        setSubmitting(false)
      }
    }
  }

  const targetInningsObj = liveInningsList.find(
    (i) => i.innings_number === selectedInnings,
  )
  const canPredict =
    user?.role === 'fan' &&
    scorecard?.status !== 'completed' &&
    targetInningsObj?.status === 'live' &&
    availableOvers.length > 0

  const matchPredictions = submitted.filter((p) => p.match_id === matchId)

  const evaluatePrediction = (pred: PredictionResponse) => {
    const inn = liveInningsList.find(
      (i) => i.innings_number === pred.innings_number,
    )
    if (!inn) return { settled: false, runs: 0, actualBucket: null, points: pred.points }
    const overBalls = balls.filter(
      (b) => b.innings_id === inn.id && b.over_number === pred.over_number,
    )
    const legalCount = overBalls.filter((b) => b.is_legal).length
    const runs = overBalls.reduce((sum, b) => sum + b.total_runs, 0)
    const settled = legalCount >= 6 || inn.status === 'completed'
    if (!settled) {
      return { settled: false, runs, actualBucket: null, points: 0 }
    }
    const actualBucket = classifyBucket(runs)
    return {
      settled: true,
      runs,
      actualBucket,
      points: scorePredictionBucket(pred.bucket, actualBucket),
    }
  }

  return (
    <div className="panel">
      <div className="panel-header">
        <h2 className="panel-title">Predictions &amp; Board</h2>
      </div>

      <div className="panel-body form-stack">
        {!user ? (
          <div className="alert info">
            Sign in as a fan to predict runs per over (10 pts exact, 3 pts adjacent).
            <div style={{ marginTop: '0.5rem' }}>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => onOpenAuth('login')}
              >
                Sign In
              </button>
            </div>
          </div>
        ) : user.role !== 'fan' ? (
          <div className="alert info">
            Signed in as <strong>admin</strong>. Over predictions are restricted to fan
            accounts.
          </div>
        ) : (
          <form className="form-stack" onSubmit={(e) => void handleSubmit(e)}>
            <div className="grid-2">
              <div className="field">
                <label htmlFor="pred-innings">Innings</label>
                <select
                  id="pred-innings"
                  className="select"
                  value={selectedInnings}
                  onChange={(e) => setSelectedInnings(Number(e.target.value))}
                >
                  {cycleInningsList.map((inn) => (
                    <option key={inn.id} value={inn.innings_number}>
                      Innings {inn.innings_number} ({inn.status})
                    </option>
                  ))}
                </select>
              </div>

              <div className="field">
                <label htmlFor="pred-over">Over</label>
                <select
                  id="pred-over"
                  className="select"
                  value={selectedOver}
                  onChange={(e) => setSelectedOver(Number(e.target.value))}
                  disabled={availableOvers.length === 0}
                >
                  {availableOvers.length === 0 ? (
                    <option value={0}>No upcoming overs</option>
                  ) : (
                    availableOvers.map((ov) => (
                      <option key={ov} value={ov}>
                        Over {ov + 1} (idx {ov})
                      </option>
                    ))
                  )}
                </select>
              </div>
            </div>

            <div className="field">
              <label>Projected runs bucket</label>
              <div className="bucket-grid">
                {BUCKETS.map((b) => (
                  <button
                    key={b}
                    type="button"
                    className={`bucket-btn${bucket === b ? ' active' : ''}`}
                    onClick={() => setBucket(b)}
                  >
                    {b}
                  </button>
                ))}
              </div>
            </div>

            <button
              type="submit"
              className="btn btn-primary btn-sm"
              disabled={submitting || !canPredict}
            >
              {submitting ? 'Submitting…' : 'Submit Prediction'}
            </button>

            {!canPredict && scorecard?.status === 'completed' && (
              <p className="player-note" style={{ margin: 0 }}>
                Match is completed; predictions are closed.
              </p>
            )}
          </form>
        )}

        {submitError && (
          <div className="alert error" role="alert">
            {submitError}
          </div>
        )}
        {submitSuccess && (
          <div className="alert success" role="status">
            {submitSuccess}
          </div>
        )}

        {matchPredictions.length > 0 && (
          <>
            <hr className="divider" />
            <div>
              <div className="metric-label" style={{ marginBottom: '0.45rem' }}>
                Your Predictions (This Session)
              </div>
              <div className="pred-list">
                {matchPredictions.map((pred) => {
                  const outcome = evaluatePrediction(pred)
                  const ptsClass =
                    outcome.points === 10
                      ? 'exact'
                      : outcome.points === 3
                        ? 'near'
                        : 'miss'
                  return (
                    <div key={pred.id} className="pred-item">
                      <div>
                        <strong>
                          Inn {pred.innings_number} · Ov {pred.over_number + 1}
                        </strong>{' '}
                        <span className="model-tag">({pred.bucket})</span>
                        {outcome.settled && (
                          <div className="model-tag">
                            Actual: {outcome.runs} runs ({outcome.actualBucket})
                          </div>
                        )}
                      </div>
                      {outcome.settled ? (
                        <span className={`pred-pts ${ptsClass}`}>
                          +{outcome.points} pts
                        </span>
                      ) : (
                        <span className="comm-status pending">Pending</span>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>
          </>
        )}

        <hr className="divider" />

        <div className="leaderboard-bar">
          <span className="panel-title" style={{ fontSize: '0.76rem' }}>
            Leaderboard
          </span>
          <div className="tabs leaderboard-tabs">
            <button
              type="button"
              className={`tab-btn${boardScope === 'match' ? ' active' : ''}`}
              onClick={() => setBoardScope('match')}
            >
              Match
            </button>
            <button
              type="button"
              className={`tab-btn${boardScope === 'global' ? ' active' : ''}`}
              onClick={() => setBoardScope('global')}
            >
              Global
            </button>
          </div>
        </div>

        {boardError && (
          <div className="alert error" role="alert">
            {boardError}
          </div>
        )}

        {boardLoading && leaderboard.length === 0 ? (
          <p className="player-note" style={{ margin: 0 }}>
            Loading leaderboard…
          </p>
        ) : leaderboard.length === 0 ? (
          <div className="empty-state" style={{ padding: '0.85rem 0.5rem' }}>
            <p>No settled predictions yet.</p>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Fan</th>
                  <th>Pts</th>
                  <th>Exact</th>
                </tr>
              </thead>
              <tbody>
                {leaderboard.map((entry) => (
                  <tr key={`${entry.rank}-${entry.name}`}>
                    <td className="tabular">{entry.rank}</td>
                    <td>{entry.name}</td>
                    <td className="tabular">
                      <strong>{entry.total_points}</strong>
                    </td>
                    <td className="tabular">
                      {entry.correct_predictions}/{entry.total_settled_predictions}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}
