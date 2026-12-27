import type {
  BallRecord,
  PredictionBucket,
  ScorecardInnings,
  ScorecardResponse,
} from '../types/api'

export const MAX_INNINGS_OVERS = 20
export const MAX_LEGAL_BALLS = MAX_INNINGS_OVERS * 6
export const MAX_WICKETS = 10

const BOWLER_CREDITED_WICKETS = new Set([
  'bowled',
  'caught',
  'hit_wicket',
  'lbw',
  'stumped',
])

const BUCKET_ORDER: readonly PredictionBucket[] = ['0-5', '6-10', '11+']

export interface BatterRow {
  playerId: number
  runs: number
  ballsFaced: number
  fours: number
  sixes: number
  strikeRate: number
  out: boolean
  dismissalType: string | null
}

export interface BowlerRow {
  playerId: number
  legalBalls: number
  overs: string
  runsConceded: number
  wickets: number
  economy: number
  wides: number
  noBalls: number
}

export interface OverGroup {
  overNumber: number
  runs: number
  wickets: number
  legalBalls: number
  balls: BallRecord[]
}

export interface DerivedInningsScore {
  score: number
  wickets: number
  legalBalls: number
  overs: string
  runRate: number
  extras: {
    wide: number
    noBall: number
    bye: number
    legBye: number
  }
}

export function formatOvers(legalBalls: number): string {
  return `${Math.floor(legalBalls / 6)}.${legalBalls % 6}`
}

export function formatOrdinal(n: number): string {
  const mod100 = n % 100
  if (mod100 >= 11 && mod100 <= 13) return `${n}th`
  const mod10 = n % 10
  if (mod10 === 1) return `${n}st`
  if (mod10 === 2) return `${n}nd`
  if (mod10 === 3) return `${n}rd`
  return `${n}th`
}

export function getLatestLiveInnings<
  T extends { innings_number: number; status: string },
>(innings: readonly T[]): T | undefined {
  const sortedDesc = innings
    .slice()
    .sort((a, b) => b.innings_number - a.innings_number)
  return sortedDesc.find((inn) => inn.status === 'live') ?? sortedDesc[0]
}

export function getCurrentCycleInnings<
  T extends { id: number; innings_number: number; status: string },
>(innings: readonly T[], activeInningsId?: number | null): T[] {
  if (innings.length === 0) return []
  const sorted = innings
    .slice()
    .sort((a, b) => a.innings_number - b.innings_number)
  const anchor =
    (activeInningsId != null
      ? sorted.find((inn) => inn.id === activeInningsId)
      : undefined) ?? getLatestLiveInnings(sorted)
  if (!anchor) return sorted.slice(-2)
  const cycleStart =
    anchor.innings_number % 2 === 0
      ? anchor.innings_number - 1
      : anchor.innings_number
  const cycleEnd = cycleStart + 1
  return sorted.filter(
    (inn) =>
      inn.innings_number >= cycleStart && inn.innings_number <= cycleEnd,
  )
}

export function ballChipLabel(ball: BallRecord): {
  label: string
  variant: 'normal' | 'four' | 'six' | 'wicket' | 'extra'
} {
  if (ball.wicket_type !== null) {
    return {
      label: ball.total_runs > 0 ? `W+${ball.total_runs}` : 'W',
      variant: 'wicket',
    }
  }
  if (ball.extra_type === 'wide') {
    return { label: `${ball.extra_runs}Wd`, variant: 'extra' }
  }
  if (ball.extra_type === 'no_ball') {
    return { label: `${ball.total_runs}Nb`, variant: 'extra' }
  }
  if (ball.extra_type === 'bye') {
    return { label: `${ball.extra_runs}B`, variant: 'extra' }
  }
  if (ball.extra_type === 'leg_bye') {
    return { label: `${ball.extra_runs}Lb`, variant: 'extra' }
  }
  if (ball.batter_runs === 6) {
    return { label: '6', variant: 'six' }
  }
  if (ball.batter_runs === 4) {
    return { label: '4', variant: 'four' }
  }
  return { label: String(ball.total_runs), variant: 'normal' }
}

export function deriveInningsScore(balls: readonly BallRecord[]): DerivedInningsScore {
  let score = 0
  let wickets = 0
  let legalBalls = 0
  const extras = { wide: 0, noBall: 0, bye: 0, legBye: 0 }

  for (const ball of balls) {
    score += ball.total_runs
    if (ball.is_legal) legalBalls += 1
    if (ball.wicket_type !== null) wickets += 1
    if (ball.extra_type === 'wide') extras.wide += ball.extra_runs
    else if (ball.extra_type === 'no_ball') extras.noBall += ball.extra_runs
    else if (ball.extra_type === 'bye') extras.bye += ball.extra_runs
    else if (ball.extra_type === 'leg_bye') extras.legBye += ball.extra_runs
  }

  return {
    score,
    wickets,
    legalBalls,
    overs: formatOvers(legalBalls),
    runRate: legalBalls > 0 ? score / (legalBalls / 6) : 0,
    extras,
  }
}

