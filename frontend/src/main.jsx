import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import './index.css'
// Cream mode — light theme layer (token + class overrides), Claude's daylight
// palette. Flipped by [data-theme='cream'] on <html> (see setCreamMode below).
import './theme/cream.css'
// KaTeX styles bundled locally (was a CDN <link> — maths now renders offline).
// WOFF2 fonts referenced by the CSS are emitted + precached by the build.
import 'katex/dist/katex.min.css'
import { initWebVitals } from './services/perf'
import { installChunkReload } from './services/chunkReload'

initWebVitals()
if (import.meta.env.PROD) installChunkReload()

// Cream mode before first paint — read the saved theme so there's no
// dark flash when the app opens in light mode (Claude does the same).
try {
  if (localStorage.getItem('aria_theme') === 'cream') {
    document.documentElement.dataset.theme = 'cream'
    const meta = document.querySelector('meta[name="theme-color"]')
    if (meta) meta.content = '#FAF9F5'
  }
} catch {}

// PWA update notice — the SW self-registers (vite-plugin-pwa autoUpdate);
// this only announces when a new version takes control.
if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  import('workbox-window').then(async ({ Workbox }) => {
    try {
      const wb = new Workbox('/sw.js')
      wb.addEventListener('controlling', async () => {
        const { showToast } = await import('./components/Toast')
        showToast('ARIA updated to the latest version', 'success', 3000)
      })
      wb.register()
    } catch {
      // SW registration is best-effort (private mode, denied storage)
    }
  }).catch(() => {})
}

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode><App /></React.StrictMode>
)
