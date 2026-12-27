import { resolveApiUrl } from './config'
import type {
  AskMatchResponse,
  AuthResponse,
  BallsResponse,
  ChatHistoryResponse,
  ChatMessageItem,
  CommentaryItem,
  CommentaryListResponse,
  LeaderboardEntry,
  MatchesResponse,
  PredictionBucket,
  PredictionResponse,
  ScorecardResponse,
  SimulateResponse,
  UserResponse,
} from '../types/api'

export class ApiError extends Error {
  readonly status: number
  readonly detail: string

  constructor(status: number, detail: string) {
    super(detail)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

interface RequestOptions {
  method?: 'GET' | 'POST'
  body?: unknown
  token?: string | null
  signal?: AbortSignal
  onUnauthorized?: () => void
}

function extractErrorDetail(payload: unknown, fallback: string): string {
  if (payload && typeof payload === 'object' && 'detail' in payload) {
    const detail = (payload as { detail: unknown }).detail
    if (typeof detail === 'string' && detail.trim()) {
      return detail
    }
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0]
      if (first && typeof first === 'object' && 'msg' in first) {
        const msg = (first as { msg: unknown }).msg
        if (typeof msg === 'string') return msg
      }
    }
  }
  return fallback
}

async function apiRequest<T>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const headers: Record<string, string> = {}
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json'
  }
  if (options.token) {
    headers['Authorization'] = `Bearer ${options.token}`
  }

  let response: Response
  try {
    const url = resolveApiUrl(path)
    response = await fetch(url, {
      method: options.method ?? 'GET',
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: options.signal,
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw error
    }
    throw new ApiError(0, 'Unable to reach the Krikbuzz Live API server.')
  }

  const contentType = response.headers.get('content-type') ?? ''
  const isJson = contentType.includes('application/json')
  const payload: unknown = isJson ? await response.json().catch(() => null) : null

  if (!response.ok) {
    if (response.status === 401 && options.onUnauthorized) {
      options.onUnauthorized()
    }
    const detail = extractErrorDetail(
      payload,
      `Request failed (${response.status})`,
    )
    throw new ApiError(response.status, detail)
  }

  return payload as T
}

export const api = {
  signup(email: string, password: string, name: string): Promise<AuthResponse> {
    return apiRequest<AuthResponse>('/api/auth/signup', {
      method: 'POST',
      body: { email, password, name },
    })
  },

  login(email: string, password: string): Promise<AuthResponse> {
    return apiRequest<AuthResponse>('/api/auth/login', {
      method: 'POST',
      body: { email, password },
    })
  },

  me(token: string, signal?: AbortSignal): Promise<UserResponse> {
    return apiRequest<UserResponse>('/api/auth/me', { token, signal })
  },

  getMatches(signal?: AbortSignal): Promise<MatchesResponse> {
    return apiRequest<MatchesResponse>('/api/matches', { signal })
  },

  getScorecard(
    matchId: string,
    signal?: AbortSignal,
  ): Promise<ScorecardResponse> {
    return apiRequest<ScorecardResponse>(
      `/api/matches/${encodeURIComponent(matchId)}/scorecard`,
      { signal },
    )
  },

  getBalls(
    matchId: string,
    since = 0,
    signal?: AbortSignal,
  ): Promise<BallsResponse> {
    return apiRequest<BallsResponse>(
      `/api/matches/${encodeURIComponent(matchId)}/balls?since=${since}`,
      { signal },
    )
  },

  simulateBall(
    matchId: string,
    token: string,
    onUnauthorized?: () => void,
  ): Promise<SimulateResponse> {
    return apiRequest<SimulateResponse>(
      `/api/matches/${encodeURIComponent(matchId)}/simulate`,
      { method: 'POST', token, onUnauthorized },
    )
  },

  getChatHistory(
    matchId: string,
    limit = 50,
    signal?: AbortSignal,
  ): Promise<ChatHistoryResponse> {
    return apiRequest<ChatHistoryResponse>(
      `/api/matches/${encodeURIComponent(matchId)}/chat?limit=${limit}`,
      { signal },
    )
  },

  postChatMessage(
    matchId: string,
    text: string,
    token: string,
    onUnauthorized?: () => void,
  ): Promise<ChatMessageItem> {
    return apiRequest<ChatMessageItem>(
      `/api/matches/${encodeURIComponent(matchId)}/chat`,
      { method: 'POST', body: { text }, token, onUnauthorized },
    )
  },

  getCommentary(
    matchId: string,
    since = 0,
    limit = 100,
    signal?: AbortSignal,
  ): Promise<CommentaryListResponse> {
    return apiRequest<CommentaryListResponse>(
      `/api/matches/${encodeURIComponent(matchId)}/commentary?since=${since}&limit=${limit}`,
      { signal },
    )
  },

  getCommentaryForBall(
    matchId: string,
    seq: number,
    signal?: AbortSignal,
  ): Promise<CommentaryItem> {
    return apiRequest<CommentaryItem>(
      `/api/matches/${encodeURIComponent(matchId)}/commentary/${seq}`,
      { signal },
    )
  },

  submitPrediction(
    matchId: string,
    innings: number,
    over: number,
    bucket: PredictionBucket,
    token: string,
    onUnauthorized?: () => void,
  ): Promise<PredictionResponse> {
    return apiRequest<PredictionResponse>(
      `/api/matches/${encodeURIComponent(matchId)}/predictions`,
      {
        method: 'POST',
        body: { innings, over, bucket },
        token,
        onUnauthorized,
      },
    )
  },

  getGlobalLeaderboard(signal?: AbortSignal): Promise<LeaderboardEntry[]> {
    return apiRequest<LeaderboardEntry[]>('/api/leaderboard', { signal })
  },

  getMatchLeaderboard(
    matchId: string,
    signal?: AbortSignal,
  ): Promise<LeaderboardEntry[]> {
    return apiRequest<LeaderboardEntry[]>(
      `/api/matches/${encodeURIComponent(matchId)}/leaderboard`,
      { signal },
    )
  },

  askMatch(
    matchId: string,
    question: string,
    token: string,
    onUnauthorized?: () => void,
  ): Promise<AskMatchResponse> {
    return apiRequest<AskMatchResponse>(
      `/api/matches/${encodeURIComponent(matchId)}/ask`,
      { method: 'POST', body: { question }, token, onUnauthorized },
    )
  },
}
