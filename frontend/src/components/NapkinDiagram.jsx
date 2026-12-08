import { useEffect, useMemo, useRef, useState } from 'react'
import { Loader2, Maximize2, RefreshCw } from 'lucide-react'
import { generateDiagram } from '../services/api'

/**
 * NapkinDiagram — an editable vector visual rendered inline in chat.
 *
 * Backend sends a small spec:
 *   {visual_type, title, nodes[], edges[]}            (flat)
 *   {visual_type:"mindmap", center, nodes[]}          (nested tree flattened
 *                                                      with depth/parent/branch)
 *
 * Everything is laid out deterministically in SVG so it stays sharp when
 * exported as SVG/PNG/PDF. The renderer never truncates a label to "…" on the
 * canvas — cards measure and wrap text instead.
 */

export const NAPKIN_TYPES = [
  { id: 'flowchart', label: 'Flow', hint: 'order & decisions' },
  { id: 'steps', label: 'Steps', hint: 'numbered sequence' },
  { id: 'mindmap', label: 'Mind map', hint: 'big-picture branches' },
  { id: 'cycle', label: 'Cycle', hint: 'loops back' },
  { id: 'timeline', label: 'Timeline', hint: 'events in time' },
  { id: 'comparison', label: 'Compare', hint: 'side by side' },
  { id: 'pyramid', label: 'Pyramid', hint: 'hierarchy' },
  { id: 'venn', label: 'Venn', hint: 'overlaps' },
  { id: 'pie', label: 'Pie', hint: 'shares of whole' },
  { id: 'bar', label: 'Bars', hint: 'compare sizes' },
]

const THEMES = {
  colorful: {
    label: 'Colorful', bg: '#ffffff', card: '#ffffff', text: '#2A2827', sub: '#8A8578',
    line: '#dadce0', font: 'Inter, system-ui, sans-serif', sketch: false,
    palette: ['#D97757', '#f59e0b', '#10b981', '#ec4899', '#3b82f6', '#ef4444', '#14b8a6', '#f97316'],
  },
  pastel: {
    label: 'Pastel', bg: '#fdf8f3', card: '#ffffff', text: '#3f3d56', sub: '#8a87a0',
    line: '#e8ddcf', font: 'Inter, system-ui, sans-serif', sketch: false,
    palette: ['#a78bfa', '#fbbf24', '#6ee7b7', '#f9a8d4', '#93c5fd', '#fca5a5', '#5eead4', '#fdba74'],
  },
  minimal: {
    label: 'Minimal', bg: '#ffffff', card: '#FAF9F5', text: '#111111', sub: '#666666',
    line: '#e5e5e5', font: 'Inter, system-ui, sans-serif', sketch: false,
    palette: ['#111111', '#444444', '#777777', '#999999', '#bbbbbb', '#dddddd', '#333333', '#555555'],
  },
  dark: {
    label: 'Dark', bg: '#131314', card: '#2A2827', text: '#F0EEE9', sub: '#9C968A',
    line: '#4A4642', font: 'Inter, system-ui, sans-serif', sketch: false,
    palette: ['#E89B7E', '#fbbc04', '#34d399', '#f472b6', '#60a5fa', '#f87171', '#2dd4bf', '#fb923c'],
  },
  sketch: {
    label: 'Sketch ✏️', bg: '#fdfbf3', card: '#fffef9', text: '#2b2b2b', sub: '#6b6257',
    line: '#d8cfbd', font: "'Caveat','Segoe Print','Comic Sans MS',cursive", sketch: true,
    palette: ['#6c5ce7', '#e17055', '#00b894', '#e84393', '#0984e3', '#d63031', '#00cec9', '#fdcb6e'],
  },
}

const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi)

function wrap(text, max = 20) {
  const words = String(text || '').split(/\s+/)
  const lines = []
  let cur = ''
  for (const word of words) {
    if ((cur + ' ' + word).trim().length > max && cur) {
      lines.push(cur)
      cur = word
    } else {
      cur = (cur + ' ' + word).trim()
    }
  }
  if (cur) lines.push(cur)
  return lines
}

function measureLabel(label, width, fontSize = 13.5) {
  // Approximate Inter's average glyph width; conservative so text never clips.
  const chars = Math.max(8, Math.floor(width / (fontSize * 0.54)))
  return wrap(label, chars)
}

function measureCard(node, width, num = null) {
  const labelX = num != null ? 48 : 48
  const inner = width - labelX - 16
  const labels = measureLabel(node.label, inner, 13.5)
  const sub = node.sub ? measureLabel(node.sub, inner, 10.5).slice(0, 2) : []
  return Math.max(58, 18 + labels.length * 16 + (sub.length ? 5 + sub.length * 12 : 0) + 12)
}

function numFrom(label, fallback) {
  const m = String(label).match(/(\d+(?:\.\d+)?)\s*%/)
  if (m) return parseFloat(m[1])
  const m2 = String(label).match(/(\d+(?:\.\d+)?)/)
  if (m2) return parseFloat(m2[1])
  return fallback
}

function splitNameValue(label) {
  const m = String(label).match(/^(.*?)(\d+(?:\.\d+)?)\s*(%|billion|million|thousand|bn|m|k)?\s*$/i)
  if (!m || !m[1].trim()) return { name: String(label), unit: '' }
  return { name: m[1].trim().replace(/[:\-–]\s*$/, ''), unit: m[3] || '' }
}

function colorFor(theme, i) {
  return theme.palette[i % theme.palette.length]
}

function hexToRgba(hex, alpha) {
  if (!hex || !hex.startsWith('#') || hex.length < 7) return `rgba(217,119,87,${alpha})`
  const r = parseInt(hex.slice(1, 3), 16)
  const g = parseInt(hex.slice(3, 5), 16)
  const b = parseInt(hex.slice(5, 7), 16)
  return `rgba(${r},${g},${b},${alpha})`
}

function getDims(vtype, nodes) {
  const n = Math.max(nodes.length, 1)
  if (vtype === 'mindmap') {
    const branches = nodes.filter(x => x.depth === 1).length || Math.max(n - 1, 1)
    const kidsBy = new Map()
    for (const x of nodes) {
      if (x.depth === 2 && x.parent) kidsBy.set(x.parent, (kidsBy.get(x.parent) || 0) + 1)
    }
    const maxKids = Math.max(0, ...kidsBy.values())
    if (branches === 4) return { W: 1240, H: Math.max(640, 520 + maxKids * 24) }
    const side = Math.ceil(branches / 2)
    return { W: 1220, H: Math.max(620, 150 + side * Math.max(150, maxKids * 58 + 24)) }
  }
  if (vtype === 'flowchart') return { W: 760, H: Math.max(440, 100 + n * 92) }
  if (vtype === 'steps') return { W: 780, H: Math.max(460, 100 + n * 76) }
  if (vtype === 'timeline') return { W: Math.max(960, n * 170 + 160), H: 500 }
  if (vtype === 'comparison') return { W: 820, H: Math.max(450, 150 + Math.ceil(n / 2) * 84) }
  if (vtype === 'pyramid') return { W: 820, H: Math.max(440, 100 + n * 62) }
  if (vtype === 'venn') return { W: 780, H: 520 }
  if (vtype === 'pie' || vtype === 'bar') return { W: 820, H: 500 }
  return { W: 780, H: 480 }
}

