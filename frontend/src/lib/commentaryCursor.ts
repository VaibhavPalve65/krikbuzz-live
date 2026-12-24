import type { CommentaryItem } from '../types/api'

export interface CommentaryPublishCursor {
  readonly cursor: number
  record: (publishSeq: number | null) => number
  reset: () => void
}

/**
 * Tracks a strictly contiguous prefix of commentary publish_seq values
 * received over WebSocket.
 *
 * Out-of-order events are buffered in `received` so the reconnect cursor never
 * advances past a missing publish_seq.
 */
export function createCommentaryPublishCursor(): CommentaryPublishCursor {
  let contiguous = 0
  const received = new Set<number>()

  return {
    get cursor(): number {
      return contiguous
    },
    record(publishSeq: number | null): number {
      if (
        publishSeq === null ||
        !Number.isInteger(publishSeq) ||
        publishSeq <= contiguous
      ) {
        return contiguous
      }
      received.add(publishSeq)
      while (received.has(contiguous + 1)) {
        received.delete(contiguous + 1)
        contiguous += 1
      }
      return contiguous
    },
    reset(): void {
      contiguous = 0
      received.clear()
    },
  }
}

export function mergeCommentaryItems(
  existing: CommentaryItem[],
  incoming: readonly CommentaryItem[],
): CommentaryItem[] {
  const bySeq = new Map<number, CommentaryItem>()
  for (const item of existing) bySeq.set(item.seq, item)
  let changed = false
  for (const item of incoming) {
    const prev = bySeq.get(item.seq)
    if (
      !prev ||
      prev.status !== item.status ||
      prev.text !== item.text ||
      prev.publish_seq !== item.publish_seq
    ) {
      bySeq.set(item.seq, item)
      changed = true
    }
  }
  if (!changed && existing.length === bySeq.size) return existing
  return Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq)
}
