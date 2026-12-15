import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

vi.mock('../../services/api', () => ({
  uploadToKB: vi.fn(),
  listKBDocuments: vi.fn(),
  deleteKBDocument: vi.fn(),
  getKBStats: vi.fn(),
  getKBCollections: vi.fn(),
  searchKB: vi.fn(),
}))

vi.mock('../../components/Toast', () => ({
  showToast: vi.fn(),
}))

import KBPage from '../KBPage'
import { listKBDocuments, getKBStats, getKBCollections, searchKB } from '../../services/api'
import { showToast } from '../../components/Toast'

describe('KBPage — degraded search', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    listKBDocuments.mockResolvedValue([])
    getKBStats.mockResolvedValue({ total_documents: 0, total_chunks: 0 })
    getKBCollections.mockResolvedValue([])
  })

  it('warns instead of presenting keyword matches as semantic results', async () => {
    searchKB.mockResolvedValue({
      results: [{ text: 'keyword match', metadata: { source: 'notes.pdf' } }],
      degraded: true,
      warning: 'Semantic search is temporarily unavailable; showing keyword matches.',
    })
    render(<KBPage />)

    expect(await screen.findByText('Knowledge Base')).toBeInTheDocument()
    fireEvent.change(screen.getByPlaceholderText('Search knowledge base…'), {
      target: { value: 'photosynthesis' },
    })

    await waitFor(() => expect(searchKB).toHaveBeenCalledWith('photosynthesis'))
    expect(showToast).toHaveBeenCalledWith(
      'Semantic search is temporarily unavailable; showing keyword matches.',
      'info',
      3500,
    )
  })
})
