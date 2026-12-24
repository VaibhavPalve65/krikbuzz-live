export type UserRole = 'fan' | 'admin'

export interface UserResponse {
  id: string
  email: string
  name: string
  role: UserRole
}

export interface AuthResponse {
  access_token: string
  token_type: string
  user: UserResponse
}

export interface InningsSummary {
  id: number
  innings_number: number
  batting_team: string
  bowling_team: string
  status: string
}

export interface MatchSummary {
  id: string
  name: string
  status: string
  innings: InningsSummary[]
}

export interface MatchesResponse {
  matches: MatchSummary[]
}

export interface BallRecord {
  id: number
  match_id: string
  innings_id: number
  batter_id: number
  bowler_id: number
  dismissed_player_id: number | null
  seq: number
  over_number: number
  delivery_number: number
  batter_runs: number
  extra_runs: number
  extra_type: 'wide' | 'no_ball' | 'bye' | 'leg_bye' | null
  total_runs: number
  is_legal: boolean
  wicket_type: string | null
  created_at: string
}

export interface BallsResponse {
  balls: BallRecord[]
}

export interface ScorecardInnings {
  id: number
  innings_number: number
  batting_team: string
  bowling_team: string
  status: string
  score: number
  wickets: number
  legal_balls: number
  overs: string
  run_rate: number
}

export interface ScorecardResponse {
  match_id: string
  name: string
  status: string
  innings: ScorecardInnings[]
}

export interface SimulateResponse {
  status: string
  match_id: string
}

export interface ChatMessageItem {
  id: number
  match_id: string
  display_name: string
  text: string
  created_at: string
}

export interface ChatHistoryResponse {
  messages: ChatMessageItem[]
}

export type CommentaryStatus = 'pending' | 'processing' | 'completed' | 'failed'

export interface CommentaryItem {
  id: number
  match_id: string
  ball_id: number
  seq: number
  innings_id: number
  over_number: number
  delivery_number: number
  status: CommentaryStatus
  text: string | null
  model: string | null
  publish_seq: number | null
  completed_at: string | null
}

export interface CommentaryListResponse {
  commentary: CommentaryItem[]
}

export type PredictionBucket = '0-5' | '6-10' | '11+'

export interface PredictionResponse {
  id: number
  match_id: string
  innings_number: number
  over_number: number
  bucket: PredictionBucket
  points: number
  created_at: string
  scored_at: string | null
}

export interface LeaderboardEntry {
  rank: number
  name: string
  total_points: number
  correct_predictions: number
  total_settled_predictions: number
}

export interface Citation {
  kind: 'match' | 'innings' | 'player' | 'over' | 'ball' | string
  ref: string
}

export interface AskMatchResponse {
  match_id: string
  question: string
  answer: string
  grounded: boolean
  snapshot_seq: number
  citations: Citation[]
  model: string
  answered_at: string
}

export interface WsBallEvent extends BallRecord {
  type: 'ball'
}

export interface WsChatEvent {
  type: 'chat'
  id: number
  message_id: number
  match_id: string
  display_name: string
  text: string
  created_at: string
}

export interface WsCommentaryEvent extends CommentaryItem {
  type: 'commentary'
  commentary_id: number
  created_at: string
}

export interface WsHeartbeatEvent {
  type: 'heartbeat'
  match_id: string
  seq: number
}

export interface WsPongEvent {
  type: 'pong'
  match_id: string
  seq: number
}

export interface WsErrorEvent {
  type: 'error'
  match_id: string
  seq: number
  detail: string
}

export type WsIncomingEvent =
  | WsBallEvent
  | WsChatEvent
  | WsCommentaryEvent
  | WsHeartbeatEvent
  | WsPongEvent
  | WsErrorEvent

export type WsConnectionState =
  | 'idle'
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'disconnected'
  | 'error'
