import type { BallRecord, CommentaryItem } from '../types/api'
import { ballChipLabel } from '../lib/cricket'

interface CommentaryPanelProps {
  balls: BallRecord[]
  commentary: CommentaryItem[]
  commentaryStatuses: Record<number, CommentaryItem>
}

export function CommentaryPanel({
  balls,
  commentary,
  commentaryStatuses,
}: CommentaryPanelProps) {
  const completedBySeq = new Map<number, CommentaryItem>()
  for (const item of commentary) {
    completedBySeq.set(item.seq, item)
  }

  // Merge latest balls with completed commentary so pending/failed states show cleanly.
  const entries = balls
    .slice()
    .sort((a, b) => b.seq - a.seq)
    .slice(0, 60)
    .map((ball) => ({
      ball,
      completed: completedBySeq.get(ball.seq) ?? null,
      statusItem: commentaryStatuses[ball.seq] ?? null,
    }))

  return (
    <section className="panel" aria-label="AI Ball-by-Ball Commentary">
      <div className="panel-header">
        <h2 className="panel-title">AI Commentary</h2>
        <span className="model-tag tabular">
          {commentary.length} / {balls.length} balls
        </span>
      </div>

      <div className="panel-body">
        {entries.length === 0 ? (
          <div className="empty-state">
            <p>AI ball-by-ball commentary will appear here as deliveries are bowled.</p>
          </div>
        ) : (
          <div className="feed-list">
            {entries.map(({ ball, completed, statusItem }) => {
              const chip = ballChipLabel(ball)
              const status = completed
                ? 'completed'
                : statusItem?.status ?? 'pending'
              return (
                <article
                  key={ball.seq}
                  className={`commentary-item${status !== 'completed' ? ` ${status}` : ''}`}
                >
                  <div className="commentary-meta">
                    <div className="commentary-ball-meta">
                      <span className={`ball-chip sm ${chip.variant}`}>
                        {chip.label}
                      </span>
                      <span className="over-tag">
                        {ball.over_number}.{ball.delivery_number}
                      </span>
                      <span className="model-tag">seq #{ball.seq}</span>
                    </div>
                    {completed ? (
                      <span className="model-tag">{completed.model ?? 'ai'}</span>
                    ) : (
                      <span className={`comm-status ${status}`}>{status}</span>
                    )}
                  </div>

                  {completed?.text ? (
                    <p className="commentary-text">{completed.text}</p>
                  ) : status === 'failed' ? (
                    <p className="commentary-text" style={{ color: '#fca5a5' }}>
                      Commentary generation failed for this delivery.
                    </p>
                  ) : (
                    <p className="commentary-text" style={{ color: 'var(--text-muted)' }}>
                      {status === 'processing'
                        ? 'Generating AI commentary…'
                        : 'Queued for asynchronous AI commentary…'}
                    </p>
                  )}
                </article>
              )
            })}
          </div>
        )}
      </div>
    </section>
  )
}
