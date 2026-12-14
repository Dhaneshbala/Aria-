import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/mocks/server'

// Only spy the two key-card calls; everything else stays real (MSW answers).
vi.mock('../../services/api', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    getProviderKeys: vi.fn(async () => ({ keys: {}, cloud_consent: false })),
    setProviderKey: vi.fn(async (field, value) => ({
      field,
      set: Boolean(value),
      tail: String(value || '').slice(-4),
    })),
  }
})

import AdminPage from '../AdminPage'
import { setProviderKey, getProviderKeys } from '../../services/api'

describe('AdminPage — AI Provider Keys card', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  // Regression: the Save handler once referenced an out-of-scope variable,
  // so every click died with "row is not defined" — nothing reached the
  // network and no toast ever appeared. This test fails if a Save click on
  // the OPENROUTER row does not produce setProviderKey('openrouter_api_key', …).
  it('clicking Save on the OpenRouter row actually sends the key', async () => {
    render(<AdminPage />)

    const box = await screen.findByLabelText('OpenRouter API key')
    fireEvent.change(box, { target: { value: ' sk-or-v1-abcdef1234567890 ' } }) // messy paste on purpose

    // OpenRouter is the first row — its Save is the first /^Save$/ button.
    const saves = screen.getAllByRole('button', { name: /^Save$/ })
    expect(saves.length).toBeGreaterThan(0)
    fireEvent.click(saves[0])

    await waitFor(() => {
      expect(setProviderKey).toHaveBeenCalledWith(
        'openrouter_api_key',
        'sk-or-v1-abcdef1234567890', // trimmed already by the paste-guard
      )
    })
    // After a successful save the card re-reads its masked state.
    await waitFor(() => {
      expect(getProviderKeys).toHaveBeenCalledTimes(2)
    })
  })

  it('paste-guard warns but still saves when the user confirms', async () => {
    render(<AdminPage />)
    const box = await screen.findByLabelText('Google AI Studio API key')
    fireEvent.change(box, { target: { value: 'not-a-google-key' } })
    window.confirm = vi.fn(() => true)
    fireEvent.click(screen.getAllByRole('button', { name: /^Save$/ })[1])
    await waitFor(() => {
      expect(setProviderKey).toHaveBeenCalledWith('google_api_key', 'not-a-google-key')
    })
    expect(window.confirm).toHaveBeenCalled()
  })

  it('paste-guard blocks saving when the user cancels', async () => {
    render(<AdminPage />)
    const box = await screen.findByLabelText('Google AI Studio API key')
    fireEvent.change(box, { target: { value: 'not-a-google-key' } })
    window.confirm = vi.fn(() => false)
    fireEvent.click(screen.getAllByRole('button', { name: /^Save$/ })[1])
    expect(setProviderKey).not.toHaveBeenCalled()
  })

  it('shows computer-use permissions, allowlist and the panic control', async () => {
    server.use(
      http.get('*/api/computer/use/status', () => HttpResponse.json({
        ok: true,
        available: true,
        enabled: true,
        disabled_by_env: false,
        grant_active: true,
        permissions: { accessibility: true, screen_recording: false },
        frontmost: { name: 'Safari', bundle_id: 'com.apple.Safari' },
        allowlist: {
          configured: ['com.apple.Safari'],
          resolved: ['com.apple.Safari'],
          unresolved: ['Missing App'],
        },
        rate_limit: { used: 2, limit: 20, window_seconds: 10 },
      })),
    )

    render(<AdminPage />)

    const apps = await screen.findByLabelText(/Allowed apps/)
    expect(apps).toHaveValue('com.apple.Safari')
    expect(screen.getByText('session active')).toBeInTheDocument()
    expect(screen.getByText('Safari')).toBeInTheDocument()
    expect(screen.getByText(/Unresolved: Missing App/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Revoke session now/ })).toBeInTheDocument()
  })
})
