import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react'
import type { ReactNode } from 'react'
import { ApiError, api } from '../lib/api'
import type { UserResponse } from '../types/api'

const TOKEN_STORAGE_KEY = 'krikbuzz_access_token'

interface AuthContextValue {
  user: UserResponse | null
  token: string | null
  loading: boolean
  sessionMessage: string | null
  clearSessionMessage: () => void
  login: (email: string, password: string) => Promise<void>
  signup: (email: string, password: string, name: string) => Promise<void>
  logout: () => void
  handleUnauthorized: () => void
}

const AuthContext = createContext<AuthContextValue | null>(null)

function readStoredToken(): string | null {
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE_KEY)
  } catch {
    return null
  }
}

function writeStoredToken(token: string | null): void {
  try {
    if (token) {
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token)
    } else {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY)
    }
  } catch {
    // Ignore storage errors in restricted contexts.
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(() => readStoredToken())
  const [user, setUser] = useState<UserResponse | null>(null)
  const [loading, setLoading] = useState<boolean>(() => readStoredToken() !== null)
  const [sessionMessage, setSessionMessage] = useState<string | null>(null)

  const clearAuth = useCallback((message: string | null = null) => {
    writeStoredToken(null)
    setToken(null)
    setUser(null)
    setSessionMessage(message)
  }, [])

  const handleUnauthorized = useCallback(() => {
    clearAuth('Your session expired. Please sign in again.')
  }, [clearAuth])

  useEffect(() => {
    if (!token) {
      setLoading(false)
      return
    }
    const controller = new AbortController()
    let active = true
    setLoading(true)

    api
      .me(token, controller.signal)
      .then((me) => {
        if (active) {
          setUser(me)
          setLoading(false)
        }
      })
      .catch((error: unknown) => {
        if (!active || (error instanceof DOMException && error.name === 'AbortError')) {
          return
        }
        if (error instanceof ApiError && error.status === 401) {
          clearAuth('Your session expired. Please sign in again.')
        }
        setLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [token, clearAuth])

  const login = useCallback(async (email: string, password: string) => {
    const result = await api.login(email, password)
    writeStoredToken(result.access_token)
    setToken(result.access_token)
    setUser(result.user)
    setSessionMessage(null)
  }, [])

  const signup = useCallback(
    async (email: string, password: string, name: string) => {
      const result = await api.signup(email, password, name)
      writeStoredToken(result.access_token)
      setToken(result.access_token)
      setUser(result.user)
      setSessionMessage(null)
    },
    [],
  )

  const logout = useCallback(() => {
    clearAuth(null)
  }, [clearAuth])

  const clearSessionMessage = useCallback(() => {
    setSessionMessage(null)
  }, [])

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      token,
      loading,
      sessionMessage,
      clearSessionMessage,
      login,
      signup,
      logout,
      handleUnauthorized,
    }),
    [
      user,
      token,
      loading,
      sessionMessage,
      clearSessionMessage,
      login,
      signup,
      logout,
      handleUnauthorized,
    ],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) {
    throw new Error('useAuth must be used inside AuthProvider')
  }
  return ctx
}