function arcPath(cx, cy, rx, ry, a0, a1) {
  const x0 = cx + rx * Math.cos(a0)
  const y0 = cy + ry * Math.sin(a0)
  const x1 = cx + rx * Math.cos(a1)
  const y1 = cy + ry * Math.sin(a1)
  const sweep = a1 > a0 ? 1 : 0
  return { d: `M${x0},${y0} A${rx},${ry} 0 0 ${sweep} ${x1},${y1}`, x1, y1, angle: Math.atan2(ry * Math.cos(a1), -rx * Math.sin(a1)) }
}

export default function NapkinDiagram({
  spec: initialSpec,
  pending = false,
  error = null,
  prompt = '',
}) {
  const svgRef = useRef(null)
  const [dirty, setDirty] = useState(false)
  const [title, setTitle] = useState(initialSpec?.title || 'Visual')
  const [nodes, setNodes] = useState(initialSpec?.nodes || [])
  const [vtype, setVtype] = useState(initialSpec?.visual_type || 'flowchart')
  const [themeId, setThemeId] = useState('colorful')
  const [customize, setCustomize] = useState(false)
  const [scale, setScale] = useState(1)
  const [expanded, setExpanded] = useState(false)
  const [retrySpec, setRetrySpec] = useState(null)
  const [retrying, setRetrying] = useState(false)
  const [retryError, setRetryError] = useState('')
  const theme = THEMES[themeId] || THEMES.colorful

  const activeSpec = retrySpec || initialSpec || {}
  const activePending = !retrySpec && pending && !(activeSpec.nodes || []).length
  const activeError = retrySpec ? '' : error
  const dims = useMemo(() => getDims(vtype, nodes), [vtype, nodes])

  // Upgrade-in-place: a refined diagram frame adopts unless the user has
  // already edited this sketch — their edits win.
  const specKey = useMemo(() => JSON.stringify(activeSpec || {}), [activeSpec])
  const lastSpec = useRef(specKey)
  useEffect(() => {
    if (specKey === lastSpec.current) return
    lastSpec.current = specKey
    if (dirty && !retrySpec) return
    setTitle(activeSpec?.title || 'Visual')
    setNodes(activeSpec?.nodes || [])
    setVtype(activeSpec?.visual_type || 'flowchart')
  }, [specKey])

  useEffect(() => {
    if (!expanded) return undefined
    const onKey = (e) => { if (e.key === 'Escape') setExpanded(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [expanded])

  const patchNode = (idx, field, value) => {
    setDirty(true)
    setNodes(ns => ns.map((n, i) => (i === idx ? { ...n, [field]: value } : n)))
  }
  const nodeAndDescendantIds = (idx) => {
    const root = nodes[idx]
    if (!root) return new Set()
    const ids = new Set([root.id])
    let changed = true
    while (changed) {
      changed = false
      for (const n of nodes) {
        if (n.parent && ids.has(n.parent) && !ids.has(n.id)) {
          ids.add(n.id)
          changed = true
        }
      }
    }
    return ids
  }
  const removeNode = (idx) => {
    if (nodes.length <= 2) return
    setDirty(true)
    const ids = nodeAndDescendantIds(idx)
    setNodes(ns => ns.filter(n => !ids.has(n.id)))
  }
  const addNode = () => {
    if (nodes.length >= 19) return
    setDirty(true)
    setNodes(ns => [...ns, { id: `n${Date.now() % 10000}`, label: 'New idea', sub: '', icon: '📌' }])
  }

  const retry = async () => {
    if (!prompt || retrying) return
    setRetrying(true)
    setRetryError('')
    try {
      const res = await generateDiagram(prompt, vtype)
      if (res?.spec?.nodes?.length) {
        setRetrySpec(res.spec)
        setDirty(false)
      } else {
        setRetryError(res?.error || 'Still no result — try rephrasing the request.')
      }
    } catch (e) {
      setRetryError(e?.message || 'Network error — try again in a moment.')
    } finally {
      setRetrying(false)
    }
  }
  const regenerate = async () => {
    if (!prompt || retrying) return
    setRetrying(true)
    setRetryError('')
    try {
      const res = await generateDiagram(prompt, vtype)
      if (res?.spec?.nodes?.length) {
        setRetrySpec(res.spec)
        setDirty(false)
      } else {
        setRetryError(res?.error || 'Could not redraw that one.')
      }
    } catch (e) {
      setRetryError(e?.message || 'Network error — try again in a moment.')
    } finally {
      setRetrying(false)
    }
  }

  const body = useMemo(
    () => renderBody(vtype, nodes, theme, dims.W, dims.H),
    [vtype, nodes, themeId, dims.W, dims.H],
  )

  const serialize = () => {
    if (!svgRef.current) return null
    const clone = svgRef.current.cloneNode(true)
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
    // Exports should capture the final frame, not a paused SMIL animation.
    clone.querySelectorAll('animate').forEach(el => el.remove())
    return new XMLSerializer().serializeToString(clone)
  }
  const fileBase = () => (title.replace(/\s+/g, '-').toLowerCase() || 'aria-visual')
  const downloadSVG = () => {
    const s = serialize()
    if (!s) return
    const blob = new Blob([s], { type: 'image/svg+xml' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${fileBase()}.svg`
    a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  const downloadPNG = () => {
    const s = serialize()
    if (!s) return
    const img = new Image()
    img.onload = () => {
      const canvas = document.createElement('canvas')
      canvas.width = dims.W * 2
      canvas.height = dims.H * 2
      const ctx = canvas.getContext('2d')
      ctx.fillStyle = theme.bg
      ctx.fillRect(0, 0, canvas.width, canvas.height)
      ctx.scale(2, 2)
      ctx.drawImage(img, 0, 0, dims.W, dims.H)
      canvas.toBlob((blob) => {
        if (!blob) return
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = `${fileBase()}.png`
        a.click()
        setTimeout(() => URL.revokeObjectURL(url), 1000)
      })
    }
    img.src = 'data:image/svg+xml;base64,' + btoa(unescape(encodeURIComponent(s)))
  }
  const downloadPDF = async () => {
    const s = serialize()
    if (!s) return
    const { jsPDF } = await import('jspdf')
    const img = new Image()
    img.onload = () => {
      const canvas = document.createElement('canvas')
      canvas.width = dims.W * 2
      canvas.height = dims.H * 2
      const ctx = canvas.getContext('2d')
      ctx.fillStyle = theme.bg
      ctx.fillRect(0, 0, canvas.width, canvas.height)
      ctx.scale(2, 2)
      ctx.drawImage(img, 0, 0, dims.W, dims.H)
      const pdf = new jsPDF({ unit: 'pt', format: 'a4', orientation: 'landscape' })
      const pw = pdf.internal.pageSize.getWidth()
      pdf.setFontSize(14)
      pdf.text(title, 40, 40)
      pdf.addImage(canvas.toDataURL('image/png'), 'PNG', 40, 55, pw - 80, ((pw - 80) * dims.H) / dims.W)
      pdf.save(`${fileBase()}.pdf`)
    }
    img.src = 'data:image/svg+xml;base64,' + btoa(unescape(encodeURIComponent(s)))
  }

  // ── Pending / error states (never fake a diagram) ─────────────────────────
  if (activePending) {
    return (
      <div className={expanded ? 'fixed inset-0 z-[100] flex items-center justify-center bg-black/70 p-4' : 'w-full my-3'}>
        <div className="w-full">
          <div className="flex items-center justify-between bg-[#1B1A19] border border-aria-border border-b-0 rounded-t-xl px-3 py-1.5">
            <span className="text-[10px] text-[#8F8A80] font-mono uppercase tracking-wider">
              ✨ visual · designing…
            </span>
            <span className="text-[10px] text-[#8F8A80] flex items-center gap-1">
              <Loader2 size={10} className="animate-spin" /> ARIA is drawing
            </span>
          </div>
          <div className="border border-aria-border border-t-0 rounded-b-xl p-5 sm:p-8" style={{ background: theme.bg }}>
            <div className="mx-auto max-w-xl animate-pulse">
              <div className="h-4 w-40 mx-auto rounded-full mb-4" style={{ background: theme.line }} />
              <div className="h-3 w-64 mx-auto rounded-full mb-8" style={{ background: theme.line, opacity: 0.6 }} />
              <div className="flex items-center justify-center gap-3 mb-7">
                <div className="h-14 w-40 rounded-full" style={{ background: hexToRgba(theme.palette[0], 0.22) }} />
                <div className="h-10 w-10 rounded-full" style={{ background: theme.line }} />
                <div className="h-14 w-40 rounded-full" style={{ background: hexToRgba(theme.palette[2], 0.22) }} />
              </div>
              <div className="grid grid-cols-2 gap-3">
                {[0, 1, 2, 3].map(i => (
                  <div key={i} className="h-10 rounded-xl" style={{ background: theme.card, border: `1px solid ${theme.line}` }} />
                ))}
              </div>
              <p className="text-center text-[11px] mt-5" style={{ color: theme.sub }}>
                Reading the topic and laying out a clean, editable visual…
              </p>
            </div>
          </div>
        </div>
      </div>
    )
  }

  if (activeError && !nodes.length) {
    return (
      <div className="w-full my-3">
        <div className="flex items-center justify-between bg-[#1B1A19] border border-aria-border border-b-0 rounded-t-xl px-3 py-1.5">
          <span className="text-[10px] text-[#8F8A80] font-mono uppercase tracking-wider">✨ visual · needs another try</span>
        </div>
        <div className="border border-aria-border border-t-0 rounded-b-xl p-6 text-center" style={{ background: theme.bg }}>
          <p className="text-sm" style={{ color: theme.text }}>{activeError}</p>
          {retryError && <p className="text-[11px] mt-2 text-red-500">{retryError}</p>}
          {prompt && (
            <button
              onClick={retry}
              disabled={retrying}
              className="mt-4 inline-flex items-center gap-2 text-xs px-4 py-2 rounded-full bg-[#D97757] text-white hover:bg-[#C15F3C] disabled:opacity-60"
            >
              {retrying ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
              {retrying ? 'Drawing…' : 'Try this visual again'}
            </button>
          )}
        </div>
      </div>
    )
  }

  if (!nodes.length) return null

  const typeLabel = NAPKIN_TYPES.find(t => t.id === vtype)?.label || vtype
  const subtitle = (activeSpec.center || '').trim() && vtype === 'mindmap'
    ? (nodes.filter(n => n.depth === 1).map(n => n.label).join('  ·  ') || activeSpec.center)
    : ''

  return (
    <div className={expanded ? 'fixed inset-0 z-[100] flex items-center justify-center bg-black/70 p-3 sm:p-6' : 'w-full my-3'}>
      <div className={expanded ? 'w-full max-w-6xl max-h-full overflow-auto' : 'w-full'}>
        <div className="flex items-center justify-between bg-[#1B1A19] border border-aria-border border-b-0 rounded-t-xl px-3 py-1.5">
          <span className="text-[10px] text-[#8F8A80] font-mono uppercase tracking-wider truncate max-w-[42%] sm:max-w-none">
            ✨ visual · {typeLabel} · {theme.label}
          </span>
          <div className="flex items-center gap-1 flex-shrink-0">
            <div className="hidden sm:flex items-center">
              <button onClick={() => setScale(s => Math.max(0.6, s - 0.15))} className="w-6 h-6 rounded-full text-[#84807A] hover:text-white text-xs" aria-label="Zoom out">−</button>
              <button onClick={() => setScale(1)} className="text-[10px] font-mono text-[#8F8A80] min-w-[34px] text-center" title="Reset zoom">{Math.round(scale * 100)}%</button>
              <button onClick={() => setScale(s => Math.min(2, s + 0.15))} className="w-6 h-6 rounded-full text-[#84807A] hover:text-white text-xs" aria-label="Zoom in">+</button>
            </div>
            <button
              onClick={() => setExpanded(e => !e)}
              className="w-6 h-6 rounded-full text-[#84807A] hover:text-white flex items-center justify-center ml-1"
              title={expanded ? 'Exit full screen' : 'Full screen'}
              aria-label={expanded ? 'Exit full screen' : 'Full screen'}
            >
              <Maximize2 size={12} />
            </button>
            {prompt && (
              <button
                onClick={regenerate}
                disabled={retrying}
                className="text-[11px] px-2.5 h-6 rounded-full ml-1 bg-[#3B3835] text-[#A8A196] hover:text-white flex items-center gap-1 disabled:opacity-60"
                title="Ask ARIA for a fresh take"
              >
                {retrying ? <Loader2 size={11} className="animate-spin" /> : <RefreshCw size={11} />}
                <span className="hidden sm:inline">{retrying ? 'Redrawing' : 'Redraw'}</span>
              </button>
            )}
            <button onClick={() => setCustomize(c => !c)} className={`text-[11px] px-2.5 h-6 rounded-full ml-1 transition-colors ${customize ? 'bg-[#D97757] text-white' : 'bg-[#3B3835] text-[#A8A196] hover:text-white'}`}>
              {customize ? 'Done' : 'Customize'}
            </button>
          </div>
        </div>

        <div className="border border-aria-border border-t-0 rounded-b-xl overflow-hidden" style={{ background: theme.bg }}>
          <div className="overflow-auto flex justify-center p-2">
            <div style={{ transform: `scale(${scale})`, transformOrigin: 'top center', transition: 'transform 0.15s ease' }}>
              <svg
                ref={svgRef}
                viewBox={`0 0 ${dims.W} ${dims.H}`}
                width={dims.W}
                style={{ maxWidth: '100%', height: 'auto', fontFamily: theme.font }}
                role="img"
                aria-label={title}
              >
                <title>{title}</title>
                <desc>{subtitle || `${typeLabel} visual`}</desc>
                <defs>
                  <filter id="napkin-soft" x="-20%" y="-20%" width="140%" height="140%">
                    <feDropShadow dx="0" dy="2" stdDeviation="4" floodOpacity="0.1" />
                  </filter>
                  <filter id="napkin-strong" x="-30%" y="-30%" width="160%" height="170%">
                    <feDropShadow dx="0" dy="5" stdDeviation="8" floodOpacity="0.14" />
                  </filter>
                  <pattern id="napkin-grid" width="24" height="24" patternUnits="userSpaceOnUse">
                    <path d="M 24 0 L 0 0 0 24" fill="none" stroke={theme.line} strokeWidth="0.35" opacity="0.45" />
                  </pattern>
                </defs>
                <rect width={dims.W} height={dims.H} fill={theme.bg} />
                <rect width={dims.W} height={dims.H} fill="url(#napkin-grid)" />
                <text
                  x={dims.W / 2}
                  y={38}
                  textAnchor="middle"
                  fontSize={theme.sketch ? 28 : (title.length > 42 ? 16 : 20)}
                  fontWeight="800"
                  fill={theme.text}
                  letterSpacing={theme.sketch ? 0 : 2.5}
                >
                  {title.toUpperCase()}
                </text>
                {subtitle && (
                  <text x={dims.W / 2} y={60} textAnchor="middle" fontSize={theme.sketch ? 16 : 10.5} fontWeight="500" fill={theme.sub} letterSpacing={0.8}>
                    {subtitle.length > 110 ? subtitle.slice(0, 107) + '…' : subtitle}
                  </text>
                )}
                <g>{body}</g>
              </svg>
            </div>
          </div>

          <div className="flex items-center justify-between px-3 py-2 border-t" style={{ borderColor: theme.line, background: theme.card }}>
            <span className="hidden sm:inline text-[10px] font-mono" style={{ color: theme.sub }}>
              editable vector · click Customize to change text
            </span>
            <div className="flex items-center gap-1.5">
              {[
                { l: 'SVG', fn: downloadSVG },
                { l: 'PNG', fn: downloadPNG },
                { l: 'PDF', fn: downloadPDF },
              ].map(b => (
                <button key={b.l} onClick={b.fn} className="text-[11px] px-2.5 py-1 rounded-full bg-[#D97757] text-white hover:bg-[#C15F3C] transition-colors">{b.l}</button>
              ))}
            </div>
          </div>

          {retryError && !customize && (
            <p className="px-3 pb-2 text-[11px] text-red-500">{retryError}</p>
          )}

          {customize && (
            <div className="px-3 py-3 border-t space-y-3 max-h-80 overflow-y-auto" style={{ borderColor: theme.line, background: theme.bg }}>
              <div>
                <p className="text-[10px] uppercase tracking-wider mb-1.5" style={{ color: theme.sub }}>Visual type</p>
                <div className="flex flex-wrap gap-1.5">
                  {NAPKIN_TYPES.map(t => (
                    <button key={t.id} onClick={() => { setDirty(true); setVtype(t.id) }} title={t.hint}
                      className={`text-[11px] px-2.5 py-1 rounded-full border transition-colors ${vtype === t.id ? 'bg-[#D97757] text-white border-[#D97757]' : ''}`}
                      style={vtype === t.id ? undefined : { borderColor: theme.line, color: theme.text, background: theme.card }}>
                      {t.label}
                    </button>
                  ))}
                </div>
              </div>
              <div>
                <p className="text-[10px] uppercase tracking-wider mb-1.5" style={{ color: theme.sub }}>Style</p>
                <div className="flex flex-wrap gap-1.5">
                  {Object.entries(THEMES).map(([id, th]) => (
                    <button key={id} onClick={() => setThemeId(id)}
                      className={`text-[11px] px-2.5 py-1 rounded-full border transition-colors ${themeId === id ? 'bg-[#D97757] text-white border-[#D97757]' : ''}`}
                      style={themeId === id ? undefined : { borderColor: theme.line, color: theme.text, background: theme.card }}>
                      {th.label}
                    </button>
                  ))}
                </div>
              </div>
              <div>
                <p className="text-[10px] uppercase tracking-wider mb-1.5" style={{ color: theme.sub }}>Title</p>
                <input value={title} onChange={e => { setDirty(true); setTitle(e.target.value.slice(0, 60)) }}
                  className="w-full text-sm px-2.5 py-1.5 rounded-lg border bg-transparent outline-none focus:border-[#D97757]"
                  style={{ borderColor: theme.line, color: theme.text }} />
              </div>
              <div className="space-y-1.5">
                {nodes.map((n, i) => (
                  <div key={n.id || i} className="flex items-center gap-1.5">
                    <span className="w-6 h-6 rounded-full flex items-center justify-center text-xs flex-shrink-0"
                      style={{ background: colorFor(theme, n.branch >= 0 ? n.branch : i) + '22', border: `1px solid ${colorFor(theme, n.branch >= 0 ? n.branch : i)}` }}>
                      {n.icon || '📌'}
                    </span>
                    <input value={n.icon || ''} onChange={e => patchNode(i, 'icon', e.target.value.slice(0, 4))}
                      className="w-10 text-center text-sm px-1 py-1.5 rounded-lg border bg-transparent outline-none"
                      style={{ borderColor: theme.line, color: theme.text }} title="Icon (emoji)" />
                    <input value={n.label} onChange={e => patchNode(i, 'label', e.target.value.slice(0, 64))}
                      className="flex-1 text-sm px-2.5 py-1.5 rounded-lg border bg-transparent outline-none"
                      style={{ borderColor: theme.line, color: theme.text }} placeholder="Label" />
                    <input value={n.sub || ''} onChange={e => patchNode(i, 'sub', e.target.value.slice(0, 80))}
                      className="flex-1 text-xs px-2.5 py-1.5 rounded-lg border bg-transparent outline-none hidden sm:block"
                      style={{ borderColor: theme.line, color: theme.sub }} placeholder="Detail (optional)" />
                    <button onClick={() => removeNode(i)} className="text-[#9C968A] hover:text-red-400 px-1" title="Remove node and its children">×</button>
                  </div>
                ))}
                {nodes.length < 19 && (
                  <button onClick={addNode} className="text-[11px] px-3 py-1.5 rounded-full border border-dashed w-full"
                    style={{ borderColor: theme.line, color: theme.sub }}>+ Add box</button>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

// ── Card and connector primitives ───────────────────────────────────────────

function NodeCard({ x, y, w, h, node, color, theme, num, icon = true }) {
  const pad = num != null ? 48 : 46
  const inner = w - pad - 14
  const labels = measureLabel(node.label, inner, theme.sketch ? 17 : 13.5)
  const subLines = node.sub ? measureLabel(node.sub, inner, theme.sketch ? 13 : 10.5).slice(0, 2) : []
  const labelY = y + 21
  return (
    <g filter="url(#napkin-soft)">
      <rect x={x} y={y} width={w} height={h} rx={theme.sketch ? 4 : 14} fill={theme.card} stroke={color} strokeWidth={theme.sketch ? 2 : 1.5} />
      <rect x={x} y={y} width={w} height={h} rx={theme.sketch ? 4 : 14} fill={hexToRgba(color, 0.045)} />
      <rect x={x} y={y + 5} width={4} height={h - 10} rx={2} fill={color} />
      {num != null && (
        <circle cx={x + 22} cy={y + h / 2} r={12} fill={color}>
          <animate attributeName="r" values="12;13;12" dur="2.4s" repeatCount="indefinite" />
        </circle>
      )}
      {num != null && <text x={x + 22} y={y + h / 2 + 4.5} textAnchor="middle" fontSize={11} fontWeight="800" fill="#fff">{num}</text>}
      {num == null && icon && (
        <g>
          <circle cx={x + 24} cy={y + 24} r={13} fill={hexToRgba(color, 0.14)} />
          <text x={x + 24} y={y + 28.5} textAnchor="middle" fontSize={13}>{node.icon || '•'}</text>
        </g>
      )}
      {labels.map((line, i) => (
        <text key={`l${i}`} x={x + pad} y={labelY + i * 16} fontSize={theme.sketch ? 17 : 13.5} fontWeight="700" fill={theme.text}>{line}</text>
      ))}
      {subLines.map((line, i) => (
        <text key={`s${i}`} x={x + pad} y={labelY + labels.length * 16 + 5 + i * 12} fontSize={theme.sketch ? 13 : 10.5} fontWeight="400" fill={theme.sub}>{line}</text>
      ))}
    </g>
  )
}

function PillNode({ cx, cy, w, h, node, color, theme, filled = true }) {
  const labels = measureLabel(node.label, w - 70, theme.sketch ? 17 : 12.5)
  const sub = node.sub ? measureLabel(node.sub, w - 70, theme.sketch ? 13 : 9.8).slice(0, 2) : []
  const lineH = theme.sketch ? 18 : 14
  const subH = theme.sketch ? 14 : 11.5
  const total = labels.length * lineH + (sub.length ? sub.length * subH : 0)
  const startY = cy - total / 2 + 12
  return (
    <g filter={filled ? 'url(#napkin-strong)' : 'url(#napkin-soft)'}>
      <rect x={cx - w / 2} y={cy - h / 2} width={w} height={h} rx={h / 2} fill={filled ? color : theme.card} stroke={filled ? 'transparent' : color} strokeWidth={1.5} />
      {!filled && <rect x={cx - w / 2} y={cy - h / 2} width={w} height={h} rx={h / 2} fill={hexToRgba(color, 0.06)} />}
      <circle cx={cx - w / 2 + 28} cy={cy} r={14} fill={filled ? 'rgba(255,255,255,0.22)' : hexToRgba(color, 0.15)} />
      <text x={cx - w / 2 + 28} y={cy + 5} textAnchor="middle" fontSize={14}>{node.icon || '•'}</text>
      {labels.map((line, i) => (
        <text key={i} x={cx - w / 2 + 50} y={startY + i * lineH} fontSize={theme.sketch ? 17 : 12.5} fontWeight="700" fill={filled ? '#fff' : theme.text}>{line}</text>
      ))}
      {sub.map((line, i) => (
        <text key={`sub${i}`} x={cx - w / 2 + 50} y={startY + labels.length * lineH + i * subH} fontSize={theme.sketch ? 13 : 9.8} fill={filled ? 'rgba(255,255,255,0.82)' : theme.sub}>{line}</text>
      ))}
    </g>
  )
}

function CurvedArrow({ x1, y1, x2, y2, color, width = 2, opacity = 0.65 }) {
  const mx = (x1 + x2) / 2
  const my = (y1 + y2) / 2
  const dx = x2 - x1
  const dy = y2 - y1
  const cx = mx + dy * 0.15
  const cy = my - dx * 0.15
  return (
    <g>
      <path d={`M${x1},${y1} Q${cx},${cy} ${x2},${y2}`} fill="none" stroke={color} strokeWidth={width} opacity={opacity} strokeLinecap="round" />
      <polygon points="0,-4 9,0 0,4" transform={`translate(${x2},${y2}) rotate(${Math.atan2(y2 - cy, x2 - cx) * 180 / Math.PI})`} fill={color} opacity={Math.min(1, opacity + 0.2)} />
    </g>
  )
}

// ── Layout engine: one renderer per visual type ─────────────────────────────

function renderBody(vtype, nodes, theme, W, H) {
  const n = nodes.length
  if (!n) return null
  if (vtype === 'mindmap') return renderMindmap(nodes, theme, W, H)
  if (vtype === 'cycle') return renderCycle(nodes, theme, W, H)
  if (vtype === 'steps') return renderSteps(nodes, theme, W, H)
  if (vtype === 'timeline') return renderTimeline(nodes, theme, W, H)
  if (vtype === 'comparison') return renderComparison(nodes, theme, W, H)
  if (vtype === 'pyramid') return renderPyramid(nodes, theme, W, H)
  if (vtype === 'venn') return renderVenn(nodes, theme, W, H)
  if (vtype === 'pie') return renderPie(nodes, theme, W, H)
  if (vtype === 'bar') return renderBar(nodes, theme, W, H)
  return renderFlowchart(nodes, theme, W, H)
}

function renderMindmap(nodes, theme, W, H) {
  const root = nodes.find(x => x.depth === 0) || nodes[0]
  const branches = nodes.filter(x => x.depth === 1)
  const branchList = branches.length ? branches : nodes.slice(1)
  const childrenFor = (id) => nodes.filter(x => x.depth === 2 && x.parent === id)
  const cx = W / 2
  const cy = H / 2 + 18
  const rootW = Math.min(280, Math.max(190, String(root.label || '').length * 9 + 70))
  const rootH = 82
  const branchW = 214
  const branchH = 62
  const childW = 190
  const childH = 46
  const childGap = 12
  const branchCount = Math.max(branchList.length, 1)

  // Four branches get the radial look from the reference visual. Every other
  // count uses a two-sided tree: branches stack down each side and children
  // stack outward, which is collision-free even with 3 kids per branch.
  const clusters = []
  if (branchCount === 4) {
    const spots = [
      { a: -Math.PI / 4, bx: cx + 280, by: cy - 160 },
      { a: Math.PI / 4, bx: cx + 280, by: cy + 160 },
      { a: (3 * Math.PI) / 4, bx: cx - 280, by: cy + 160 },
      { a: (5 * Math.PI) / 4, bx: cx - 280, by: cy - 160 },
    ]
    branchList.forEach((branch, i) => {
      const spot = spots[i]
      const side = spot.bx >= cx ? 1 : -1
      const kids = childrenFor(branch.id)
      clusters.push({
        branch,
        color: colorFor(theme, branch.branch >= 0 ? branch.branch : i),
        bx: spot.bx,
        by: spot.by,
        a: spot.a,
        side,
        kids: kids.map((child, j) => ({
          child,
          x: spot.bx + side * (branchW / 2 + 30 + childW / 2),
          y: spot.by + (j - (kids.length - 1) / 2) * (childH + childGap),
        })),
      })
    })
  } else {
    const left = branchList.filter((_, i) => i % 2 === 0)
    const right = branchList.filter((_, i) => i % 2 === 1)
    const place = (list, side) => {
      const top = 140
      const bottom = H - 70
      const spacing = list.length ? (bottom - top) / list.length : 0
      list.forEach((branch, idx) => {
        const globalIdx = branchList.indexOf(branch)
        const by = top + spacing * (idx + 0.5)
        const bx = side < 0 ? 350 : W - 350
        const kids = childrenFor(branch.id)
        clusters.push({
          branch,
          color: colorFor(theme, branch.branch >= 0 ? branch.branch : globalIdx),
          bx,
          by,
          a: side < 0 ? Math.PI : 0,
          side,
          kids: kids.map((child, j) => ({
            child,
            x: bx + side * (branchW / 2 + 28 + childW / 2),
            y: by + (j - (kids.length - 1) / 2) * (childH + childGap),
          })),
        })
      })
    }
    place(left, -1)
    place(right, 1)
  }

  return (
    <g>
      {clusters.map(({ branch, bx, by, side, color, kids }) => (
        <ellipse
          key={`blob${branch.id}`}
          cx={bx + side * 74}
          cy={by}
          rx={160}
          ry={kids.length ? 96 + kids.length * 10 : 76}
          fill={color}
          opacity={0.045}
        />
      ))}

      {clusters.map(({ branch, a, bx, by, color }) => {
        const x1 = cx + (rootW / 2) * Math.cos(a)
        const y1 = cy + (rootH / 2) * Math.sin(a)
        const x2 = bx - (branchW / 2) * Math.cos(a)
        const y2 = by - (branchH / 2) * Math.sin(a)
        const mx = (x1 + x2) / 2
        return (
          <path
            key={`br${branch.id}`}
            d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`}
            fill="none"
            stroke={color}
            strokeWidth={4}
            strokeLinecap="round"
            opacity={0.7}
          />
        )
      })}

      {clusters.map(({ bx, by, side, color, kids }) => {
        const sx = bx + side * (branchW / 2)
        return kids.map(({ child, x, y }) => {
          const ex = x - side * (childW / 2)
          const mx = (sx + ex) / 2
          return (
            <g key={child.id}>
              <path
                d={`M${sx},${by} C${mx},${by} ${mx},${y} ${ex},${y}`}
                fill="none"
                stroke={color}
                strokeWidth={2.2}
                opacity={0.45}
                strokeLinecap="round"
              />
              <circle cx={ex} cy={y} r={3.5} fill={color} opacity={0.75} />
              <PillNode cx={x} cy={y} w={childW} h={childH} node={child} color={color} theme={theme} filled={false} />
            </g>
          )
        })
      })}

      {clusters.map(({ branch, bx, by, color }) => (
        <PillNode key={branch.id} cx={bx} cy={by} w={branchW} h={branchH} node={branch} color={color} theme={theme} filled />
      ))}

      <ellipse cx={cx} cy={cy} rx={rootW / 2} ry={rootH / 2} fill={colorFor(theme, 4)} filter="url(#napkin-strong)" />
      <ellipse cx={cx} cy={cy} rx={rootW / 2 - 6} ry={rootH / 2 - 6} fill="none" stroke="rgba(255,255,255,0.35)" strokeWidth={1.4} />
      <text x={cx - rootW / 2 + 34} y={cy + 7} textAnchor="middle" fontSize={22}>{root.icon || '💡'}</text>
      {measureLabel(root.label, rootW - 94, 15.5).slice(0, 2).map((line, i, arr) => (
        <text
          key={i}
          x={cx + 12}
          y={cy + 8 + (i - (arr.length - 1) / 2) * 18}
          textAnchor="middle"
          fontSize={theme.sketch ? 21 : 15.5}
          fontWeight="800"
          fill="#fff"
        >
          {line}
        </text>
      ))}
    </g>
  )
}

