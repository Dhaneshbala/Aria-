import { API_BASE, apiFetch } from './api'

const BASE = `${API_BASE}/agent-tasks`

/**
 * Background agent-task API.
 *
 * Long jobs are queued server-side and run one at a time. The list endpoint
 * returns lightweight summaries (no logs/results); fetch one task for detail.
 */

export async function listAgentTasks() {
  const resp = await apiFetch(BASE)
  const data = await resp.json()
  return Array.isArray(data?.tasks) ? data.tasks : []
}

export async function getAgentTask(taskId) {
  const resp = await apiFetch(`${BASE}/${encodeURIComponent(taskId)}`)
  return resp.json()
}

export async function createAgentTask({ prompt, title, mode = 'normal', planOnly = false }) {
  const body = { prompt, mode }
  if (title && title.trim()) body.title = title.trim()
  if (planOnly) body.plan_only = true
  const resp = await apiFetch(BASE, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return resp.json()
}

export async function approveAgentTask(taskId) {
  const resp = await apiFetch(
    `${BASE}/${encodeURIComponent(taskId)}/approve`,
    { method: 'POST' },
  )
  return resp.json()
}

export async function retryAgentTask(taskId) {
  const resp = await apiFetch(
    `${BASE}/${encodeURIComponent(taskId)}/retry`,
    { method: 'POST' },
  )
  return resp.json()
}

export async function cancelAgentTask(taskId) {
  const resp = await apiFetch(
    `${BASE}/${encodeURIComponent(taskId)}/cancel`,
    { method: 'POST' },
  )
  return resp.json()
}

export async function deleteAgentTask(taskId) {
  const resp = await apiFetch(`${BASE}/${encodeURIComponent(taskId)}`, {
    method: 'DELETE',
  })
  return resp.json()
}

export async function clearFinishedAgentTasks() {
  const resp = await apiFetch(BASE, { method: 'DELETE' })
  return resp.json()
}
