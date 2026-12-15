/**
 * Recover from a stale lazy-loaded chunk after a deploy.
 *
 * Vite emits `vite:preloadError` when a dynamic import 404s. Reloading once
 * picks up the new index and chunk names; the timestamp guard prevents a
 * reload loop when the server is genuinely missing the file.
 */
export const CHUNK_RELOAD_KEY = 'aria_chunk_reload_at'

export function installChunkReload({
  target = typeof window === 'undefined' ? null : window,
  storage = typeof sessionStorage === 'undefined' ? null : sessionStorage,
  now = () => Date.now(),
  reload = () => target?.location?.reload(),
  ttlMs = 30_000,
} = {}) {
  if (!target) return () => {}
  let attempted = false

  const onPreloadError = (event) => {
    event?.preventDefault?.()
    if (attempted) return
    attempted = true
    try {
      const last = Number(storage?.getItem(CHUNK_RELOAD_KEY) || 0)
      if (last && now() - last < ttlMs) return
      storage?.setItem(CHUNK_RELOAD_KEY, String(now()))
    } catch {
      // Private mode / storage disabled: still try one refresh.
    }
    reload()
  }

  target.addEventListener('vite:preloadError', onPreloadError)
  return () => target.removeEventListener('vite:preloadError', onPreloadError)
}
