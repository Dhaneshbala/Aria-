import { useStore } from '../store'
import { getImageJob } from './api'

const timers = new Map()

function patchMessage(messageId, patch) {
  useStore.setState(s => {
    const idx = s.messages.findIndex(m => m.id === messageId)
    if (idx < 0) return s
    const msgs = [...s.messages]
    msgs[idx] = { ...msgs[idx], ...patch }
    return { messages: msgs }
  })
}

export function stopImageJobPolling(jobId) {
  const timer = timers.get(jobId)
  if (timer) clearTimeout(timer)
  timers.delete(jobId)
}

/**
 * Poll a background image job and attach the result to its assistant message.
 * Polling survives route changes because the timer lives at module scope.
 */
export function startImageJobPolling(jobId, messageId, { interval = 1500, timeout = 180000 } = {}) {
  if (!jobId || !messageId) return
  stopImageJobPolling(jobId)
  const started = Date.now()
  let failures = 0

  const tick = async () => {
    if (Date.now() - started > timeout) {
      patchMessage(messageId, {
        imageJob: null,
        generatedImageError: 'Image generation took too long. Try again.',
      })
      timers.delete(jobId)
      return
    }
    try {
      const job = await getImageJob(jobId)
      failures = 0
      if (!job || job.status === 'cancelled') {
        patchMessage(messageId, {
          imageJob: job || null,
          generatedImageError: job?.error || 'Image generation cancelled.',
        })
        timers.delete(jobId)
        return
      }
      if (job.status === 'done' && job.image) {
        patchMessage(messageId, {
          imageJob: null,
          generatedImage: job.image,
          generatedImageAlt: job.alt || 'AI-generated illustration',
          generatedImageSource: job.source || null,
          generatedImageError: null,
        })
        timers.delete(jobId)
        return
      }
      if (job.status === 'error') {
        patchMessage(messageId, {
          imageJob: job,
          generatedImageError: job.error || 'Image generation failed.',
        })
        timers.delete(jobId)
        return
      }
      patchMessage(messageId, { imageJob: job })
      timers.set(jobId, setTimeout(tick, interval))
    } catch (err) {
      failures += 1
      if (failures >= 4) {
        patchMessage(messageId, {
          imageJob: null,
          generatedImageError: 'Could not check the image job. Try again.',
        })
        timers.delete(jobId)
        return
      }
      timers.set(jobId, setTimeout(tick, Math.min(interval * failures, 5000)))
    }
  }

  timers.set(jobId, setTimeout(tick, 500))
}

export function clearImageJobPollers() {
  for (const timer of timers.values()) clearTimeout(timer)
  timers.clear()
}
