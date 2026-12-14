import { describe, it, expect } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/mocks/server'
import {
  cancelAgentTask, createAgentTask, deleteAgentTask, listAgentTasks,
} from '../agentTasks'

describe('agentTasks service', () => {
  it('unwraps task summaries from the list endpoint', async () => {
    server.use(
      http.get('*/api/agent-tasks', () =>
        HttpResponse.json({
          tasks: [
            { id: 'a1', title: 'Week plan', status: 'running' },
            { id: 'a2', title: 'Essay', status: 'done' },
          ],
        }),
      ),
    )
    const tasks = await listAgentTasks()
    expect(tasks).toHaveLength(2)
    expect(tasks[0].title).toBe('Week plan')
  })

  it('trims the optional title and sends the mode', async () => {
    let body = null
    server.use(
      http.post('*/api/agent-tasks', async ({ request }) => {
        body = await request.json()
        return HttpResponse.json(
          { id: 'a3', prompt: body.prompt, status: 'queued' },
          { status: 201 },
        )
      }),
    )
    const task = await createAgentTask({
      prompt: 'Build a revision plan',
      title: '  Week 6  ',
      mode: 'think',
    })
    expect(body).toEqual({
      prompt: 'Build a revision plan',
      title: 'Week 6',
      mode: 'think',
    })
    expect(task.status).toBe('queued')
  })

  it('calls cancel and delete with the right paths', async () => {
    const seen = []
    server.use(
      http.post('*/api/agent-tasks/:id/cancel', ({ params }) => {
        seen.push(`cancel:${params.id}`)
        return HttpResponse.json({ id: params.id, status: 'cancelled' })
      }),
      http.delete('*/api/agent-tasks/:id', ({ params }) => {
        seen.push(`delete:${params.id}`)
        return HttpResponse.json({ deleted: true, id: params.id })
      }),
    )
    await cancelAgentTask('a1')
    await deleteAgentTask('a1')
    expect(seen).toEqual(['cancel:a1', 'delete:a1'])
  })
})
