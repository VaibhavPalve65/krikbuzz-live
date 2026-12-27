import assert from 'node:assert/strict'
import test from 'node:test'
import { resolveApiUrl, resolveWebSocketUrl } from '../src/lib/config.ts'

test('dev mode without env vars preserves relative Vite proxy URLs', () => {
  const apiUrl = resolveApiUrl('/api/matches', {
    apiBaseUrl: '',
    wsBaseUrl: '',
    isProd: false,
    pageProtocol: 'http:',
    pageHost: 'localhost:5173',
  })
  assert.equal(apiUrl, '/api/matches')

  const wsUrl = resolveWebSocketUrl('demo', 5, 2, {
    apiBaseUrl: '',
    wsBaseUrl: '',
    isProd: false,
    pageProtocol: 'http:',
    pageHost: 'localhost:5173',
  })
  assert.equal(wsUrl, 'ws://localhost:5173/ws?matchId=demo&since=5&commentarySince=2')
})

test('production uses VITE_API_BASE_URL and derives secure WSS when VITE_WS_BASE_URL is omitted', () => {
  const apiUrl = resolveApiUrl('/api/matches/demo/scorecard', {
    apiBaseUrl: 'https://api.example.com/',
    wsBaseUrl: '',
    isProd: true,
    pageProtocol: 'https:',
    pageHost: 'app.example.com',
  })
  assert.equal(apiUrl, 'https://api.example.com/api/matches/demo/scorecard')

  const wsUrl = resolveWebSocketUrl('demo', 0, 0, {
    apiBaseUrl: 'https://api.example.com/',
    wsBaseUrl: '',
    isProd: true,
    pageProtocol: 'https:',
    pageHost: 'app.example.com',
  })
  assert.equal(wsUrl, 'wss://api.example.com/ws?matchId=demo&since=0&commentarySince=0')
})

test('explicit VITE_WS_BASE_URL avoids double /ws and upgrades ws:// to wss:// on HTTPS', () => {
  const withPath = resolveWebSocketUrl('demo', 1, 0, {
    apiBaseUrl: 'https://api.example.com',
    wsBaseUrl: 'wss://ws.example.com/ws/',
    isProd: true,
    pageProtocol: 'https:',
    pageHost: 'app.example.com',
  })
  assert.equal(withPath, 'wss://ws.example.com/ws?matchId=demo&since=1&commentarySince=0')

  const upgraded = resolveWebSocketUrl('demo', 1, 0, {
    apiBaseUrl: 'https://api.example.com',
    wsBaseUrl: 'ws://ws.example.com',
    isProd: true,
    pageProtocol: 'https:',
    pageHost: 'app.example.com',
  })
  assert.equal(upgraded, 'wss://ws.example.com/ws?matchId=demo&since=1&commentarySince=0')
})

test('HTTPS page never returns ws:// for explicit http://, ws://, or wss:// VITE_WS_BASE_URL', () => {
  const fromHttp = resolveWebSocketUrl('demo', 2, 0, {
    wsBaseUrl: 'http://ws.example.com',
    isProd: true,
    pageProtocol: 'https:',
    pageHost: 'app.example.com',
  })
  assert.equal(fromHttp, 'wss://ws.example.com/ws?matchId=demo&since=2&commentarySince=0')
  assert.equal(fromHttp.startsWith('wss://'), true)

  const fromWs = resolveWebSocketUrl('demo', 2, 0, {
    wsBaseUrl: 'ws://ws.example.com',
    isProd: true,
    pageProtocol: 'https:',
    pageHost: 'app.example.com',
  })
  assert.equal(fromWs, 'wss://ws.example.com/ws?matchId=demo&since=2&commentarySince=0')
  assert.equal(fromWs.startsWith('wss://'), true)

  const fromWss = resolveWebSocketUrl('demo', 2, 0, {
    wsBaseUrl: 'wss://ws.example.com/ws/',
    isProd: true,
    pageProtocol: 'https:',
    pageHost: 'app.example.com',
  })
  assert.equal(fromWss, 'wss://ws.example.com/ws?matchId=demo&since=2&commentarySince=0')
  assert.equal(fromWss.startsWith('wss://'), true)
})

test('production rejects localhost API and WebSocket base URLs', () => {
  assert.throws(() =>
    resolveApiUrl('/api/matches', {
      apiBaseUrl: 'http://localhost:8000',
      isProd: true,
      pageProtocol: 'https:',
      pageHost: 'app.example.com',
    }),
  )
  assert.throws(() =>
    resolveWebSocketUrl('demo', 0, 0, {
      wsBaseUrl: 'ws://127.0.0.1:8000',
      isProd: true,
      pageProtocol: 'https:',
      pageHost: 'app.example.com',
    }),
  )
  assert.throws(() =>
    resolveWebSocketUrl('demo', 0, 0, {
      apiBaseUrl: '',
      wsBaseUrl: '',
      isProd: true,
      pageProtocol: 'http:',
      pageHost: 'localhost:4173',
    }),
  )
})

test('production without explicit env vars uses same-origin relative API and WSS', () => {
  assert.equal(
    resolveApiUrl('/api/health', {
      apiBaseUrl: '',
      isProd: true,
      pageProtocol: 'https:',
      pageHost: 'app.example.com',
    }),
    '/api/health',
  )
  assert.equal(
    resolveWebSocketUrl('demo', 3, 1, {
      apiBaseUrl: '',
      wsBaseUrl: '',
      isProd: true,
      pageProtocol: 'https:',
      pageHost: 'app.example.com',
    }),
    'wss://app.example.com/ws?matchId=demo&since=3&commentarySince=1',
  )
})
