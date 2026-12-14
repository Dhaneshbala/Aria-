import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  AlertCircle, Ban, Bot, CheckCircle2, Clock, Loader2, MessageSquare,
  Play, Plus, RotateCcw, Send, ShieldCheck, Trash2, Wrench, XCircle,
} from 'lucide-react'
import { showToast } from '../components/Toast'
import {
  approveAgentTask, cancelAgentTask, createAgentTask, deleteAgentTask,
  getAgentTask, listAgentTasks, retryAgentTask,
} from '../services/agentTasks'

const ACTIVE_STATUSES = new Set(['queued', 'running'])
const FINISHED_STATUSES = new Set(['done', 'error', 'cancelled'])

const MODES = [
  { value: 'normal', label: 'Standard' },
  { value: 'think', label: 'Deep thinking' },
  { value: 'fast', label: 'Fast' },
  { value: 'socratic', label: 'Socratic' },
  { value: 'hype', label: 'Hype tutor' },
]

const STATUS_META = {
  queued: {
    label: 'Queued',
    dot: 'bg-aria-yellow',
    text: 'text-aria-yellow',
    icon: Clock,
  },
  running: {
    label: 'Running',
    dot: 'bg-aria-accent animate-pulse',
    text: 'text-aria-accent-light',
    icon: Loader2,
  },
  done: {
    label: 'Done',
    dot: 'bg-aria-green',
    text: 'text-aria-green',
    icon: CheckCircle2,
  },
  error: {
    label: 'Error',
    dot: 'bg-aria-red',
    text: 'text-aria-red',
    icon: XCircle,
  },
  cancelled: {
    label: 'Cancelled',
    dot: 'bg-aria-muted',
    text: 'text-aria-muted',
    icon: Ban,
  },
}

function statusMeta(status) {
  return STATUS_META[status] || STATUS_META.queued
}

function apiErrorMessage(err, fallback) {
  const raw = String(err?.message || '')
  const match = raw.match(/API error \d+: ([\s\S]*)$/)
  if (!match) return fallback
  const detail = match[1]
  try {
    const parsed = JSON.parse(detail)
    if (typeof parsed?.detail === 'string') return parsed.detail
  } catch {
    // not JSON — show the plain text detail
  }
  return detail || fallback
}