function renderCycle(nodes, theme, W, H) {
  const n = nodes.length
  const cx = W / 2
  const cy = H / 2 + 8
  const rx = Math.min(W * 0.31, 285)
  const ry = Math.min(H * 0.30, 175)
  const cardW = 208
  const cardH = 62
  const trim = n > 4 ? 0.24 : 0.34
  return (
    <g>
      <ellipse cx={cx} cy={cy} rx={rx} ry={ry} fill="none" stroke={theme.line} strokeWidth={1} strokeDasharray="5 6" opacity={0.45} />
      {nodes.map((nd, i) => {
        const a0 = -Math.PI / 2 + (i * 2 * Math.PI) / n + trim
        const a1 = -Math.PI / 2 + ((i + 1) * 2 * Math.PI) / n - trim
        const arc = arcPath(cx, cy, rx, ry, a0, a1)
        const color = colorFor(theme, i)
        const arrowSize = 5
        const tip = { x: arc.x1, y: arc.y1 }
        const base = {
          x: tip.x - 9 * Math.cos(arc.angle),
          y: tip.y - 9 * Math.sin(arc.angle),
        }
        return (
          <g key={`arc${nd.id || i}`}>
            <path d={arc.d} fill="none" stroke={color} strokeWidth={3} opacity={0.55} strokeLinecap="round" />
            <polygon
              points={`0,-${arrowSize} 9,0 0,${arrowSize}`}
              transform={`translate(${tip.x},${tip.y}) rotate(${arc.angle * 180 / Math.PI})`}
              fill={color}
              opacity={0.85}
            />
            <circle cx={base.x} cy={base.y} r={0} fill="none" />
          </g>
        )
      })}
      {nodes.map((nd, i) => {
        const a = -Math.PI / 2 + (i * 2 * Math.PI) / n
        const nx = clamp(cx + rx * Math.cos(a), cardW / 2 + 16, W - cardW / 2 - 16)
        const ny = clamp(cy + ry * Math.sin(a), 82 + cardH / 2, H - cardH / 2 - 18)
        return <PillNode key={nd.id || i} cx={nx} cy={ny} w={cardW} h={cardH} node={nd} color={colorFor(theme, i)} theme={theme} filled />
      })}
      <circle cx={cx} cy={cy} r={34} fill={theme.card} stroke={theme.line} strokeWidth={1.5} strokeDasharray="4 3" />
      <text x={cx} y={cy + 10} textAnchor="middle" fontSize={28} fill={theme.sub}>↻</text>
    </g>
  )
}

