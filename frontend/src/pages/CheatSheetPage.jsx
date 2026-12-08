import { useState, useRef } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import { Zap, Printer, Copy, Check, Download } from 'lucide-react'
import { generateCheatsheet } from '../services/api'
import { showToast } from '../components/Toast'

const EXAMPLES = [
  'Quadratic equations',
  'Photosynthesis',
  'World War 1 causes',
  'Trigonometry — sin, cos, tan',
  'Cell organelles',
]

const SUBJECTS = ['Maths', 'Science', 'Biology', 'Chemistry', 'Physics', 'History', 'Geography', 'English']

export default function CheatSheetPage() {
  const [topic, setTopic] = useState('')
  const [subject, setSubject] = useState('')
  const [sheet, setSheet] = useState('')
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)
  const abortRef = useRef(null)
  const printRef = useRef(null)

  const generate = async (t = topic) => {
    const clean = (t || '').trim()
    if (!clean) { showToast('Type a topic first', 'error'); return }
    abortRef.current?.abort()
    abortRef.current = new AbortController()
    setBusy(true)
    setSheet('')
    try {
      const res = await generateCheatsheet(clean.slice(0, 150), subject, abortRef.current.signal)
      setSheet(res.cheatsheet || '')
      try {
        const key = 'aria_cheatsheets'
        const prev = JSON.parse(localStorage.getItem(key) || '[]')
        prev.unshift({ topic: clean, subject, sheet: res.cheatsheet || '', ts: Date.now() })
        localStorage.setItem(key, JSON.stringify(prev.slice(0, 20)))
      } catch {}
    } catch (e) {
      if (e?.name !== 'AbortError') showToast('Could not generate: ' + e.message, 'error')
    } finally {
      setBusy(false)
    }
  }

  const copy = async () => {
    await navigator.clipboard.writeText(sheet)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  const download = () => {
    const blob = new Blob([sheet], { type: 'text/markdown' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `cheatsheet-${(topic || 'topic').toLowerCase().replace(/[^a-z0-9]+/g, '-')}.md`
    a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  return (
    <div className="w-full max-w-2xl mx-auto px-6 py-8">
      <div className="flex items-center gap-2 mb-1">
        <Zap size={20} className="text-amber-400" />
        <h1 className="text-2xl font-bold text-[#F0EEE9]">Cheat Sheets</h1>
      </div>
      <p className="text-sm text-[#8F8A80] mb-6">One printable page per topic: formulas, definitions, gotchas. Made for the morning bus ride 🚌</p>

      {/* Generator form */}
      <div className="bg-[#262624] border border-aria-border rounded-2xl p-4 mb-4">
        <input
          value={topic}
          onChange={e => setTopic(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') generate() }}
          placeholder="Topic — e.g. Quadratic equations"
          className="w-full bg-[#1A1918] border border-aria-border rounded-xl px-3 py-2.5 text-sm text-[#F0EEE9] outline-none focus:border-[#D97757]/60 mb-2"
        />
        <div className="flex flex-wrap gap-1.5 mb-3">
          <button
            onClick={() => setSubject('')}
            className={`text-[11px] px-2.5 py-1 rounded-full border transition-colors ${!subject ? 'bg-[#D97757] text-white border-[#D97757]' : 'bg-[#1A1918] text-[#9C968A] border-aria-border'}`}
          >
            Any subject
          </button>
          {SUBJECTS.map(s => (
            <button
              key={s}
              onClick={() => setSubject(subject === s ? '' : s)}
              className={`text-[11px] px-2.5 py-1 rounded-full border transition-colors ${subject === s ? 'bg-[#D97757] text-white border-[#D97757]' : 'bg-[#1A1918] text-[#9C968A] border-aria-border hover:border-[#D97757]/50'}`}
            >
              {s}
            </button>
          ))}
        </div>
        <button
          onClick={() => generate()}
          disabled={busy}
          className="w-full text-sm py-2.5 rounded-xl bg-[#D97757] text-white hover:bg-[#C15F3C] disabled:opacity-50 transition-colors"
        >
          {busy ? 'Building your one-pager…' : '⚡ Generate cheat sheet'}
        </button>
        <div className="flex flex-wrap gap-1.5 mt-3">
          {EXAMPLES.map(ex => (
            <button
              key={ex}
              onClick={() => { setTopic(ex); generate(ex) }}
              className="text-[11px] px-2.5 py-1 rounded-full bg-[#1A1918] border border-aria-border text-[#8F8A80] hover:text-[#CCC8BF] hover:border-[#D97757]/40 transition-colors"
            >
              {ex}
            </button>
          ))}
        </div>
      </div>

      {/* Result — print-friendly one-pager */}
      {sheet && (
        <div className="bg-[#FAF9F5] text-[#262624] rounded-2xl overflow-hidden mb-4">
          <div className="flex items-center justify-between px-4 py-2.5 bg-[#f0edff] border-b border-[#e2dcff] print:hidden">
            <span className="text-xs font-semibold text-[#5b4bc4]">⚡ One-pager — {topic}</span>
            <div className="flex items-center gap-1.5">
              <button onClick={copy} className="flex items-center gap-1 text-[11px] px-2.5 py-1 rounded-full bg-white border border-[#DDD9CF] text-[#6E6A62] hover:text-black transition-colors">
                {copied ? <Check size={12} className="text-green-600" /> : <Copy size={12} />} {copied ? 'Copied' : 'Copy'}
              </button>
              <button onClick={download} className="flex items-center gap-1 text-[11px] px-2.5 py-1 rounded-full bg-white border border-[#DDD9CF] text-[#6E6A62] hover:text-black transition-colors">
                <Download size={12} /> MD
              </button>
              <button onClick={() => window.print()} className="flex items-center gap-1 text-[11px] px-3 py-1 rounded-full bg-[#D97757] text-white hover:bg-[#C15F3C] transition-colors">
                <Printer size={12} /> Print
              </button>
            </div>
          </div>
          <div ref={printRef} className="cheatsheet-print px-5 py-4 prose prose-sm max-w-none prose-headings:text-[#262624] prose-strong:text-[#262624] prose-li:marker:text-[#D97757]">
            <ReactMarkdown remarkPlugins={[remarkGfm, remarkMath]} rehypePlugins={[rehypeKatex]}>
              {sheet}
            </ReactMarkdown>
          </div>
        </div>
      )}

      {!sheet && !busy && <RecentSheets onOpen={(r) => { setTopic(r.topic); setSubject(r.subject || ''); setSheet(r.sheet) }} />}

      <style>{`@media print { body * { visibility: hidden; } .cheatsheet-print, .cheatsheet-print * { visibility: visible; } .cheatsheet-print { position: absolute; left: 0; top: 0; width: 100%; } }`}</style>
    </div>
  )
}

function RecentSheets({ onOpen }) {
  let items = []
  try { items = JSON.parse(localStorage.getItem('aria_cheatsheets') || '[]') } catch {}
  if (!items.length) return <p className="text-xs text-[#8F8A80] text-center py-6">No cheat sheets yet — generate your first one above.</p>
  return (
    <div className="space-y-2">
      <p className="text-xs font-semibold text-[#8F8A80] uppercase tracking-wide">Recent</p>
      {items.slice(0, 8).map((r, i) => (
        <button
          key={i}
          onClick={() => onOpen(r)}
          className="w-full text-left bg-[#262624] border border-aria-border hover:border-[#D97757]/40 rounded-xl px-4 py-2.5 transition-colors"
        >
          <span className="block text-sm text-[#F0EEE9] truncate">⚡ {r.topic}</span>
          <span className="block text-[11px] text-[#8F8A80]">{r.subject || 'General'} · {new Date(r.ts).toLocaleDateString()}</span>
        </button>
      ))}
    </div>
  )
}
