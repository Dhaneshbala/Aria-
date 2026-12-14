import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

vi.mock('../../services/agentTasks', () => ({
  approveAgentTask: vi.fn(),
  cancelAgentTask: vi.fn(),
  createAgentTask: vi.fn(),
  deleteAgentTask: vi.fn(),
  getAgentTask: vi.fn(),
  listAgentTasks: vi.fn(),
  retryAgentTask: vi.fn(),
}))

import AgentsPage from '../AgentsPage'
import {
  approveAgentTask, createAgentTask, getAgentTask, listAgentTasks,
} from '../../services/agentTasks'

const planTask = {
  id: 'plan-1',
  title: 'Five-day revision plan',
  prompt: 'Plan five days of maths revision',
  mode: 'think',
  status: 'done',
  plan_only: true,
  attempt: 1,
  result: '1. Fractions\n2. Algebra',
  log: [],
  conversation_id: 'conv-plan',
  created_at: '2026-12-14T10:00:00Z',
  started_at: '2026-12-14T10:00:01Z',
  finished_at: '2026-12-14T10:00:20Z',
}

function renderPage() {
  return render(
    <MemoryRouter>
      <AgentsPage />
    </MemoryRouter>,
  )
}

describe('AgentsPage — plan checkpoint', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    listAgentTasks.mockResolvedValue([])
    getAgentTask.mockResolvedValue(planTask)
    createAgentTask.mockResolvedValue({ ...planTask, status: 'queued', result: '' })
    approveAgentTask.mockResolvedValue({ ...planTask, id: 'run-1', plan_only: false })
  })

  it('defaults to plan-first and sends plan_only on create', async () => {
    renderPage()

    const toggle = await screen.findByRole('checkbox', { name: /Review plan before running/i })
    expect(toggle).toBeChecked()

    fireEvent.change(screen.getByLabelText(/What should ARIA work on/i), {
      target: { value: 'Plan a revision week' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Start agent/i }))

    await waitFor(() => {
      expect(createAgentTask).toHaveBeenCalledWith({
        prompt: 'Plan a revision week',
        title: '',
        mode: 'think',
        planOnly: true,
      })
    })
  })

  it('shows approve and re-plan controls for a finished plan', async () => {
    listAgentTasks.mockResolvedValue([planTask])
    renderPage()

    expect(await screen.findByText('Plan checkpoint — nothing has run yet')).toBeInTheDocument()
    expect(screen.getByText(/1\. Fractions\s+2\. Algebra/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Approve & run/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Re-plan/i })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Approve & run/i }))
    await waitFor(() => expect(approveAgentTask).toHaveBeenCalledWith('plan-1'))
  })
})
