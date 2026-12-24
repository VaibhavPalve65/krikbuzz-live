import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { useAuth } from '../hooks/useAuth'
import { ApiError, api } from '../lib/api'
import type { AskMatchResponse } from '../types/api'

interface AskMatchPanelProps {
  matchId: string
  onOpenAuth: (mode: 'login' | 'signup') => void
}

const SUGGESTIONS = [
  'What is the current score and run rate?',
  'How many wickets have fallen?',
  'Who has conceded the most runs?',
  'Which over had the highest runs?',
]

export function AskMatchPanel({ matchId, onOpenAuth }: AskMatchPanelProps) {
  const { user, token, handleUnauthorized } = useAuth()
  const userId = user?.id ?? null
  const [question, setQuestion] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [history, setHistory] = useState<AskMatchResponse[]>([])
  const sessionKeyRef = useRef(0)

  useEffect(() => {
    sessionKeyRef.current += 1
    setHistory([])
    setError(null)
    setQuestion('')
    setSubmitting(false)
  }, [matchId, userId])

  const submitQuestion = async (text: string) => {
    const trimmed = text.trim()
    if (!trimmed) {
      setError('Please enter a question about this match.')
      return
    }
    if (!token) {
      onOpenAuth('login')
      return
    }
    const requestKey = sessionKeyRef.current
    setSubmitting(true)
    setError(null)
    try {
      const response = await api.askMatch(
        matchId,
        trimmed,
        token,
        handleUnauthorized,
      )
      if (sessionKeyRef.current !== requestKey) return
      setHistory((prev) => [response, ...prev.slice(0, 9)])
      setQuestion('')
    } catch (err) {
      if (sessionKeyRef.current !== requestKey) return
      if (err instanceof ApiError) {
        if (err.status === 429) {
          setError('Rate limit reached (10 questions per 60 seconds). Please wait a moment.')
        } else if (err.status === 503) {
          setError('AI Match Analyst is currently unavailable. Please try again later.')
        } else {
          setError(err.detail)
        }
      } else {
        setError('Could not submit question.')
      }
    } finally {
      if (sessionKeyRef.current === requestKey) {
        setSubmitting(false)
      }
    }
  }

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    void submitQuestion(question)
  }

  return (
    <div className="panel">
      <div className="panel-header">
        <h2 className="panel-title">Ask Match</h2>
        <span className="model-tag">Grounded Q&amp;A</span>
      </div>
      <div className="panel-body form-stack">
        {!user ? (
          <div className="alert info">
            Sign in as a fan or admin to ask grounded questions about this match.
            <div style={{ marginTop: '0.55rem' }}>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => onOpenAuth('login')}
              >
                Sign In to Ask
              </button>
            </div>
          </div>
        ) : (
          <form className="form-stack" onSubmit={handleSubmit}>
            <div className="field">
              <label htmlFor="ask-question">Ask strictly from persisted match data</label>
              <textarea
                id="ask-question"
                className="textarea"
                maxLength={500}
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="e.g. What is the score after over 2?"
                disabled={submitting}
              />
            </div>

            <div className="chip-row">
              {SUGGESTIONS.map((item) => (
                <button
                  key={item}
                  type="button"
                  className="suggest-chip"
                  disabled={submitting}
                  onClick={() => void submitQuestion(item)}
                >
                  {item}
                </button>
              ))}
            </div>

            <div className="form-footer">
              <span className="model-tag tabular">{question.length} / 500</span>
              <button
                type="submit"
                className="btn btn-primary btn-sm"
                disabled={submitting || !question.trim()}
              >
                {submitting ? 'Analyzing…' : 'Ask Match'}
              </button>
            </div>
          </form>
        )}

        {error && (
          <div className="alert error" role="alert">
            {error}
          </div>
        )}

        {history.length === 0 ? (
          <div className="empty-state compact">
            <p>Answers include a grounding badge, snapshot sequence, and verified citations.</p>
          </div>
        ) : (
          <div className="feed-list">
            {history.map((item, idx) => (
              <article key={`${item.answered_at}-${idx}`} className="answer-card">
                <div className="answer-head">
                  <span className={`grounded-badge ${item.grounded ? 'yes' : 'no'}`}>
                    {item.grounded ? 'Grounded' : 'Ungrounded'}
                  </span>
                  <span className="model-tag tabular">
                    seq ≤ {item.snapshot_seq} · {item.model}
                  </span>
                </div>
                <p className="answer-q">
                  <strong>Q:</strong> {item.question}
                </p>
                <p className="answer-body">{item.answer}</p>
                {item.citations.length > 0 && (
                  <div className="citation-list" aria-label="Citations">
                    {item.citations.map((citation, cIdx) => (
                      <span
                        key={`${citation.kind}-${citation.ref}-${cIdx}`}
                        className="citation-pill"
                      >
                        {citation.kind}: {citation.ref}
                      </span>
                    ))}
                  </div>
                )}
              </article>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
