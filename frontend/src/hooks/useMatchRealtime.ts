import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, api } from '../lib/api'
import {
  createCommentaryPublishCursor,
  mergeCommentaryItems,
} from '../lib/commentaryCursor'
import { shouldRefreshScorecardOnBall } from '../lib/cricket'
import type {
  BallRecord,
  ChatMessageItem,
  CommentaryItem,
  ScorecardResponse,
  WsConnectionState,
  WsIncomingEvent,
} from '../types/api'

function mergeBalls(
  existing: BallRecord[],
  incoming: readonly BallRecord[],
): BallRecord[] {
  const bySeq = new Map<number, BallRecord>()
  for (const ball of existing) bySeq.set(ball.seq, ball)
  let changed = false
  for (const ball of incoming) {
    if (!bySeq.has(ball.seq)) {
      bySeq.set(ball.seq, ball)
      changed = true
    }
  }
  if (!changed && existing.length === bySeq.size) return existing
  return Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq)
}

function mergeChat(
  existing: ChatMessageItem[],
  incoming: readonly ChatMessageItem[],
): ChatMessageItem[] {
  const byId = new Map<number, ChatMessageItem>()
  for (const msg of existing) byId.set(msg.id, msg)
  let changed = false
  for (const msg of incoming) {
    if (!byId.has(msg.id)) {
      byId.set(msg.id, msg)
      changed = true
    }
  }
  if (!changed && existing.length === byId.size) return existing
  return Array.from(byId.values()).sort((a, b) => a.id - b.id)
}

function buildWebSocketUrl(
  matchId: string,
  since: number,
  commentarySince: number,
): string {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const params = new URLSearchParams({
    matchId,
    since: String(since),
    commentarySince: String(commentarySince),
  })
  return `${protocol}//${window.location.host}/ws?${params.toString()}`
}

export interface MatchRealtimeState {
  scorecard: ScorecardResponse | null
  balls: BallRecord[]
  chat: ChatMessageItem[]
  commentary: CommentaryItem[]
  commentaryStatuses: Record<number, CommentaryItem>
  loading: boolean
  error: string | null
  wsState: WsConnectionState
  lastBallSeq: number
  lastCommentaryPublishSeq: number | null
  refreshAll: () => void
  appendChatMessage: (message: ChatMessageItem) => void
  refreshScorecard: () => Promise<void>
}