export function deriveBattingStats(balls: readonly BallRecord[]): BatterRow[] {
  const map = new Map<number, BatterRow>()

  const ensure = (playerId: number): BatterRow => {
    let row = map.get(playerId)
    if (!row) {
      row = {
        playerId,
        runs: 0,
        ballsFaced: 0,
        fours: 0,
        sixes: 0,
        strikeRate: 0,
        out: false,
        dismissalType: null,
      }
      map.set(playerId, row)
    }
    return row
  }

  for (const ball of balls) {
    const batter = ensure(ball.batter_id)
    batter.runs += ball.batter_runs
    if (ball.extra_type !== 'wide') batter.ballsFaced += 1
    if (ball.batter_runs === 4) batter.fours += 1
    else if (ball.batter_runs === 6) batter.sixes += 1

    if (ball.dismissed_player_id !== null && ball.wicket_type !== null) {
      const dismissed = ensure(ball.dismissed_player_id)
      dismissed.out = true
      dismissed.dismissalType = ball.wicket_type
    }
  }

  return Array.from(map.values()).map((row) => ({
    ...row,
    strikeRate: row.ballsFaced > 0 ? (row.runs * 100) / row.ballsFaced : 0,
  }))
}

export function deriveBowlingStats(balls: readonly BallRecord[]): BowlerRow[] {
  const map = new Map<number, BowlerRow>()

  for (const ball of balls) {
    let row = map.get(ball.bowler_id)
    if (!row) {
      row = {
        playerId: ball.bowler_id,
        legalBalls: 0,
        overs: '0.0',
        runsConceded: 0,
        wickets: 0,
        economy: 0,
        wides: 0,
        noBalls: 0,
      }
      map.set(ball.bowler_id, row)
    }

    if (ball.is_legal) row.legalBalls += 1
    if (ball.extra_type === 'wide' || ball.extra_type === 'no_ball') {
      row.runsConceded += ball.batter_runs + ball.extra_runs
    } else {
      row.runsConceded += ball.batter_runs
    }
    if (ball.extra_type === 'wide') row.wides += ball.extra_runs
    else if (ball.extra_type === 'no_ball') row.noBalls += ball.extra_runs
    if (ball.wicket_type !== null && BOWLER_CREDITED_WICKETS.has(ball.wicket_type)) {
      row.wickets += 1
    }
  }

  return Array.from(map.values()).map((row) => ({
    ...row,
    overs: formatOvers(row.legalBalls),
    economy: row.legalBalls > 0 ? row.runsConceded / (row.legalBalls / 6) : 0,
  }))
}

export function groupBallsByOver(balls: readonly BallRecord[]): OverGroup[] {
  const map = new Map<number, OverGroup>()
  for (const ball of balls) {
    let group = map.get(ball.over_number)
    if (!group) {
      group = {
        overNumber: ball.over_number,
        runs: 0,
        wickets: 0,
        legalBalls: 0,
        balls: [],
      }
      map.set(ball.over_number, group)
    }
    group.runs += ball.total_runs
    if (ball.is_legal) group.legalBalls += 1
    if (ball.wicket_type !== null) group.wickets += 1
    group.balls.push(ball)
  }
  return Array.from(map.values()).sort((a, b) => a.overNumber - b.overNumber)
}

export function classifyBucket(runs: number): PredictionBucket {
  if (runs <= 5) return '0-5'
  if (runs <= 10) return '6-10'
  return '11+'
}

export function scorePredictionBucket(
  predicted: PredictionBucket,
  actual: PredictionBucket,
): number {
  if (predicted === actual) return 10
  const diff = Math.abs(
    BUCKET_ORDER.indexOf(predicted) - BUCKET_ORDER.indexOf(actual),
  )
  return diff === 1 ? 3 : 0
}

