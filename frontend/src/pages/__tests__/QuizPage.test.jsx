import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

vi.mock('../../services/api', () => ({
  checkAnswer: vi.fn().mockResolvedValue({}),
  bulkAddSrCards: vi.fn().mockResolvedValue({}),
  streamQuiz: vi.fn(),
}))

vi.mock('../../services/tasks', () => ({
  startTask: vi.fn(),
  cancelTask: vi.fn(),
  useBgTask: vi.fn(() => null),
}))

import QuizPage from '../QuizPage'
import { startTask } from '../../services/tasks'
import { checkAnswer } from '../../services/api'
import { useStore } from '../../store'

const question = {
  question: 'What is 2 + 2?',
  options: ['3', '4', '5', '6'],
  correct: 'B',
  explanation: 'Two plus two equals four.',
  verified: 'triple_verified',
}

function resetQuiz() {
  useStore.setState({
    studyTools: {
      quiz: {
        questions: [], current: 0, selected: null, score: 0, done: false,
        answers: [], topic: '', level: 'medium', count: 5,
      },
    },
    bgTasks: {},
  })
}

describe('QuizPage — generated quiz workflow', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    resetQuiz()
  })

  it('shows a helpful error when generation returns no questions', async () => {
    startTask.mockResolvedValue({ questions: [] })
    render(<QuizPage />)

    fireEvent.change(screen.getByLabelText('Topic'), {
      target: { value: 'Fractions' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Generate Quiz' }))

    expect(await screen.findByText(/No questions generated/)).toBeInTheDocument()
  })

  it('warns when the model returns fewer questions than requested', async () => {
    startTask.mockResolvedValue({ questions: [question], requested: 3, returned: 1 })
    render(<QuizPage />)

    fireEvent.change(screen.getByLabelText('Topic'), {
      target: { value: 'Arithmetic' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Generate Quiz' }))

    expect(await screen.findByText('Generated 1 of 3 questions.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try full count' })).toBeInTheDocument()
  })

  it('renders a generated question and records a correct answer', async () => {
    startTask.mockResolvedValue({ questions: [question] })
    render(<QuizPage />)

    fireEvent.change(screen.getByLabelText('Topic'), {
      target: { value: 'Arithmetic' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Generate Quiz' }))

    expect(await screen.findByText('What is 2 + 2?')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /B\)\s*4/ }))

    await waitFor(() => expect(checkAnswer).toHaveBeenCalled())
    expect(screen.getByText('Score: 1/1')).toBeInTheDocument()
    expect(screen.getByText(/Two plus two equals four/)).toBeInTheDocument()
  })
})