export function useMatchRealtime(
  matchId: string | null,
  onMatchStructureChange?: () => void,
): MatchRealtimeState {
  const [scorecard, setScorecard] = useState<ScorecardResponse | null>(null)
  const [balls, setBalls] = useState<BallRecord[]>([])
  const [chat, setChat] = useState<ChatMessageItem[]>([])
  const [commentary, setCommentary] = useState<CommentaryItem[]>([])
  const [commentaryStatuses, setCommentaryStatuses] = useState<
    Record<number, CommentaryItem>
  >({})
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [wsState, setWsState] = useState<WsConnectionState>('idle')
  const [reloadTick, setReloadTick] = useState(0)

  const lastBallSeqRef = useRef(0)
  const commentaryCursorRef = useRef(createCommentaryPublishCursor())
  const ballsRef = useRef<BallRecord[]>([])
  const commentaryRef = useRef<CommentaryItem[]>([])
  const scorecardRef = useRef<ScorecardResponse | null>(null)
  const onMatchStructureChangeRef = useRef(onMatchStructureChange)
  onMatchStructureChangeRef.current = onMatchStructureChange

  ballsRef.current = balls
  commentaryRef.current = commentary
  scorecardRef.current = scorecard

  const refreshScorecard = useCallback(async () => {
    if (!matchId) return
    try {
      const next = await api.getScorecard(matchId)
      setScorecard(next)
      if (onMatchStructureChangeRef.current) {
        onMatchStructureChangeRef.current()
      }
    } catch {
      // Non-fatal background refresh; live ball updates remain intact.
    }
  }, [matchId])

  const appendChatMessage = useCallback((message: ChatMessageItem) => {
    setChat((prev) => mergeChat(prev, [message]))
  }, [])

  const refreshAll = useCallback(() => {
    setReloadTick((t) => t + 1)
  }, [])

  useEffect(() => {
    if (!matchId) {
      setScorecard(null)
      setBalls([])
      setChat([])
      setCommentary([])
      setCommentaryStatuses({})
      setError(null)
      setLoading(false)
      setWsState('idle')
      lastBallSeqRef.current = 0
      commentaryCursorRef.current.reset()
      return
    }

    let cancelled = false
    let socket: WebSocket | null = null
    let reconnectTimer: number | null = null
    let pingTimer: number | null = null
    let statusTimer: number | null = null
    let reconnectAttempt = 0
    const controller = new AbortController()

    setLoading(true)
    setError(null)
    setScorecard(null)
    setBalls([])
    setChat([])
    setCommentary([])
    setCommentaryStatuses({})
    lastBallSeqRef.current = 0
    commentaryCursorRef.current.reset()
    setWsState('connecting')

    const clearTimers = () => {
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer)
        reconnectTimer = null
      }
      if (pingTimer !== null) {
        window.clearInterval(pingTimer)
        pingTimer = null
      }
      if (statusTimer !== null) {
        window.clearInterval(statusTimer)
        statusTimer = null
      }
    }

    const connectWs = () => {
      if (cancelled) return
      const url = buildWebSocketUrl(
        matchId,
        lastBallSeqRef.current,
        commentaryCursorRef.current.cursor,
      )
      setWsState(reconnectAttempt > 0 ? 'reconnecting' : 'connecting')
      const ws = new WebSocket(url)
      socket = ws

      ws.onopen = () => {
        if (cancelled) {
          ws.close()
          return
        }
        reconnectAttempt = 0
        setWsState('connected')
        if (pingTimer !== null) window.clearInterval(pingTimer)
        pingTimer = window.setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: 'ping' }))
          }
        }, 25_000)
      }

      ws.onmessage = (event: MessageEvent<string>) => {
        if (cancelled) return
        let parsed: WsIncomingEvent
        try {
          parsed = JSON.parse(event.data) as WsIncomingEvent
        } catch {
          return
        }
        if (!parsed || typeof parsed !== 'object' || !('type' in parsed)) {
          return
        }

        if (parsed.type === 'ball') {
          if (parsed.match_id !== matchId) return
          const isNew = !ballsRef.current.some((b) => b.seq === parsed.seq)
          if (parsed.seq > lastBallSeqRef.current) {
            lastBallSeqRef.current = parsed.seq
          }
          if (!isNew) return
          const nextBalls = mergeBalls(ballsRef.current, [parsed])
          ballsRef.current = nextBalls
          setBalls(nextBalls)
          if (
            shouldRefreshScorecardOnBall(parsed, nextBalls, scorecardRef.current)
          ) {
            void refreshScorecard()
          }
        } else if (parsed.type === 'chat') {
          if (parsed.match_id !== matchId) return
          const msg: ChatMessageItem = {
            id: parsed.message_id,
            match_id: parsed.match_id,
            display_name: parsed.display_name,
            text: parsed.text,
            created_at: parsed.created_at,
          }
          setChat((prev) => mergeChat(prev, [msg]))
        } else if (parsed.type === 'commentary') {
          if (parsed.match_id !== matchId) return
          // Advance the contiguous replay cursor strictly from WebSocket events.
          commentaryCursorRef.current.record(parsed.publish_seq)
          setCommentary((prev) => mergeCommentaryItems(prev, [parsed]))
          setCommentaryStatuses((prev) => {
            if (!(parsed.seq in prev)) return prev
            const next = { ...prev }
            delete next[parsed.seq]
            return next
          })
        }
      }

      ws.onerror = () => {
        if (!cancelled) {
          setWsState('error')
        }
      }

      ws.onclose = () => {
        if (pingTimer !== null) {
          window.clearInterval(pingTimer)
          pingTimer = null
        }
        if (cancelled) return
        setWsState('reconnecting')
        const delayMs = Math.min(15_000, 1000 * 2 ** reconnectAttempt)
        reconnectAttempt += 1
        reconnectTimer = window.setTimeout(connectWs, delayMs)
      }
    }

    const pollRecentPendingCommentary = async () => {
      if (cancelled) return
      const completedSeqs = new Set(commentaryRef.current.map((c) => c.seq))
      const pendingTargets = ballsRef.current
        .filter((b) => !completedSeqs.has(b.seq))
        .slice(-5)
      if (pendingTargets.length === 0) return

      const updates: CommentaryItem[] = []
      for (const ball of pendingTargets) {
        if (cancelled) return
        try {
          const item = await api.getCommentaryForBall(
            matchId,
            ball.seq,
            controller.signal,
          )
          updates.push(item)
        } catch {
          // 404 or transient error; leave untouched.
        }
      }
      if (cancelled || updates.length === 0) return

      const completed = updates.filter((u) => u.status === 'completed')
      if (completed.length > 0) {
        // Do NOT advance the WebSocket replay cursor from polled REST responses.
        setCommentary((prev) => mergeCommentaryItems(prev, completed))
      }
      setCommentaryStatuses((prev) => {
        const next = { ...prev }
        for (const item of updates) {
          if (item.status === 'completed') {
            delete next[item.seq]
          } else {
            next[item.seq] = item
          }
        }
        return next
      })
    }

    Promise.all([
      api.getScorecard(matchId, controller.signal),
      api.getBalls(matchId, 0, controller.signal),
      api.getChatHistory(matchId, 50, controller.signal),
      api.getCommentary(matchId, 0, 100, controller.signal),
    ])
      .then(([sc, ballsRes, chatRes, commRes]) => {
        if (cancelled) return
        setScorecard(sc)
        setBalls(ballsRes.balls)
        lastBallSeqRef.current = ballsRes.balls.reduce(
          (max, b) => Math.max(max, b.seq),
          0,
        )
        setChat(chatRes.messages)
        // Populate initial UI from REST, but keep WebSocket commentarySince=0
        // so out-of-order completions beyond this ball-seq page are never skipped.
        setCommentary((prev) => mergeCommentaryItems(prev, commRes.commentary))
        setLoading(false)
        connectWs()
        statusTimer = window.setInterval(() => {
          void pollRecentPendingCommentary()
        }, 5000)
        void pollRecentPendingCommentary()
      })
      .catch((err: unknown) => {
        if (cancelled || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        const message =
          err instanceof ApiError ? err.detail : 'Failed to load match data.'
        setError(message)
        setLoading(false)
        setWsState('error')
      })

    return () => {
      cancelled = true
      controller.abort()
      clearTimers()
      if (socket) {
        socket.onclose = null
        socket.close()
      }
    }
  }, [matchId, reloadTick, refreshScorecard])

  return {
    scorecard,
    balls,
    chat,
    commentary,
    commentaryStatuses,
    loading,
    error,
    wsState,
    lastBallSeq: lastBallSeqRef.current,
    lastCommentaryPublishSeq: commentaryCursorRef.current.cursor,
    refreshAll,
    appendChatMessage,
    refreshScorecard,
  }
}