function renderFlowchart(nodes, theme, W, H) {
  const bw = Math.min(440, W - 110)
  const x = (W - bw) / 2
  const heights = nodes.map(nd => measureCard(nd, bw))
  const total = heights.reduce((a, b) => a + b, 0) + (nodes.length - 1) * 34
  let y = Math.max(78, (H - total) / 2 + 10)
  return (
    <g>
      {nodes.map((nd, i) => {
        const h = heights[i]
        const color = colorFor(theme, i)
        const card = (
          <g key={nd.id || i}>
            <NodeCard x={x} y={y} w={bw} h={h} node={nd} color={color} theme={theme} num={i + 1} />
            {i < nodes.length - 1 && (
              <CurvedArrow x1={W / 2} y1={y + h + 2} x2={W / 2} y2={y + h + 31} color={color} width={2.4} />
            )}
          </g>
        )
        y += h + 34
        return card
      })}
    </g>
  )
}

function renderSteps(nodes, theme, W, H) {
  const bw = Math.min(480, W - 110)
  const x = (W - bw) / 2
  const heights = nodes.map(nd => measureCard(nd, bw, true))
  const total = heights.reduce((a, b) => a + b, 0) + (nodes.length - 1) * 26
  let y = Math.max(78, (H - total) / 2 + 10)
  return (
    <g>
      {nodes.map((nd, i) => {
        const h = heights[i]
        const color = colorFor(theme, i)
        const card = (
          <g key={nd.id || i}>
            <NodeCard x={x} y={y} w={bw} h={h} node={nd} color={color} theme={theme} num={i + 1} />
            {i < nodes.length - 1 && (
              <line x1={x + 22} y1={y + h + 4} x2={x + 22} y2={y + h + 24} stroke={color} strokeWidth={2} strokeDasharray="3 3" opacity={0.6} />
            )}
          </g>
        )
        y += h + 26
        return card
      })}
    </g>
  )
}