export function computeMatchResultText(
  firstInnings: ScorecardInnings | undefined,
  secondInnings: ScorecardInnings | undefined,
  matchStatus: string,
): { kind: 'result' | 'chase' | null; text: string | null } {
  if (!firstInnings || !secondInnings) {
    return { kind: null, text: null }
  }
  const target = firstInnings.score + 1
  if (secondInnings.score >= target) {
    const remaining = MAX_WICKETS - secondInnings.wickets
    const unit = remaining === 1 ? 'wicket' : 'wickets'
    return {
      kind: 'result',
      text: `${secondInnings.batting_team} won by ${remaining} ${unit}`,
    }
  }
  if (
    matchStatus === 'completed' ||
    secondInnings.wickets >= MAX_WICKETS ||
    secondInnings.legal_balls >= MAX_LEGAL_BALLS
  ) {
    if (firstInnings.score > secondInnings.score) {
      const margin = firstInnings.score - secondInnings.score
      const unit = margin === 1 ? 'run' : 'runs'
      return {
        kind: 'result',
        text: `${firstInnings.batting_team} won by ${margin} ${unit}`,
      }
    }
    if (firstInnings.score === secondInnings.score) {
      return { kind: 'result', text: 'Match tied' }
    }
  }
  const needed = Math.max(0, target - secondInnings.score)
  const ballsLeft = Math.max(0, MAX_LEGAL_BALLS - secondInnings.legal_balls)
  const rrr = ballsLeft > 0 ? needed / (ballsLeft / 6) : 0
  return {
    kind: 'chase',
    text: `${secondInnings.batting_team} need ${needed} runs from ${ballsLeft} balls (Target ${target} · RRR ${rrr.toFixed(2)})`,
  }
}

export function formatShortTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

export function hasTargetBeenReached(
  balls: readonly BallRecord[],
  scorecard: ScorecardResponse | null,
): boolean {
  if (!scorecard || scorecard.innings.length < 2) return false
  const sorted = scorecard.innings
    .slice()
    .sort((a, b) => a.innings_number - b.innings_number)
  const latestInnings = sorted[sorted.length - 1]
  if (latestInnings.innings_number % 2 !== 0) return false
  const previousInnings = sorted.find(
    (inn) => inn.innings_number === latestInnings.innings_number - 1,
  )
  if (!previousInnings) return false

  const prevBalls = balls.filter((ball) => ball.innings_id === previousInnings.id)
  const chaseBalls = balls.filter((ball) => ball.innings_id === latestInnings.id)
  const prevScore =
    prevBalls.length > 0 ? deriveInningsScore(prevBalls).score : previousInnings.score
  const chaseScore =
    chaseBalls.length > 0 ? deriveInningsScore(chaseBalls).score : latestInnings.score

  return chaseScore >= prevScore + 1
}

export function shouldRefreshScorecardOnBall(
  ball: BallRecord,
  ballsIncludingNew: readonly BallRecord[],
  scorecard: ScorecardResponse | null,
): boolean {
  if (
    scorecard !== null &&
    !scorecard.innings.some((inn) => inn.id === ball.innings_id)
  ) {
    return true
  }
  if (ball.is_legal && ball.delivery_number === 6) {
    return true
  }
  if (ball.wicket_type !== null) {
    return true
  }
  if (
    scorecard !== null &&
    scorecard.status !== 'completed' &&
    hasTargetBeenReached(ballsIncludingNew, scorecard)
  ) {
    return true
  }
  return false
}

export function getCompletedLegalOversByInnings(
  balls: readonly BallRecord[],
): Map<number, number> {
  const legalCounts = new Map<number, number>()
  for (const ball of balls) {
    if (!ball.is_legal) continue
    legalCounts.set(ball.innings_id, (legalCounts.get(ball.innings_id) ?? 0) + 1)
  }
  const completed = new Map<number, number>()
  for (const [inningsId, count] of legalCounts.entries()) {
    const overs = Math.floor(count / 6)
    if (overs > 0) {
      completed.set(inningsId, overs)
    }
  }
  return completed
}

export function getCompletedOversKey(balls: readonly BallRecord[]): string {
  const completed = getCompletedLegalOversByInnings(balls)
  return Array.from(completed.entries())
    .sort(([a], [b]) => a - b)
    .map(([inningsId, overs]) => `${inningsId}:${overs}`)
    .join(',')
}

export function shouldRefreshLeaderboardForOvers(
  previousKey: string,
  balls: readonly BallRecord[],
): { shouldRefresh: boolean; nextKey: string } {
  const nextKey = getCompletedOversKey(balls)
  if (nextKey === previousKey) {
    return { shouldRefresh: false, nextKey }
  }
  const parse = (key: string): Map<number, number> => {
    const map = new Map<number, number>()
    if (!key) return map
    for (const entry of key.split(',')) {
      const [idStr, oversStr] = entry.split(':')
      map.set(Number(idStr), Number(oversStr))
    }
    return map
  }
  const prev = parse(previousKey)
  const next = parse(nextKey)
  for (const [inningsId, overs] of next.entries()) {
    if (overs > (prev.get(inningsId) ?? 0)) {
      return { shouldRefresh: true, nextKey }
    }
  }
  return { shouldRefresh: false, nextKey }
}
