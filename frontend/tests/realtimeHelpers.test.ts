import assert from 'node:assert/strict'
import test from 'node:test'
import {
  getCompletedLegalOversByInnings,
  shouldRefreshLeaderboardForOvers,
  shouldRefreshScorecardOnBall,
} from '../src/lib/cricket.ts'
import type { BallRecord, ScorecardResponse } from '../src/types/api.ts'

function makeBall(overrides: Partial<BallRecord> & { seq: number }): BallRecord {
  const batterRuns = overrides.batter_runs ?? 0
  const extraRuns = overrides.extra_runs ?? 0
  return {
    id: overrides.seq,
    match_id: 'demo',
    innings_id: 1,
    batter_id: 1,
    bowler_id: 12,
    dismissed_player_id: null,
    over_number: 0,
    delivery_number: 1,
    batter_runs: batterRuns,
    extra_runs: extraRuns,
    extra_type: null,
    total_runs: overrides.total_runs ?? batterRuns + extraRuns,
    is_legal: true,
    wicket_type: null,
    created_at: '2026-12-23T12:00:00+00:00',
    ...overrides,
  }
}

function makeScorecard(status = 'live', firstScore = 10, secondScore = 0): ScorecardResponse {
  return {
    match_id: 'demo',
    name: 'Demo Match',
    status,
    innings: [
      {
        id: 1,
        innings_number: 1,
        batting_team: 'India',
        bowling_team: 'Australia',
        status: 'completed',
        score: firstScore,
        wickets: 10,
        legal_balls: 10,
        overs: '1.4',
        run_rate: 6,
      },
      {
        id: 2,
        innings_number: 2,
        batting_team: 'Australia',
        bowling_team: 'India',
        status: status === 'completed' ? 'completed' : 'live',
        score: secondScore,
        wickets: 0,
        legal_balls: 0,
        overs: '0.0',
        run_rate: 0,
      },
    ],
  }
}

test('target reached on the 3rd ball of an over triggers immediate scorecard refresh', () => {
  const scorecard = makeScorecard('live', 10, 0)
  const inn1Ball = makeBall({ seq: 1, innings_id: 1, batter_runs: 10 })
  const b1 = makeBall({ seq: 2, innings_id: 2, delivery_number: 1, batter_runs: 4 })
  const b2 = makeBall({ seq: 3, innings_id: 2, delivery_number: 2, batter_runs: 4 })
  const b3Winning = makeBall({ seq: 4, innings_id: 2, delivery_number: 3, batter_runs: 4 })

  // Balls 1 and 2 do not reach target (4, 8 < 11) -> no refresh.
  assert.equal(shouldRefreshScorecardOnBall(b1, [inn1Ball, b1], scorecard), false)
  assert.equal(shouldRefreshScorecardOnBall(b2, [inn1Ball, b1, b2], scorecard), false)

  // Ball 3 reaches target (12 >= 11) mid-over -> immediate refresh!
  assert.equal(
    shouldRefreshScorecardOnBall(b3Winning, [inn1Ball, b1, b2, b3Winning], scorecard),
    true,
  )

  // Also triggers when target is reached on an illegal delivery (wide) mid-over!
  const b3Tie = makeBall({ seq: 4, innings_id: 2, delivery_number: 3, batter_runs: 2 })
  const b4WideWin = makeBall({
    seq: 5,
    innings_id: 2,
    delivery_number: 4,
    extra_runs: 1,
    extra_type: 'wide',
    is_legal: false,
    total_runs: 1,
  })
  assert.equal(
    shouldRefreshScorecardOnBall(b3Tie, [inn1Ball, b1, b2, b3Tie], scorecard),
    false,
  )
  assert.equal(
    shouldRefreshScorecardOnBall(
      b4WideWin,
      [inn1Ball, b1, b2, b3Tie, b4WideWin],
      scorecard,
    ),
    true,
  )

  // Once scorecard is already completed, ordinary balls do not re-trigger refresh.
  const completedScorecard = makeScorecard('completed', 10, 12)
  assert.equal(
    shouldRefreshScorecardOnBall(
      b3Winning,
      [inn1Ball, b1, b2, b3Winning],
      completedScorecard,
    ),
    false,
  )

  // Existing triggers preserved: wicket and 6th legal ball still refresh.
  const wicketBall = makeBall({
    seq: 6,
    innings_id: 2,
    delivery_number: 2,
    wicket_type: 'bowled',
    dismissed_player_id: 2,
  })
  const overEndBall = makeBall({
    seq: 7,
    innings_id: 2,
    delivery_number: 6,
    is_legal: true,
  })
  assert.equal(shouldRefreshScorecardOnBall(wicketBall, [inn1Ball, wicketBall], scorecard), true)
  assert.equal(shouldRefreshScorecardOnBall(overEndBall, [inn1Ball, overEndBall], scorecard), true)
})