function renderTimeline(nodes, theme, W, H) {
  const x0 = 110
  const x1 = W - 110
  const y0 = H / 2 + 12
  const step = nodes.length > 1 ? (x1 - x0) / (nodes.length - 1) : 0
  const cardW = Math.min(190, Math.max(146, (step || 170) - 22))
  return (
    <g>
      <line x1={x0} y1={y0} x2={x1} y2={y0} stroke={theme.sub} strokeWidth={3} strokeLinecap="round" opacity={0.35} />
      {nodes.map((nd, i) => {
        const x = x0 + step * i
        const above = i % 2 === 0
        const h = measureCard(nd, cardW)
        const top = above ? y0 - 48 - h : y0 + 48
        const color = colorFor(theme, i)
        return (
          <g key={nd.id || i}>
            <line x1={x} y1={y0} x2={x} y2={above ? top + h : top} stroke={color} strokeWidth={2} opacity={0.45} />
            <circle cx={x} cy={y0} r={12} fill={color} stroke={theme.bg} strokeWidth={3}>
              <animate attributeName="r" values="12;13;12" dur="2.4s" repeatCount="indefinite" begin={`${i * 0.25}s`} />
            </circle>
            <text x={x} y={y0 + 4.5} textAnchor="middle" fontSize={10} fontWeight="800" fill="#fff">{i + 1}</text>
            <NodeCard x={x - cardW / 2} y={top} w={cardW} h={h} node={nd} color={color} theme={theme} />
          </g>
        )
      })}
    </g>
  )
}

