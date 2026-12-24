import { useState } from 'react'
import { deriveBattingStats, deriveBowlingStats } from '../lib/cricket'
import type { BallRecord } from '../types/api'

interface StatsTablesProps {
  balls: BallRecord[]
  inningsLabel: string
}

export function StatsTables({ balls, inningsLabel }: StatsTablesProps) {
  const [tab, setTab] = useState<'batting' | 'bowling'>('batting')
  const batters = deriveBattingStats(balls)
  const bowlers = deriveBowlingStats(balls)

  return (
    <section className="panel" aria-label="Scorecard Statistics">
      <div className="panel-header">
        <h2 className="panel-title">Scorecard · {inningsLabel}</h2>
        <div className="tabs stats-tabs">
          <button
            type="button"
            className={`tab-btn${tab === 'batting' ? ' active' : ''}`}
            onClick={() => setTab('batting')}
          >
            Batting
          </button>
          <button
            type="button"
            className={`tab-btn${tab === 'bowling' ? ' active' : ''}`}
            onClick={() => setTab('bowling')}
          >
            Bowling
          </button>
        </div>
      </div>

      <div className="panel-body">
        {balls.length === 0 ? (
          <div className="empty-state">
            <p>No persisted deliveries recorded for this innings yet.</p>
          </div>
        ) : tab === 'batting' ? (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Batter</th>
                  <th>R</th>
                  <th>B</th>
                  <th>4s</th>
                  <th>6s</th>
                  <th>SR</th>
                </tr>
              </thead>
              <tbody>
                {batters.map((batter) => (
                  <tr key={batter.playerId}>
                    <td>
                      <strong className="tabular">Player #{batter.playerId}</strong>
                      {batter.out ? (
                        <span className="dismissal-tag">
                          {batter.dismissalType?.replaceAll('_', ' ') ?? 'out'}
                        </span>
                      ) : (
                        <span className="notout-tag">not out</span>
                      )}
                    </td>
                    <td className="tabular">
                      <strong>{batter.runs}</strong>
                    </td>
                    <td className="tabular">{batter.ballsFaced}</td>
                    <td className="tabular">{batter.fours}</td>
                    <td className="tabular">{batter.sixes}</td>
                    <td className="tabular">{batter.strikeRate.toFixed(1)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Bowler</th>
                  <th>O</th>
                  <th>R</th>
                  <th>W</th>
                  <th>Econ</th>
                  <th>Wd</th>
                  <th>Nb</th>
                </tr>
              </thead>
              <tbody>
                {bowlers.map((bowler) => (
                  <tr key={bowler.playerId}>
                    <td>
                      <strong className="tabular">Player #{bowler.playerId}</strong>
                    </td>
                    <td className="tabular">{bowler.overs}</td>
                    <td className="tabular">{bowler.runsConceded}</td>
                    <td className="tabular">
                      <strong>{bowler.wickets}</strong>
                    </td>
                    <td className="tabular">{bowler.economy.toFixed(2)}</td>
                    <td className="tabular">{bowler.wides}</td>
                    <td className="tabular">{bowler.noBalls}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {balls.length > 0 && (
          <p className="player-note">
            Derived directly from persisted ball records. Player names are not
            currently exposed by the match REST API, so player IDs are shown.
          </p>
        )}
      </div>
    </section>
  )
}