test('leaderboard refreshes strictly at completed legal over boundaries per innings', () => {
  // Innings 1: 10 legal balls (1.4 overs) -> 1 completed over
  const inn1Balls: BallRecord[] = Array.from({ length: 10 }, (_, i) =>
    makeBall({
      seq: i + 1,
      innings_id: 1,
      over_number: Math.floor(i / 6),
      delivery_number: (i % 6) + 1,
      is_legal: true,
    }),
  )
  // Innings 2: 2 legal balls + 2 illegal deliveries (combined legal = 12,
  // which would falsely trigger under a naive combined % 6 check!).
  const inn2Partial: BallRecord[] = [
    makeBall({ seq: 11, innings_id: 2, over_number: 0, delivery_number: 1, is_legal: true }),
    makeBall({ seq: 12, innings_id: 2, over_number: 0, delivery_number: 2, is_legal: false, extra_type: 'wide', extra_runs: 1 }),
    makeBall({ seq: 13, innings_id: 2, over_number: 0, delivery_number: 2, is_legal: true }),
    makeBall({ seq: 14, innings_id: 2, over_number: 0, delivery_number: 3, is_legal: false, extra_type: 'no_ball', extra_runs: 1 }),
  ]

  const map = getCompletedLegalOversByInnings([...inn1Balls, ...inn2Partial])
  assert.equal(map.get(1), 1)
  assert.equal(map.has(2), false)

  // Baseline after innings 1 over 1 complete
  const step1 = shouldRefreshLeaderboardForOvers('', inn1Balls)
  assert.equal(step1.shouldRefresh, true)
  assert.equal(step1.nextKey, '1:1')

  // Partial innings 2 (even with wides/no-balls) must NOT refresh
  const step2 = shouldRefreshLeaderboardForOvers(step1.nextKey, [...inn1Balls, ...inn2Partial])
  assert.equal(step2.shouldRefresh, false)
  assert.equal(step2.nextKey, '1:1')

  // Add 4 more legal balls to finish innings 2 over 1 -> MUST refresh!
  const inn2FinishOver1: BallRecord[] = [
    makeBall({ seq: 15, innings_id: 2, over_number: 0, delivery_number: 3, is_legal: true }),
    makeBall({ seq: 16, innings_id: 2, over_number: 0, delivery_number: 4, is_legal: true }),
    makeBall({ seq: 17, innings_id: 2, over_number: 0, delivery_number: 5, is_legal: true }),
    makeBall({ seq: 18, innings_id: 2, over_number: 0, delivery_number: 6, is_legal: true }),
  ]
  const step3 = shouldRefreshLeaderboardForOvers(step2.nextKey, [
    ...inn1Balls,
    ...inn2Partial,
    ...inn2FinishOver1,
  ])
  assert.equal(step3.shouldRefresh, true)
  assert.equal(step3.nextKey, '1:1,2:1')

  // Wide immediately after over completion must NOT refresh again
  const postOverWide = makeBall({
    seq: 19,
    innings_id: 2,
    over_number: 1,
    delivery_number: 1,
    is_legal: false,
    extra_type: 'wide',
    extra_runs: 1,
  })
  const step4 = shouldRefreshLeaderboardForOvers(step3.nextKey, [
    ...inn1Balls,
    ...inn2Partial,
    ...inn2FinishOver1,
    postOverWide,
  ])
  assert.equal(step4.shouldRefresh, false)
  assert.equal(step4.nextKey, '1:1,2:1')
})