function renderComparison(nodes, theme, W, _H) {
  const left = nodes.filter((_, i) => i % 2 === 0)
  const right = nodes.filter((_, i) => i % 2 === 1)
  const rows = Math.max(left.length, right.length)
  const gap = 26
  const colW = (W - 120 - gap) / 2
  const y0 = 80
  const heights = []
  for (let i = 0; i < rows; i++) {
    heights.push(Math.max(
      left[i] ? measureCard(left[i], colW) : 0,
      right[i] ? measureCard(right[i], colW) : 0,
      62,
    ))
  }
  let y = y0
  return (
    <g>
      <line x1={W / 2} y1={y0 - 6} x2={W / 2} y2={y0 + heights.reduce((a, b) => a + b + 16, 0)} stroke={theme.line} strokeWidth={2} strokeDasharray="5 5" opacity={0.6} />
      {Array.from({ length: rows }).map((_, i) => {
        const rowY = y
        const h = heights[i]
        const cardL = left[i] ? (
          <NodeCard x={60} y={rowY} w={colW} h={h} node={left[i]} color={colorFor(theme, i * 2)} theme={theme} />
        ) : null
        const cardR = right[i] ? (
          <NodeCard x={60 + colW + gap} y={rowY} w={colW} h={h} node={right[i]} color={colorFor(theme, i * 2 + 1)} theme={theme} />
        ) : null
        y += h + 16
        return <g key={i}>{cardL}{cardR}</g>
      })}
      <rect x={W / 2 - 20} y={y0 + 20} width={40} height={28} rx={14} fill={theme.card} stroke={theme.sub} strokeWidth={1.5} />
      <text x={W / 2} y={y0 + 39} textAnchor="middle" fontSize={13} fontWeight="800" fill={theme.sub}>VS</text>
    </g>
  )
}

