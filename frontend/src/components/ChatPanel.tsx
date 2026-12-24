import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { useAuth } from '../hooks/useAuth'
import { ApiError, api } from '../lib/api'
import { formatShortTime } from '../lib/cricket'
import type { ChatMessageItem } from '../types/api'

interface ChatPanelProps {
  matchId: string
  messages: ChatMessageItem[]
  onMessageSent: (message: ChatMessageItem) => void
  onOpenAuth: (mode: 'login' | 'signup') => void
}

export function ChatPanel({
  matchId,
  messages,
  onMessageSent,
  onOpenAuth,
}: ChatPanelProps) {
  const { user, token, handleUnauthorized } = useAuth()
  const [text, setText] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const endRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  }, [messages.length])

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const trimmed = text.trim()
    if (!trimmed) {
      setError('Message cannot be empty.')
      return
    }
    if (!token) {
      onOpenAuth('login')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      const sent = await api.postChatMessage(
        matchId,
        trimmed,
        token,
        handleUnauthorized,
      )
      onMessageSent(sent)
      setText('')
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 429) {
          setError('Chat rate limit exceeded (5 messages per 10 seconds).')
        } else if (err.status === 422) {
          setError(`Message rejected by moderation: ${err.detail}`)
        } else if (err.status === 503) {
          setError('Moderation service unavailable. Message was not sent.')
        } else if (err.status === 403) {
          setError('Only fan accounts can post chat messages.')
        } else {
          setError(err.detail)
        }
      } else {
        setError('Unable to send message.')
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="panel">
      <div className="panel-header">
        <h2 className="panel-title">Fan Chat</h2>
        <span className="model-tag tabular">{messages.length} msgs</span>
      </div>

      <div className="panel-body form-stack">
        <div className="chat-list" aria-live="polite">
          {messages.length === 0 ? (
            <div className="empty-state" style={{ padding: '1rem 0.5rem' }}>
              <p>No approved chat messages yet. Start the conversation.</p>
            </div>
          ) : (
            messages.map((msg) => (
              <div key={msg.id} className="chat-bubble">
                <div className="chat-head">
                  <span className="chat-author">{msg.display_name}</span>
                  <span className="chat-time tabular">
                    {formatShortTime(msg.created_at)}
                  </span>
                </div>
                <p className="chat-text">{msg.text}</p>
              </div>
            ))
          )}
          <div ref={endRef} />
        </div>

        {error && (
          <div className="alert error" role="alert">
            {error}
          </div>
        )}

        {!user ? (
          <div className="alert info">
            Sign in with a fan account to join moderated live chat.
            <div style={{ marginTop: '0.5rem' }}>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => onOpenAuth('login')}
              >
                Sign In
              </button>
            </div>
          </div>
        ) : user.role !== 'fan' ? (
          <div className="alert info">
            Signed in as <strong>admin</strong>. Chat posting is restricted to fan
            accounts by the backend API.
          </div>
        ) : (
          <form className="form-stack" onSubmit={(e) => void handleSubmit(e)}>
            <div className="input-row">
              <input
                type="text"
                className="input"
                maxLength={4000}
                value={text}
                onChange={(e) => setText(e.target.value)}
                placeholder="Share a reaction (AI moderated)…"
                disabled={submitting}
                aria-label="Chat message"
              />
              <button
                type="submit"
                className="btn btn-primary btn-sm"
                disabled={submitting || !text.trim()}
              >
                {submitting ? 'Sending…' : 'Send'}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  )
}