function formatTime(iso) {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function formatClock(iso) {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleTimeString(undefined, {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

function formatDuration(start, end) {
  if (!start) return ''
  const from = new Date(start).getTime()
  const to = end ? new Date(end).getTime() : Date.now()
  if (Number.isNaN(from) || Number.isNaN(to) || to < from) return ''
  const seconds = Math.max(0, Math.round((to - from) / 1000))
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  const rest = seconds % 60
  if (minutes < 60) return `${minutes}m ${rest.toString().padStart(2, '0')}s`
  const hours = Math.floor(minutes / 60)
  return `${hours}h ${(minutes % 60).toString().padStart(2, '0')}m`
}

function StatusBadge({ status, compact = false }) {
  const meta = statusMeta(status)
  const Icon = meta.icon
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border border-aria-border bg-aria-surface-variant/70 px-2.5 py-0.5 text-[11px] font-medium ${meta.text}`}
    >
      {status === 'running' ? (
        <Icon size={12} className="animate-spin" />
      ) : (
        <span className={`h-1.5 w-1.5 rounded-full ${meta.dot}`} />
      )}
      {!compact && meta.label}
    </span>
  )
}

function LogTime({ at }) {
  const time = formatClock(at)
  if (!time) return null
  return (
    <span
      className="shrink-0 font-mono text-[10px] tabular-nums text-aria-muted/70"
      title={formatTime(at)}
    >
      {time}
    </span>
  )
}

function LogEntry({ entry }) {
  if (entry.type === 'tool') {
    return (
      <li className="flex items-start gap-2.5 rounded-lg border border-aria-border/70 bg-aria-bg/50 px-3 py-2">
        <Wrench size={13} className="mt-0.5 shrink-0 text-aria-muted" />
        <div className="min-w-0 flex-1">
          <p className="text-xs text-aria-text">{entry.tool || 'Tool'}</p>
          {entry.detail && (
            <p className="mt-0.5 break-words text-[11px] text-aria-muted line-clamp-2">
              {entry.detail}
            </p>
          )}
        </div>
        <div className="flex shrink-0 flex-col items-end gap-0.5">
          <span className="text-[10px] text-aria-muted/70">tool</span>
          <LogTime at={entry.at} />
        </div>
      </li>
    )
  }
  if (entry.type === 'error') {
    return (
      <li className="flex items-start gap-2.5 rounded-lg border border-aria-red/30 bg-aria-red/10 px-3 py-2">
        <AlertCircle size={13} className="mt-0.5 shrink-0 text-aria-red" />
        <p className="min-w-0 flex-1 break-words text-xs text-aria-red">
          {entry.message || 'Agent error'}
        </p>
        <LogTime at={entry.at} />
      </li>
    )
  }
  if (entry.type === 'status') {
    return (
      <li className="flex items-start gap-2.5 rounded-lg border border-aria-border/70 bg-aria-bg/50 px-3 py-2">
        <Ban size={13} className="mt-0.5 shrink-0 text-aria-muted" />
        <p className="min-w-0 flex-1 text-xs text-aria-muted">
          {entry.label || entry.status || 'Status update'}
        </p>
        <LogTime at={entry.at} />
      </li>
    )
  }
  // progress (and any future step type)
  const label = entry.label || entry.step || 'Working'
  return (
    <li className="flex items-start gap-2.5 rounded-lg border border-aria-border/70 bg-aria-bg/50 px-3 py-2">
      <span
        className={`mt-1 h-1.5 w-1.5 shrink-0 rounded-full ${
          entry.status === 'error'
            ? 'bg-aria-red'
            : entry.status === 'running'
              ? 'bg-aria-accent animate-pulse'
              : 'bg-aria-green/70'
        }`}
      />
      <div className="min-w-0 flex-1">
        <p className="text-xs text-aria-text">{label}</p>
        {entry.step && entry.step !== label && (
          <p className="text-[10px] text-aria-muted">{entry.step}</p>
        )}
      </div>
      {typeof entry.pct === 'number' && (
        <span className="shrink-0 text-[10px] text-aria-muted">{entry.pct}%</span>
      )}
      <LogTime at={entry.at} />
    </li>
  )
}

function NewAgentForm({ form, setForm, onSubmit, busy, activeCount, maxQueued }) {
  return (
    <form
      onSubmit={onSubmit}
      className="rounded-2xl border border-aria-border bg-aria-surface p-4 shadow-card sm:p-5"
    >
      <div className="flex items-center gap-2.5">
        <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-aria-accent/15 text-aria-accent-light">
          <Bot size={17} />
        </span>
        <div>
          <h2 className="text-sm font-semibold text-aria-text">New agent</h2>
          <p className="text-[11px] text-aria-muted">
            Runs once the current agent finishes — they never run in parallel.
          </p>
        </div>
      </div>

      <div className="mt-4 space-y-3">
        <div>
          <label
            htmlFor="agent-title"
            className="mb-1 block text-[11px] font-medium text-aria-muted"
          >
            Title <span className="font-normal">(optional)</span>
          </label>
          <input
            id="agent-title"
            value={form.title}
            maxLength={80}
            onChange={(event) =>
              setForm((prev) => ({ ...prev, title: event.target.value }))
            }
            placeholder="e.g. Week 6 revision plan"
            className="w-full rounded-xl border border-aria-border bg-aria-bg px-3 py-2 text-sm text-aria-text outline-none placeholder:text-aria-muted/70 focus:border-aria-accent"
          />
        </div>

        <div>
          <label
            htmlFor="agent-prompt"
            className="mb-1 block text-[11px] font-medium text-aria-muted"
          >
            What should ARIA work on?
          </label>
          <textarea
            id="agent-prompt"
            value={form.prompt}
            maxLength={8000}
            rows={6}
            required
            onChange={(event) =>
              setForm((prev) => ({ ...prev, prompt: event.target.value }))
            }
            placeholder="Build a 5-day study plan for my maths exam, with worked examples and a checklist for each day…"
            className="w-full resize-y rounded-xl border border-aria-border bg-aria-bg px-3 py-2.5 text-sm leading-relaxed text-aria-text outline-none placeholder:text-aria-muted/70 focus:border-aria-accent"
          />
          <div className="mt-1 flex items-center justify-between text-[10px] text-aria-muted">
            <span>Long prompts are fine — up to 8,000 characters.</span>
            <span>{form.prompt.length}/8000</span>
          </div>
        </div>

        <div className="flex items-start gap-2.5 rounded-xl border border-aria-border bg-aria-bg/50 p-3">
          <input
            id="agent-plan-only"
            type="checkbox"
            checked={form.planOnly}
            onChange={(event) =>
              setForm((prev) => ({ ...prev, planOnly: event.target.checked }))
            }
            className="mt-0.5 h-4 w-4 shrink-0 accent-aria-accent"
          />
          <div className="min-w-0">
            <label
              htmlFor="agent-plan-only"
              className="flex cursor-pointer items-center gap-1.5 text-xs font-medium text-aria-text"
            >
              <ShieldCheck size={13} className="text-aria-accent-light" />
              Review plan before running
            </label>
            <label htmlFor="agent-plan-only" className="mt-0.5 block cursor-pointer text-[11px] leading-relaxed text-aria-muted">
              Recommended. ARIA writes a plan first with computer tools disabled;
              nothing executes until you approve it.
            </label>
          </div>
        </div>

        <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
          <div className="sm:w-52">
            <label
              htmlFor="agent-mode"
              className="mb-1 block text-[11px] font-medium text-aria-muted"
            >
              Mode
            </label>
            <select
              id="agent-mode"
              value={form.mode}
              onChange={(event) =>
                setForm((prev) => ({ ...prev, mode: event.target.value }))
              }
              className="w-full rounded-xl border border-aria-border bg-aria-bg px-3 py-2 text-sm text-aria-text outline-none focus:border-aria-accent"
            >
              {MODES.map((mode) => (
                <option key={mode.value} value={mode.value}>
                  {mode.label}
                </option>
              ))}
            </select>
          </div>

          <div className="flex flex-col items-stretch gap-2 sm:items-end">
            <span className="text-[10px] text-aria-muted">
              {activeCount > 0
                ? `${activeCount} in progress or waiting · ${maxQueued} max queued`
                : `Up to ${maxQueued} agents can wait in the queue`}
            </span>
            <button
              type="submit"
              disabled={busy || !form.prompt.trim()}
              className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-aria-accent px-4 py-2.5 text-sm font-medium text-white transition-colors hover:bg-aria-accent-dark disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto"
            >
              {busy ? <Loader2 size={15} className="animate-spin" /> : <Send size={15} />}
              {busy ? 'Starting…' : 'Start agent'}
            </button>
          </div>
        </div>
      </div>
    </form>
  )
}

function TaskDetail({
  task, loading, busy, onCancel, onDelete, onOpenChat, onApprove, onRetry,
}) {
  if (loading) {
    return (
      <div className="flex items-center justify-center py-16 text-aria-muted">
        <Loader2 size={18} className="animate-spin" />
      </div>
    )
  }
  if (!task) {
    return (
      <div className="rounded-2xl border border-aria-border bg-aria-surface px-5 py-10 text-center">
        <Bot size={28} className="mx-auto mb-2 text-aria-muted/50" />
        <p className="text-sm text-aria-muted">This agent is no longer available.</p>
      </div>
    )
  }

  const active = ACTIVE_STATUSES.has(task.status)
  const finished = FINISHED_STATUSES.has(task.status)
  const log = Array.isArray(task.log) ? task.log : []
  const planReady = task.status === 'done' && task.plan_only && !task.approved_at
  const duration = formatDuration(task.started_at, task.finished_at)
  const attempt = Number(task.attempt) || 1

  return (
    <div className="space-y-4">
      <section className="rounded-2xl border border-aria-border bg-aria-surface p-4 shadow-card sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 className="break-words text-base font-semibold text-aria-text">
              {task.title}
            </h2>
            <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-aria-muted">
              <span className="inline-flex items-center gap-1">
                <Clock size={11} /> Created {formatTime(task.created_at)}
              </span>
              {task.started_at && <span>Started {formatTime(task.started_at)}</span>}
              {task.finished_at && <span>Finished {formatTime(task.finished_at)}</span>}
              {duration && <span>{task.finished_at ? 'Took' : 'Running for'} {duration}</span>}
              {attempt > 1 && <span>Attempt {attempt}</span>}
              {task.retry_of && <span>Retry</span>}
              {task.approved_from && <span>Approved plan</span>}
            </div>
          </div>
          <StatusBadge status={task.status} />
        </div>

        <div className="mt-3 rounded-xl border border-aria-border/70 bg-aria-bg/50 px-3 py-2.5">
          <p className="whitespace-pre-wrap break-words text-xs leading-relaxed text-aria-text">
            {task.prompt}
          </p>
          <p className="mt-1.5 text-[10px] uppercase tracking-wide text-aria-muted">
            {MODES.find((mode) => mode.value === task.mode)?.label || task.mode} mode
          </p>
        </div>

        {task.error && (
          <div className="mt-3 flex items-start gap-2.5 rounded-xl border border-aria-red/30 bg-aria-red/10 px-3 py-2.5">
            <AlertCircle size={15} className="mt-0.5 shrink-0 text-aria-red" />
            <p className="break-words text-xs text-aria-red">{task.error}</p>
          </div>
        )}

        {planReady && (
          <div className="mt-3 flex items-start gap-2.5 rounded-xl border border-aria-accent/30 bg-aria-accent/10 px-3 py-2.5">
            <ShieldCheck size={15} className="mt-0.5 shrink-0 text-aria-accent-light" />
            <div className="min-w-0">
              <p className="text-xs font-medium text-aria-text">
                Plan checkpoint — nothing has run yet
              </p>
              <p className="mt-0.5 text-[11px] leading-relaxed text-aria-muted">
                Review the plan below. Approve it to queue execution; retry to
                ask for a different plan.
              </p>
            </div>
          </div>
        )}

        {task.plan_only && task.approved_at && (
          <p className="mt-3 inline-flex items-center gap-1.5 text-xs text-aria-green">
            <CheckCircle2 size={12} /> Plan approved
            {task.approved_task_id ? ` — execution ${task.approved_task_id.slice(0, 8)}` : ''}
          </p>
        )}

        {task.status === 'queued' && (
          <p className="mt-3 text-xs text-aria-muted">
            Waiting for the current agent to finish. ARIA runs one at a time to
            keep the local model stable.
          </p>
        )}
        {task.status === 'running' && (
          <p className="mt-3 inline-flex items-center gap-1.5 text-xs text-aria-accent-light">
            <Loader2 size={12} className="animate-spin" /> Working — you can
            leave this page, the agent keeps running.
          </p>
        )}

        <div className="mt-4 flex flex-wrap gap-2">
          {active && (
            <button
              type="button"
              onClick={onCancel}
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-xl border border-aria-border bg-aria-surface-variant px-3 py-2 text-xs font-medium text-aria-text transition-colors hover:bg-aria-raised disabled:opacity-50"
            >
              <Ban size={13} /> Cancel
            </button>
          )}
          {planReady && (
            <button
              type="button"
              onClick={onApprove}
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-xl bg-aria-accent px-3 py-2 text-xs font-medium text-white transition-colors hover:bg-aria-accent-dark disabled:opacity-50"
            >
              <Play size={13} /> Approve &amp; run
            </button>
          )}
          {task.status === 'done' && task.conversation_id && (
            <button
              type="button"
              onClick={onOpenChat}
              className="inline-flex items-center gap-1.5 rounded-xl border border-aria-border bg-aria-surface-variant px-3 py-2 text-xs font-medium text-aria-text transition-colors hover:bg-aria-raised"
            >
              <MessageSquare size={13} /> {task.plan_only ? 'Open plan chat' : 'Open conversation'}
            </button>
          )}
          {finished && (
            <button
              type="button"
              onClick={onRetry}
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-xl border border-aria-border bg-aria-surface-variant px-3 py-2 text-xs font-medium text-aria-text transition-colors hover:bg-aria-raised disabled:opacity-50"
            >
              <RotateCcw size={13} /> {planReady ? 'Re-plan' : 'Retry'}
            </button>
          )}
          {finished && (
            <button
              type="button"
              onClick={onDelete}
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-xl border border-aria-border px-3 py-2 text-xs font-medium text-aria-red transition-colors hover:border-aria-red/40 hover:bg-aria-red/10 disabled:opacity-50"
            >
              <Trash2 size={13} /> Delete
            </button>
          )}
        </div>
      </section>

      <section className="rounded-2xl border border-aria-border bg-aria-surface p-4 shadow-card sm:p-5">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-aria-text">Timeline</h3>
          <span className="text-[10px] text-aria-muted">
            {log.length ? `${log.length} latest events` : 'No events yet'}
          </span>
        </div>
        {log.length === 0 ? (
          <p className="mt-3 text-xs text-aria-muted">
            {active ? 'Waiting for the first update…' : 'This agent produced no step log.'}
          </p>
        ) : (
          <ul
            className="mt-3 max-h-80 space-y-1.5 overflow-y-auto pr-1"
            aria-live="polite"
            aria-relevant="additions text"
            aria-label="Agent timeline"
          >
            {log.map((entry, index) => (
              <LogEntry key={`${entry.at || 'step'}-${index}`} entry={entry} />
            ))}
          </ul>
        )}
      </section>

      <section className="rounded-2xl border border-aria-border bg-aria-surface p-4 shadow-card sm:p-5">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-aria-text">Result</h3>
          {task.status === 'done' && (
            <span className="text-[10px] text-aria-green">Saved to chat history</span>
          )}
        </div>
        {task.result ? (
          <div className="mt-3 max-h-96 overflow-y-auto rounded-xl border border-aria-border/70 bg-aria-bg/50 p-3.5">
            <pre className="whitespace-pre-wrap break-words font-sans text-xs leading-relaxed text-aria-text sm:text-sm">
              {task.result}
            </pre>
          </div>
        ) : (
          <p className="mt-3 text-xs text-aria-muted">
            {active
              ? 'The result will appear here when the agent finishes.'
              : 'No text result was saved for this agent.'}
          </p>
        )}
      </section>
    </div>
  )
}

export default function AgentsPage() {
  const navigate = useNavigate()
  const [tasks, setTasks] = useState([])
  const [selectedId, setSelectedId] = useState('new')
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [form, setForm] = useState({
    prompt: '', title: '', mode: 'think', planOnly: true,
  })

  const aliveRef = useRef(true)
  const selectedIdRef = useRef(selectedId)

  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
    }
  }, [])

  useEffect(() => {
    selectedIdRef.current = selectedId
  }, [selectedId])

  // Initial list + sensible default tab (latest active task, else newest task).
  useEffect(() => {
    let cancelled = false
    listAgentTasks()
      .then((next) => {
        if (cancelled) return
        setTasks(next)
        setLoading(false)
        if (next.length === 0) return
        const active = [...next].reverse().find((task) => ACTIVE_STATUSES.has(task.status))
        setSelectedId(active ? active.id : next[next.length - 1].id)
      })
      .catch((err) => {
        if (cancelled) return
        setLoading(false)
        showToast(apiErrorMessage(err, "Couldn't load agents"), 'error')
      })
    return () => {
      cancelled = true
    }
  }, [])

  // Load full detail (summary list omits logs/results).
  useEffect(() => {
    if (selectedId === 'new') {
      setDetail(null)
      setDetailLoading(false)
      return undefined
    }
    let cancelled = false
    setDetail(null)
    setDetailLoading(true)
    getAgentTask(selectedId)
      .then((task) => {
        if (!cancelled) setDetail(task)
      })
      .catch((err) => {
        if (!cancelled) {
          setDetail(null)
          showToast(apiErrorMessage(err, "Couldn't load this agent"), 'error')
        }
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [selectedId])

  const hasActive = useMemo(
    () => tasks.some((task) => ACTIVE_STATUSES.has(task.status)),
    [tasks],
  )
  const activeCount = useMemo(
    () => tasks.filter((task) => ACTIVE_STATUSES.has(task.status)).length,
    [tasks],
  )

  // Poll only while something is queued/running; interval dies on unmount.
  useEffect(() => {
    if (!hasActive) return undefined
    const tick = async () => {
      try {
        const next = await listAgentTasks()
        if (!aliveRef.current) return
        setTasks(next)
        const id = selectedIdRef.current
        if (id !== 'new' && next.some((task) => task.id === id)) {
          try {
            const task = await getAgentTask(id)
            if (aliveRef.current && selectedIdRef.current === id) setDetail(task)
          } catch {
            // Detail refresh is best-effort; the next list tick retries.
          }
        }
      } catch {
        // Transient poll failure — keep the last good snapshot.
      }
    }
    const timer = setInterval(tick, 2000)
    return () => clearInterval(timer)
  }, [hasActive])

  const handleCreate = async (event) => {
    event.preventDefault()
    const prompt = form.prompt.trim()
    if (!prompt) {
      showToast('Describe what the agent should do first', 'error', 3000)
      return
    }
    setBusy(true)
    try {
      const task = await createAgentTask({
        prompt,
        title: form.title,
        mode: form.mode,
        planOnly: form.planOnly,
      })
      setTasks((prev) => [...prev.filter((item) => item.id !== task.id), task])
      setForm((prev) => ({
        prompt: '', title: '', mode: prev.mode, planOnly: prev.planOnly,
      }))
      setSelectedId(task.id)
      showToast(
        form.planOnly
          ? 'Plan queued — review it before anything runs'
          : 'Agent queued — it will run one at a time',
        'success',
        2500,
      )
    } catch (err) {
      showToast(apiErrorMessage(err, "Couldn't start the agent"), 'error')
    } finally {
      setBusy(false)
    }
  }

  const patchTask = (task) => {
    setTasks((prev) =>
      prev.map((item) =>
        item.id === task.id
          ? {
              ...item,
              status: task.status,
              finished_at: task.finished_at,
              error: task.error,
            }
          : item,
      ),
    )
  }

  const handleCancel = async () => {
    if (!detail) return
    setBusy(true)
    try {
      const task = await cancelAgentTask(detail.id)
      setDetail(task)
      patchTask(task)
      showToast(
        task.status === 'cancelled' ? 'Agent cancelled' : 'Cancellation requested',
        'success',
        2000,
      )
    } catch (err) {
      showToast(apiErrorMessage(err, "Couldn't cancel the agent"), 'error')
    } finally {
      setBusy(false)
    }
  }

  const handleApprove = async () => {
    if (!detail) return
    setBusy(true)
    try {
      const task = await approveAgentTask(detail.id)
      setTasks((prev) => [...prev.filter((item) => item.id !== task.id), task])
      setSelectedId(task.id)
      setDetail(task)
      showToast('Plan approved — execution queued', 'success', 3000)
    } catch (err) {
      showToast(apiErrorMessage(err, "Couldn't approve the plan"), 'error')
    } finally {
      setBusy(false)
    }
  }

  const handleRetry = async () => {
    if (!detail) return
    setBusy(true)
    try {
      const task = await retryAgentTask(detail.id)
      setTasks((prev) => [...prev.filter((item) => item.id !== task.id), task])
      setSelectedId(task.id)
      setDetail(task)
      showToast(
        detail.plan_only ? 'New plan queued' : 'Retry queued',
        'success',
        2500,
      )
    } catch (err) {
      showToast(apiErrorMessage(err, "Couldn't retry the agent"), 'error')
    } finally {
      setBusy(false)
    }
  }

  const handleDelete = async () => {
    if (!detail) return
    if (
      !window.confirm(
        'Delete this agent? Its saved conversation stays in Chat history.',
      )
    ) {
      return
    }
    setBusy(true)
    try {
      await deleteAgentTask(detail.id)
      setTasks((prev) => prev.filter((item) => item.id !== detail.id))
      setSelectedId('new')
      setDetail(null)
      showToast('Agent deleted', 'success', 2000)
    } catch (err) {
      showToast(apiErrorMessage(err, "Couldn't delete the agent"), 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex h-full w-full flex-col bg-aria-bg">
      <header className="border-b border-aria-border px-4 py-4 sm:px-6">
        <div className="mx-auto flex max-w-4xl items-start gap-3">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-aria-accent/25 bg-aria-accent/15 text-aria-accent-light">
            <Bot size={18} />
          </span>
          <div className="min-w-0">
            <h1 className="text-lg font-semibold text-aria-text">Background agents</h1>
            <p className="mt-0.5 text-xs text-aria-muted">
              Long tasks run in the background, queued one at a time. Leave this
              page and the work continues.
            </p>
          </div>
          {activeCount > 0 && (
            <span className="ml-auto inline-flex shrink-0 items-center gap-1.5 rounded-full border border-aria-accent/25 bg-aria-accent/10 px-2.5 py-1 text-[10px] font-medium text-aria-accent-light">
              <Loader2 size={11} className="animate-spin" />
              {activeCount} active
            </span>
          )}
        </div>
      </header>

      <div className="border-b border-aria-border px-2 sm:px-4">
        <div
          role="tablist"
          aria-label="Agent tasks"
          className="mx-auto flex max-w-4xl gap-1.5 overflow-x-auto py-2"
        >
          <button
            type="button"
            role="tab"
            aria-selected={selectedId === 'new'}
            onClick={() => setSelectedId('new')}
            className={`inline-flex shrink-0 items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors ${
              selectedId === 'new'
                ? 'bg-aria-surface-variant text-aria-text'
                : 'text-aria-muted hover:bg-aria-surface-variant/60 hover:text-aria-text'
            }`}
          >
            <Plus size={13} /> New agent
          </button>
          {loading && tasks.length === 0 && (
            <span className="inline-flex items-center px-2 text-aria-muted">
              <Loader2 size={13} className="animate-spin" />
            </span>
          )}
          {tasks.map((task) => {
            const meta = statusMeta(task.status)
            const active = ACTIVE_STATUSES.has(task.status)
            return (
              <button
                key={task.id}
                type="button"
                role="tab"
                aria-selected={selectedId === task.id}
                title={`${task.title} — ${meta.label}`}
                onClick={() => setSelectedId(task.id)}
                className={`inline-flex max-w-[220px] shrink-0 items-center gap-2 rounded-lg px-3 py-1.5 text-xs transition-colors ${
                  selectedId === task.id
                    ? 'bg-aria-surface-variant text-aria-text'
                    : 'text-aria-muted hover:bg-aria-surface-variant/60 hover:text-aria-text'
                }`}
              >
                {active ? (
                  <Loader2 size={11} className="shrink-0 animate-spin text-aria-accent-light" />
                ) : (
                  <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${meta.dot}`} />
                )}
                <span className="truncate">{task.title}</span>
              </button>
            )
          })}
        </div>
      </div>

      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-4xl p-4 sm:p-6">
          {selectedId === 'new' ? (
            <NewAgentForm
              form={form}
              setForm={setForm}
              onSubmit={handleCreate}
              busy={busy}
              activeCount={activeCount}
              maxQueued={10}
            />
          ) : (
            <TaskDetail
              task={detail}
              loading={detailLoading}
              busy={busy}
              onCancel={handleCancel}
              onDelete={handleDelete}
              onOpenChat={() => navigate(`/chat/${detail.conversation_id}`)}
              onApprove={handleApprove}
              onRetry={handleRetry}
            />
          )}
        </div>
      </div>
    </div>
  )
}
