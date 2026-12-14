import { http, HttpResponse } from 'msw'

// Default API mocks for tests. Individual tests override via server.use().
// Anything unmocked falls through to the real network (bypass).
export const handlers = [
  // getHealth() uses the PUBLIC /api/health (admin-gated /api/admin/health
  // 403s for student/expired sessions — see services/api.js NB).
  http.get('*/api/health', () => HttpResponse.json({
    status: 'ok',
    ollama: true,
    model: 'qwen3.5:4b',
    embedding_model: 'qwen3-embedding:0.6b',
  })),
  http.get('*/api/chat/conversations', () => HttpResponse.json([])),
  http.get('*/api/todos', () => HttpResponse.json({ todos: [], cushion: null })),
  // Admin → AI Provider Keys (masked status only — tests never see real keys).
  http.get('*/api/admin/keys', () => HttpResponse.json({
    keys: {}, cloud_consent: false,
  })),
  http.post('*/api/admin/keys', async ({ request }) => {
    const { field, value } = await request.json()
    return HttpResponse.json({ field, set: Boolean(value), tail: String(value || '').slice(-4) })
  }),
  http.get('*/api/admin/config', () => HttpResponse.json({})),
  http.get('*/api/admin/models', () => HttpResponse.json({ models: [] })),
  http.get('*/api/v2/usage/summary', () => HttpResponse.json({})),
  http.get('*/api/diagnostics', () => HttpResponse.json({ checks: { memory: null } })),
  http.get('*/api/computer/use/status', () => HttpResponse.json({
    ok: true,
    available: true,
    enabled: false,
    disabled_by_env: false,
    grant_active: false,
    permissions: { accessibility: false, screen_recording: false },
    frontmost: { name: 'Finder', bundle_id: 'com.apple.finder' },
    allowlist: { configured: [], resolved: [], unresolved: [] },
    rate_limit: { used: 0, limit: 20, window_seconds: 10 },
  })),
]