function renderPyramid(nodes, theme, W, H) {
  const levels = Math.min(nodes.length, 7)
  const topW = 210
  const botW = W - 170
  const y0 = 78
  const lh = Math.min(58, (H - 120) / levels - 6)
  return (
    <g>
      {nodes.slice(0, levels).map((nd, i) => {
        const wTop = topW + ((botW - topW) * i) / levels
        const wBot = topW + ((botW - topW) * (i + 1)) / levels
        const y = y0 + i * (lh + 6)
        const cx = W / 2
        return (
          <g key={nd.id || i}>
            <polygon points={`${cx - wTop / 2},${y} ${cx + wTop / 2},${y} ${cx + wBot / 2},${y + lh} ${cx - wBot / 2},${y + lh}`}
              fill={colorFor(theme, i)} opacity={0.92} stroke={theme.bg} strokeWidth={2.5} />
            <text x={cx} y={y + lh / 2 + 5} textAnchor="middle" fontSize={theme.sketch ? 18 : 12.5} fontWeight="700" fill="#fff">
              {nd.label.length > 34 ? nd.label.slice(0, 33) + '…' : nd.label}
            </text>
          </g>
        )
      })}
    </g>
  )
}

function renderVenn(nodes, theme, W, H) {
  const two = nodes.slice(0, 2)
  const extra = nodes.slice(2, 6)
  const cy = H / 2 + 18
  const r = Math.min(140, H * 0.28)
  const cx1 = W / 2 - 88
  const cx2 = W / 2 + 88
  return (
    <g>
      <circle cx={cx1} cy={cy} r={r} fill={colorFor(theme, 0)} opacity={0.30} stroke={colorFor(theme, 0)} strokeWidth={2.5} />
      <circle cx={cx2} cy={cy} r={r} fill={colorFor(theme, 1)} opacity={0.30} stroke={colorFor(theme, 1)} strokeWidth={2.5} />
      {two[0] && (
        <g>
          <text x={cx1 - 52} y={cy - 4} textAnchor="middle" fontSize={theme.sketch ? 20 : 13.5} fontWeight="800" fill={theme.text}>
            {two[0].icon ? `${two[0].icon} ` : ''}{two[0].label.slice(0, 18)}
          </text>
          {two[0].sub && <text x={cx1 - 52} y={cy + 15} textAnchor="middle" fontSize={10.5} fill={theme.sub}>{two[0].sub.slice(0, 28)}</text>}
        </g>
      )}
      {two[1] && (
        <g>
          <text x={cx2 + 52} y={cy - 4} textAnchor="middle" fontSize={theme.sketch ? 20 : 13.5} fontWeight="800" fill={theme.text}>
            {two[1].icon ? `${two[1].icon} ` : ''}{two[1].label.slice(0, 18)}
          </text>
          {two[1].sub && <text x={cx2 + 52} y={cy + 15} textAnchor="middle" fontSize={10.5} fill={theme.sub}>{two[1].sub.slice(0, 28)}</text>}
        </g>
      )}
      {extra.map((nd, i) => (
        <text key={nd.id || i} x={W / 2} y={cy + (i - (extra.length - 1) / 2) * 18 + 4} textAnchor="middle" fontSize={theme.sketch ? 17 : 11} fontWeight="700" fill={theme.text}>
          {nd.icon ? `${nd.icon} ` : '∩ '}{nd.label.slice(0, 24)}
        </text>
      ))}
    </g>
  )
}

