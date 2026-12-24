import assert from 'node:assert/strict'
import test from 'node:test'
import {
  createCommentaryPublishCursor,
  mergeCommentaryItems,
} from '../src/lib/commentaryCursor.ts'
import type { CommentaryItem } from '../src/types/api.ts'

function makeItem(seq: number, publishSeq: number): CommentaryItem {
  return {
    id: seq,
    match_id: 'demo',
    ball_id: seq,
    seq,
    innings_id: 1,
    over_number: Math.floor((seq - 1) / 6),
    delivery_number: ((seq - 1) % 6) + 1,
    status: 'completed',
    text: `Commentary for ball ${seq} (pub ${publishSeq})`,
    model: 'gemini-3.5-flash-lite',
    publish_seq: publishSeq,
    completed_at: '2026-12-23T12:00:00+00:00',
  }
}

test('120 out-of-order commentary records replay without gaps after reconnect', () => {
  const total = 120
  // Build deterministic out-of-order publish_seq mapping so balls 101..120
  // receive lower publish_seq values interleaved with balls 1..100.
  const allRecords: CommentaryItem[] = []
  let nextPublishSeq = 1
  // First publish balls 1..80
  for (let seq = 1; seq <= 80; seq += 1) {
    allRecords.push(makeItem(seq, nextPublishSeq++))
  }
  // Balls 101..120 complete BEFORE balls 81..100 (e.g. retries delayed 81..100)
  for (let seq = 101; seq <= total; seq += 1) {
    allRecords.push(makeItem(seq, nextPublishSeq++))
  }
  // Finally balls 81..100 finish last (publish_seq 101..120)
  for (let seq = 81; seq <= 100; seq += 1) {
    allRecords.push(makeItem(seq, nextPublishSeq++))
  }
  assert.equal(allRecords.length, total)

  // Server REST page returns first 100 ball sequences ordered by ball seq.
  const restPage = allRecords
    .slice()
    .sort((a, b) => a.seq - b.seq)
    .slice(0, 100)
  const restMaxPublish = Math.max(
    ...restPage.map((item) => item.publish_seq ?? 0),
  )
  // Confirm the exact bug condition: REST page max publish_seq is 120 even
  // though balls 101..120 (publish_seq 81..100) are NOT in the REST page!
  assert.equal(restMaxPublish, 120)

  // Initial client state mirrors useMatchRealtime:
  // populate UI from REST, but keep WS cursor at 0.
  const cursor = createCommentaryPublishCursor()
  let commentary = mergeCommentaryItems([], restPage)
  assert.equal(commentary.length, 100)
  assert.equal(cursor.cursor, 0)

  // Polled REST response for ball 105 updates UI only; MUST NOT advance WS cursor.
  const polledBall105 = allRecords.find((item) => item.seq === 105)
  assert.ok(polledBall105)
  commentary = mergeCommentaryItems(commentary, [polledBall105])
  assert.equal(cursor.cursor, 0)

  // Helper simulating server WebSocket replay ordered by publish_seq > since.
  const byPublishSeq = allRecords
    .slice()
    .sort((a, b) => (a.publish_seq ?? 0) - (b.publish_seq ?? 0))
  const serverReplaySince = (since: number): CommentaryItem[] =>
    byPublishSeq.filter((item) => (item.publish_seq ?? 0) > since)

  // First WebSocket connection starts at commentarySince=0.
  // Receive 1..50 in order, then 55..70 out of order (gap at 51..54), then drop!
  const firstStream = serverReplaySince(cursor.cursor)
  assert.equal(firstStream.length, 120)
  for (const item of firstStream) {
    const pub = item.publish_seq ?? 0
    if (pub <= 50 || (pub >= 55 && pub <= 70)) {
      cursor.record(pub)
      commentary = mergeCommentaryItems(commentary, [item])
    }
  }
  // Cursor MUST stop at 50 (the contiguous prefix), NOT jump to 70!
  assert.equal(cursor.cursor, 50)

  // Simulate duplicate delivery of publish_seq 49 and 50.
  cursor.record(49)
  cursor.record(50)
  assert.equal(cursor.cursor, 50)

  // Reconnect using the contiguous cursor (50) and consume all replayed events.
  const reconnectStream = serverReplaySince(cursor.cursor)
  assert.equal(reconnectStream[0]?.publish_seq, 51)
  for (const item of reconnectStream) {
    cursor.record(item.publish_seq)
    commentary = mergeCommentaryItems(commentary, [item])
  }

  // Every single one of the 120 records must be present with zero gaps or duplicates.
  assert.equal(cursor.cursor, total)
  assert.equal(commentary.length, total)
  assert.deepEqual(
    commentary.map((item) => item.seq),
    Array.from({ length: total }, (_, idx) => idx + 1),
  )
  assert.deepEqual(
    new Set(commentary.map((item) => item.publish_seq)).size,
    total,
  )
})

test('cursor holds at gap boundary until out-of-order deliveries fill in', () => {
  const cursor = createCommentaryPublishCursor()
  assert.equal(cursor.cursor, 0)
  assert.equal(cursor.record(null), 0)
  assert.equal(cursor.record(3), 0)
  assert.equal(cursor.record(2), 0)
  assert.equal(cursor.record(1), 3)
  cursor.reset()
  assert.equal(cursor.cursor, 0)
})
