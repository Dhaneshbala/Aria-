import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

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
})