function renderPie(nodes, theme, W, H) {
  const vals = nodes.map(nd => numFrom(nd.label + ' ' + (nd.sub || ''), 1))
  const total = vals.reduce((a, b) => a + b, 0) || 1
  const cx = W * 0.30
  const cy = H / 2 + 10
  const r = Math.min(130, H * 0.26)
  let acc = -Math.PI / 2
  const slices = vals.map((v, i) => {
    const a0 = acc
    acc += (v / total) * Math.PI * 2
    return { a0, a1: acc, i }
  })
  const pt = (a) => [cx + r * Math.cos(a), cy + r * Math.sin(a)]
  return (
    <g>
      {slices.map(({ a0, a1, i }) => {
        const [x0, y0] = pt(a0)
        const [x1, y1] = pt(a1)
        const large = a1 - a0 > Math.PI ? 1 : 0
        const mid = (a0 + a1) / 2
        const pct = Math.round((vals[i] / total) * 100)
        return (
          <g key={nodes[i].id || i}>
            <path d={`M${cx},${cy} L${x0},${y0} A${r},${r} 0 ${large} 1 ${x1},${y1} Z`}
              fill={colorFor(theme, i)} stroke={theme.bg} strokeWidth={2.5} opacity={0.92} />
            {pct > 6 && (
              <text x={cx + (r * 0.62) * Math.cos(mid)} y={cy + (r * 0.62) * Math.sin(mid) + 4}
                textAnchor="middle" fontSize={12} fontWeight="800" fill="#fff">{pct}%</text>
            )}
          </g>
        )
      })}
      {nodes.map((nd, i) => (
        <g key={'l' + (nd.id || i)}>
          <rect x={W * 0.60} y={H / 2 - 90 + i * 32} width={13} height={13} rx={4} fill={colorFor(theme, i)} />
          <text x={W * 0.60 + 21} y={H / 2 - 79 + i * 32} fontSize={12.5} fontWeight="600" fill={theme.text}>
            {nd.icon ? `${nd.icon} ` : ''}{nd.label.slice(0, 30)}
          </text>
        </g>
      ))}
    </g>
  )
}

function renderBar(nodes, theme, W, _H) {
  const vals = nodes.map(nd => numFrom(nd.label + ' ' + (nd.sub || ''), 0))
  const parsed = nodes.map(nd => splitNameValue(nd.label))
  const maxV = Math.max(...vals, 1)
  const hasNums = vals.some(v => v > 0)
  const bw = W * 0.48
  const x0 = W * 0.34
  const gap = nodes.length > 5 ? 44 : 52
  return (
    <g>
      {nodes.map((nd, i) => {
        const frac = hasNums ? vals[i] / maxV : (nodes.length - i * 0.4) / nodes.length
        const y = 92 + i * gap
        const color = colorFor(theme, i)
        const display = `${nd.icon ? nd.icon + ' ' : ''}${parsed[i].name}`
        const lines = measureLabel(display, x0 - 24, theme.sketch ? 16 : 12.5).slice(0, 2)
        const suffix = parsed[i].unit === '%' ? `${vals[i]}%` : parsed[i].unit ? `${vals[i]} ${parsed[i].unit}` : `${vals[i]}`
        return (
          <g key={nd.id || i}>
            {lines.map((line, li) => (
              <text
                key={li}
                x={x0 - 12}
                y={y + 16 + (li - (lines.length - 1) / 2) * 14}
                textAnchor="end"
                fontSize={theme.sketch ? 16 : 12.5}
                fontWeight="700"
                fill={theme.text}
              >
                {line}
              </text>
            ))}
            <rect x={x0} y={y} width={bw} height={24} rx={12} fill={theme.line} opacity={0.35} />
            <rect x={x0} y={y} width={Math.max(28, bw * frac)} height={24} rx={12} fill={color} />
            {hasNums && vals[i] > 0 && (
              <text x={x0 + Math.max(28, bw * frac) + 9} y={y + 16} fontSize={11.5} fontWeight="700" fill={theme.sub}>{suffix}</text>
            )}
          </g>
        )
      })}
    </g>
  )
}
