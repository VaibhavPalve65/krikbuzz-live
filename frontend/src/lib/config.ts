export interface RuntimeConfigOptions {
  apiBaseUrl?: string
  wsBaseUrl?: string
  isProd?: boolean
  pageProtocol?: string
  pageHost?: string
}

const LOCALHOST_HOSTNAMES = new Set([
  'localhost',
  '127.0.0.1',
  '::1',
  '[::1]',
  '0.0.0.0',
])

function readRuntimeEnv(options?: RuntimeConfigOptions): {
  apiBaseUrl: string
  wsBaseUrl: string
  isProd: boolean
  pageProtocol: string
  pageHost: string
} {
  const hasImportMeta =
    typeof import.meta !== 'undefined' &&
    typeof import.meta.env === 'object' &&
    import.meta.env !== null
  const envApi =
    options?.apiBaseUrl ??
    (hasImportMeta ? import.meta.env.VITE_API_BASE_URL ?? '' : '')
  const envWs =
    options?.wsBaseUrl ??
    (hasImportMeta ? import.meta.env.VITE_WS_BASE_URL ?? '' : '')
  const isProd =
    options?.isProd ?? (hasImportMeta ? Boolean(import.meta.env.PROD) : false)
  const hasWindow = typeof window !== 'undefined'
  const pageProtocol =
    options?.pageProtocol ?? (hasWindow ? window.location.protocol : 'http:')
  const pageHost = options?.pageHost ?? (hasWindow ? window.location.host : '')

  return {
    apiBaseUrl: envApi.trim(),
    wsBaseUrl: envWs.trim(),
    isProd,
    pageProtocol,
    pageHost,
  }
}

function normalizeUrl(raw: string, label: string, isProd: boolean): URL {
  let parsed: URL
  try {
    parsed = new URL(raw)
  } catch {
    throw new Error(`${label} must be a valid absolute URL.`)
  }
  if (isProd && LOCALHOST_HOSTNAMES.has(parsed.hostname.toLowerCase())) {
    throw new Error(`${label} must not point to localhost in production builds.`)
  }
  return parsed
}

function stripTrailingSlashes(value: string): string {
  return value.replace(/\/+$/, '')
}

/**
 * Resolve a backend API path (e.g. `/api/matches`) using VITE_API_BASE_URL.
 * When unset, keeps the relative path so Vite's dev proxy or a same-origin
 * production reverse proxy handles routing without hardcoded URLs.
 */
export function resolveApiUrl(
  path: string,
  options?: RuntimeConfigOptions,
): string {
  const { apiBaseUrl, isProd, pageProtocol } = readRuntimeEnv(options)
  const normalizedPath = path.startsWith('/') ? path : `/${path}`
  if (!apiBaseUrl) {
    return normalizedPath
  }

  const parsed = normalizeUrl(apiBaseUrl, 'VITE_API_BASE_URL', isProd)
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('VITE_API_BASE_URL must use http:// or https://.')
  }
  if (isProd && pageProtocol === 'https:' && parsed.protocol === 'http:') {
    parsed.protocol = 'https:'
  }

  const base = stripTrailingSlashes(parsed.toString())
  return `${base}${normalizedPath}`
}

/**
 * Resolve the match WebSocket URL using VITE_WS_BASE_URL (or deriving from
 * VITE_API_BASE_URL when only the API URL is configured).
 * Always upgrades to `wss://` when running over HTTPS.
 */
export function resolveWebSocketUrl(
  matchId: string,
  since: number,
  commentarySince: number,
  options?: RuntimeConfigOptions,
): string {
  const { apiBaseUrl, wsBaseUrl, isProd, pageProtocol, pageHost } =
    readRuntimeEnv(options)
  const params = new URLSearchParams({
    matchId,
    since: String(since),
    commentarySince: String(commentarySince),
  })

  if (wsBaseUrl) {
    const parsed = normalizeUrl(wsBaseUrl, 'VITE_WS_BASE_URL', isProd)
    if (parsed.protocol === 'https:' || parsed.protocol === 'wss:') {
      parsed.protocol = 'wss:'
    } else if (parsed.protocol === 'http:' || parsed.protocol === 'ws:') {
      parsed.protocol = pageProtocol === 'https:' ? 'wss:' : 'ws:'
    } else {
      throw new Error('VITE_WS_BASE_URL must use ws://, wss://, http://, or https://.')
    }
    const cleanPath = stripTrailingSlashes(parsed.pathname)
    const wsPath = cleanPath.endsWith('/ws') ? cleanPath : `${cleanPath}/ws`
    return `${parsed.protocol}//${parsed.host}${wsPath}?${params.toString()}`
  }

  if (apiBaseUrl) {
    const parsed = normalizeUrl(apiBaseUrl, 'VITE_API_BASE_URL', isProd)
    const wsProtocol =
      parsed.protocol === 'https:' || pageProtocol === 'https:' ? 'wss:' : 'ws:'
    const cleanPath = stripTrailingSlashes(parsed.pathname)
    return `${wsProtocol}//${parsed.host}${cleanPath}/ws?${params.toString()}`
  }

  if (!pageHost) {
    throw new Error('Unable to determine WebSocket host.')
  }
  const hostname = pageHost.split(':')[0]?.toLowerCase() ?? ''
  if (isProd && LOCALHOST_HOSTNAMES.has(hostname)) {
    throw new Error(
      'VITE_WS_BASE_URL or VITE_API_BASE_URL must be configured for production builds.',
    )
  }
  const protocol = pageProtocol === 'https:' ? 'wss:' : 'ws:'
  return `${protocol}//${pageHost}/ws?${params.toString()}`
}
