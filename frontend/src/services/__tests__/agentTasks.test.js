import { describe, it, expect } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/mocks/server'
import {
  approveAgentTask, cancelAgentTask, createAgentTask, deleteAgentTask,
  listAgentTasks, retryAgentTask,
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

  it('requests a plan-only checkpoint when asked', async () => {
    let body = null
    server.use(
      http.post('*/api/agent-tasks', async ({ request }) => {
        body = await request.json()
        return HttpResponse.json({ id: 'a4', status: 'queued' }, { status: 201 })
      }),
    )
    await createAgentTask({ prompt: 'Plan my week', planOnly: true })
    expect(body).toEqual({ prompt: 'Plan my week', mode: 'normal', plan_only: true })
  })

  it('approves a plan and retries a finished task', async () => {
    const seen = []
    server.use(
      http.post('*/api/agent-tasks/:id/approve', ({ params }) => {
        seen.push(`approve:${params.id}`)
        return HttpResponse.json({ id: 'run-1', status: 'queued' }, { status: 201 })
      }),
      http.post('*/api/agent-tasks/:id/retry', ({ params }) => {
        seen.push(`retry:${params.id}`)
        return HttpResponse.json({ id: 'retry-1', status: 'queued' }, { status: 201 })
      }),
    )
    expect((await approveAgentTask('plan-1')).id).toBe('run-1')
    expect((await retryAgentTask('run-1')).id).toBe('retry-1')
    expect(seen).toEqual(['approve:plan-1', 'retry:run-1'])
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
