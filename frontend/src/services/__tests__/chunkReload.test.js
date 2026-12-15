import { describe, it, expect, vi } from 'vitest'
import { CHUNK_RELOAD_KEY, installChunkReload } from '../chunkReload'

function harness(nowValue = 1_000) {
  const listeners = new Map()
  const store = new Map()
  const target = {
    addEventListener: vi.fn((name, fn) => listeners.set(name, fn)),
    removeEventListener: vi.fn((name) => listeners.delete(name)),
    location: { reload: vi.fn() },
  }
  const storage = {
    getItem: vi.fn((key) => store.get(key) ?? null),
    setItem: vi.fn((key, value) => store.set(key, value)),
  }
  const install = (now = nowValue) => installChunkReload({
    target,
    storage,
    now: () => now,
  })
  const fire = () => {
    const event = { preventDefault: vi.fn() }
    listeners.get('vite:preloadError')?.(event)
    return event
  }
  return { target, storage, store, install, fire }
}

describe('installChunkReload', () => {
  it('reloads once for a stale chunk and prevents the default error', () => {
    const h = harness(1_000)
    const cleanup = h.install()
    const event = h.fire()
    expect(event.preventDefault).toHaveBeenCalled()
    expect(h.target.location.reload).toHaveBeenCalledTimes(1)
    expect(h.storage.setItem).toHaveBeenCalledWith(CHUNK_RELOAD_KEY, '1000')

    h.fire()
    expect(h.target.location.reload).toHaveBeenCalledTimes(1)
    cleanup()
    expect(h.target.removeEventListener).toHaveBeenCalledWith(
      'vite:preloadError', expect.any(Function),
    )
  })

  it('does not reload again after a recent reload in the same session', () => {
    const h = harness(10_000)
    h.store.set(CHUNK_RELOAD_KEY, '9000')
    const cleanup = h.install(10_000)
    h.fire()
    expect(h.target.location.reload).not.toHaveBeenCalled()
    cleanup()
  })

  it('allows a new reload after the guard window', () => {
    const h = harness(40_001)
    h.store.set(CHUNK_RELOAD_KEY, '1000')
    const cleanup = h.install(40_001)
    h.fire()
    expect(h.target.location.reload).toHaveBeenCalledTimes(1)
    cleanup()
  })

  it('is a no-op when there is no browser target', () => {
    expect(() => installChunkReload({ target: null })()).not.toThrow()
  })
})
