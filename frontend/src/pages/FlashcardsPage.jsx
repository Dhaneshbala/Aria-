import { useState, useEffect, useCallback, useRef } from 'react'
import { generateFlashcards, bulkAddSrCards, importSrCsv, exportSrCsv } from '../services/api'
import { startTask, cancelTask, useBgTask } from '../services/tasks'
import { useStore } from '../store'
import { showToast } from '../components/Toast'
import { CreditCard, RotateCcw, Shuffle, Send, ChevronLeft, ChevronRight, Check, X, Sparkles, Target, Zap, FileUp, FileDown } from 'lucide-react'

export default function FlashcardsPage() {
  const { studyTools, setStudyTool } = useStore()
  const saved = studyTools.flashcards
  const [topic, setTopic] = useState(saved.topic || '')
  const [count, setCount] = useState(saved.count || 10)
  const [cards, setCards] = useState(saved.cards || [])
  const [order, setOrder] = useState(saved.order || [])
  const [idx, setIdx] = useState(saved.idx || 0)
  const [flipped, setFlipped] = useState(saved.flipped || false)
  const [known, setKnown] = useState(() => {
    const k = saved.known
    if (k instanceof Set) return k
    if (Array.isArray(k)) return new Set(k)
    return new Set()
  })
  const [loading, setLoading] = useState(
    () => useStore.getState().bgTasks?.flashcards?.status === 'running'
  )
  const [sessionDone, setSessionDone] = useState(false)
  const [streak, setStreak] = useState(0)
  const csvInputRef = useRef()
  const [csvBusy, setCsvBusy] = useState(false)
  const bg = useBgTask('flashcards')
  const mountedRef = useRef(true)
  useEffect(() => () => { mountedRef.current = false }, [])

  // Adopt a background run when returning to this page mid-generation,
  // or a result that landed in the store while we were away.
  useEffect(() => {
    if (bg?.status === 'running') {
      setLoading(true)
      if (bg.topic && !topic) setTopic(bg.topic)
    }

  }, [])
  useEffect(() => {
    if (bg?.status === 'done' && cards.length === 0 && saved.cards?.length) {
      const c = saved.cards
      setCards(c)
      setOrder(saved.order?.length ? saved.order : c.map((_, i) => i))
      setIdx(0); setFlipped(false); setKnown(new Set()); setStreak(0)
      setTopic(saved.topic || topic)
      setLoading(false)
    } else if ((bg?.status === 'error' || bg?.status === 'cancelled') && loading && cards.length === 0) {
      setLoading(false)
      if (bg.status === 'error' && bg.error) showToast(bg.error, 'error')
    }

  }, [bg?.status])

  useEffect(() => {
    setStudyTool('flashcards', { cards, order, idx, flipped, known: Array.from(known), topic, count })
  }, [cards, order, idx, flipped, known, topic, count])

  const generate = async () => {
    if (!topic.trim()) return
    const t = topic.trim(), n = count
    setLoading(true); setSessionDone(false)
    try {
      // Background-safe: navigate away and the cards still land in the store.
      const data = await startTask('flashcards', {
        label: `Flashcards: ${t}`,
        page: '/create',
        topic: t,
        run: (signal) => generateFlashcards(t, n, signal),
        onDone: (d) => {
          const c = d.cards || []
          setStudyTool('flashcards', {
            cards: c, order: c.map((_, i) => i), idx: 0,
            flipped: false, known: [], topic: t, count: n,
          })
        },
      })
      if (!mountedRef.current) return
      const c = data.cards || []
      setCards(c)
      setOrder(c.map((_, i) => i))
      setIdx(0); setFlipped(false); setKnown(new Set()); setStreak(0)
    } catch (e) {
      if (!mountedRef.current) return
      if (e?.name !== 'AbortError') showToast('Failed to generate flashcards', 'error')
    }
    if (mountedRef.current) setLoading(false)
  }

  const cancelGenerate = () => {
    cancelTask('flashcards')
    setLoading(false)
  }

  const shuffle = () => {
    setOrder(o => [...o].sort(() => Math.random() - 0.5))
    setIdx(0); setFlipped(false)
  }

  const markKnown = () => {
    const cardIdx = order[idx]
    setKnown(k => new Set([...k, cardIdx]))
    setStreak(s => s + 1)
    advance()
  }

  const markUnknown = () => {
    setStreak(0)
    advance()
  }

  const advance = () => {
    setFlipped(false)
    if (idx + 1 >= order.length) {
      setSessionDone(true)
    } else {
      setIdx(i => i + 1)
    }
  }

  const next = () => { setFlipped(false); if (idx + 1 < order.length) setIdx(i => i + 1) }
  const prev = () => { setFlipped(false); if (idx > 0) setIdx(i => i - 1) }

  const currentCard = cards[order[idx]]

  const sendToSpacedRep = async () => {
    if (!cards.length) return
    try {
      await bulkAddSrCards(cards, topic || 'general')
      showToast(`${cards.length} cards sent to Spaced Repetition!`, 'success')
    } catch { showToast('Failed to send cards', 'error') }
  }

  const handleImportCsv = async (file) => {
    if (!file) return
    setCsvBusy(true)
    try {
      const res = await importSrCsv(file, topic.trim() || 'general')
      if (res.status === 'imported') {
        showToast(`${res.count} cards imported to Spaced Repetition (subject: ${topic.trim() || 'general'})`, 'success')
      } else {
        showToast(res.error || 'Import failed', 'error')
      }
    } catch { showToast('Import failed', 'error') }
    setCsvBusy(false)
  }

  const handleExportCsv = async () => {
    setCsvBusy(true)
    try {
      const resp = await exportSrCsv(topic.trim() || undefined)
      const blob = await resp.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = 'aria_flashcards.csv'
      a.click()
      URL.revokeObjectURL(url)
      showToast('Flashcards exported as CSV', 'success')
    } catch { showToast('Export failed', 'error') }
    setCsvBusy(false)
  }

  const restart = () => {
    setIdx(0); setFlipped(false); setKnown(new Set()); setStreak(0); setSessionDone(false)
  }

  const handleKeyDown = useCallback((e) => {
    if (cards.length === 0 || sessionDone) return
    if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); setFlipped(f => !f) }
    if (e.key === 'ArrowRight') next()
    if (e.key === 'ArrowLeft') prev()
    if (e.key === '1' || e.key === 'y' || e.key === 'Y') markKnown()
    if (e.key === '2' || e.key === 'n' || e.key === 'N') markUnknown()
  }, [cards.length, order.length, idx, sessionDone])

  useEffect(() => {
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [handleKeyDown])

  const reviewed = known.size
  const remaining = order.length - (idx + 1)
  const accuracy = reviewed > 0 ? Math.round((reviewed / (reviewed + (idx + 1 - reviewed))) * 100) : 0

  // ── Generate Screen ──────────────────────────────────────────────────────
  if (cards.length === 0 && !loading) {
    return (
      <div className="h-full flex flex-col items-center justify-center px-4">
        <div className="w-20 h-20 rounded-2xl bg-gradient-to-br from-[#D97757] to-[#C15F3C] flex items-center justify-center mb-6 shadow-lg shadow-[#D97757]/20">
          <CreditCard size={36} className="text-white" />
        </div>
        <h1 className="text-2xl font-bold text-[#F0EEE9] mb-2">Flashcards</h1>
        <p className="text-sm text-[#8F8A80] mb-8 max-w-xs text-center">Generate AI-powered flashcards for any topic and memorise them with spaced repetition</p>

        <div className="w-full max-w-sm space-y-4">
          <input value={topic} onChange={e => setTopic(e.target.value)} onKeyDown={e => e.key === 'Enter' && generate()}
            placeholder="What do you want to study?"
            className="w-full bg-[#302E2C] border border-[#4A4642] rounded-xl px-4 py-3 text-sm text-[#F0EEE9] placeholder-[#6E6A62] outline-none focus:border-[#D97757] transition-colors" />
          <div className="flex items-center justify-between">
            <span className="text-xs text-[#8F8A80]">Number of cards</span>
            <div className="flex gap-1.5">
              {[5, 10, 15, 20].map(n => (
                <button key={n} onClick={() => setCount(n)}
                  className={`w-10 h-8 rounded-lg text-xs font-medium transition-all ${
                    count === n ? 'bg-[#D97757] text-white shadow-md shadow-[#D97757]/20' : 'bg-[#302E2C] border border-[#4A4642] text-[#8F8A80] hover:border-[#D97757]/50'
                  }`}>{n}</button>
              ))}
            </div>
          </div>
          <button onClick={generate} disabled={!topic.trim()}
            className="w-full py-3 rounded-xl bg-gradient-to-r from-[#D97757] to-[#C15F3C] text-white text-sm font-semibold disabled:opacity-40 hover:shadow-lg hover:shadow-[#D97757]/20 transition-all active:scale-[0.98]">
            Generate Flashcards
          </button>
          <div className="flex gap-2 pt-1">
            <button onClick={() => csvInputRef.current.click()} disabled={csvBusy}
              className="flex-1 flex items-center justify-center gap-1.5 py-2 rounded-xl bg-[#302E2C] border border-[#4A4642] text-[#8F8A80] text-xs hover:text-[#F0EEE9] hover:border-[#5C5851] disabled:opacity-40 transition-colors">
              <FileUp size={12} /> Import CSV
            </button>
            <button onClick={handleExportCsv} disabled={csvBusy}
              className="flex-1 flex items-center justify-center gap-1.5 py-2 rounded-xl bg-[#302E2C] border border-[#4A4642] text-[#8F8A80] text-xs hover:text-[#F0EEE9] hover:border-[#5C5851] disabled:opacity-40 transition-colors">
              <FileDown size={12} /> Export CSV
            </button>
            <input ref={csvInputRef} type="file" accept=".csv,text/csv" className="hidden"
              onChange={e => { handleImportCsv(e.target.files[0]); e.target.value = '' }} />
          </div>
          <p className="text-[10px] text-[#8F8A80] text-center">
            CSV format: <code className="text-[#8F8A80]">front,back</code> — imports into Spaced Repetition
          </p>
        </div>
      </div>
    )
  }

  // ── Loading Screen ───────────────────────────────────────────────────────
  if (loading) {
    return (
      <div className="h-full flex flex-col items-center justify-center gap-4">
        <div className="relative">
          <div className="w-16 h-16 border-4 border-[#4A4642] border-t-[#D97757] rounded-full animate-spin" />
          <Sparkles size={20} className="text-[#D97757] absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 animate-pulse" />
        </div>
        <div className="text-center">
          <p className="text-sm text-[#F0EEE9] font-medium">Creating flashcards</p>
          <p className="text-xs text-[#8F8A80] mt-1">for "{topic}" — keeps working if you leave this page</p>
          <button onClick={cancelGenerate} className="mt-3 px-4 py-1.5 rounded-full bg-[#2a2a2e] text-xs text-[#8F8A80] hover:text-[#F0EEE9]">Cancel</button>
        </div>
      </div>
    )
  }

  // ── Session Complete Screen ──────────────────────────────────────────────
  if (sessionDone) {
    return (
      <div className="h-full flex flex-col items-center justify-center px-4">
        <div className="w-20 h-20 rounded-full bg-green-500/10 border border-green-500/20 flex items-center justify-center mb-6">
          <Check size={36} className="text-green-400" />
        </div>
        <h1 className="text-2xl font-bold text-[#F0EEE9] mb-2">Session Complete!</h1>
        <p className="text-sm text-[#8F8A80] mb-8">You reviewed all {order.length} cards</p>

        <div className="grid grid-cols-3 gap-4 mb-8 w-full max-w-sm">
          <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 text-center">
            <div className="text-2xl font-bold text-green-400">{reviewed}</div>
            <div className="text-[10px] text-[#8F8A80] mt-1">Known</div>
          </div>
          <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 text-center">
            <div className="text-2xl font-bold text-[#D97757]">{order.length - reviewed}</div>
            <div className="text-[10px] text-[#8F8A80] mt-1">To Review</div>
          </div>
          <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 text-center">
            <div className="text-2xl font-bold text-[#f59e0b]">{accuracy}%</div>
            <div className="text-[10px] text-[#8F8A80] mt-1">Accuracy</div>
          </div>
        </div>

        <div className="w-full max-w-sm space-y-2">
          <button onClick={sendToSpacedRep}
            className="w-full flex items-center justify-center gap-2 py-3 rounded-xl bg-[#D97757]/10 border border-[#D97757]/20 text-[#D97757] text-sm font-medium hover:bg-[#D97757]/20 transition-colors">
            <Send size={14} /> Send all to Spaced Repetition
          </button>
          <button onClick={restart}
            className="w-full flex items-center justify-center gap-2 py-3 rounded-xl bg-[#302E2C] border border-[#4A4642] text-[#8F8A80] text-sm font-medium hover:text-[#F0EEE9] hover:border-[#5C5851] transition-colors">
            <RotateCcw size={14} /> Review Again
          </button>
          <button onClick={() => { setCards([]); setSessionDone(false) }}
            className="w-full py-2 text-xs text-[#8F8A80] hover:text-[#8F8A80] transition-colors">
            New Topic
          </button>
        </div>
      </div>
    )
  }

  // ── Main Flashcard View ──────────────────────────────────────────────────
  return (
    <div className="h-full flex flex-col px-4 py-4 w-full">
      {/* Header */}
      <div className="flex items-center justify-between mb-3 flex-shrink-0">
        <div className="flex items-center gap-3">
          <h2 className="text-sm font-semibold text-[#F0EEE9]">{topic}</h2>
          <span className="text-[10px] px-2 py-0.5 rounded-full bg-[#D97757]/10 text-[#D97757] border border-[#D97757]/20">
            {idx + 1} / {order.length}
          </span>
        </div>
        <div className="flex items-center gap-2">
          {streak >= 3 && (
            <span className="flex items-center gap-1 text-[10px] text-[#f59e0b] bg-[#f59e0b]/10 px-2 py-0.5 rounded-full border border-[#f59e0b]/20">
              <Zap size={10} /> {streak} streak
            </span>
          )}
          <button onClick={shuffle} className="p-1.5 rounded-lg text-[#8F8A80] hover:text-[#A8A196] hover:bg-[#302E2C] transition-colors" title="Shuffle">
            <Shuffle size={14} />
          </button>
        </div>
      </div>

      {/* Progress dots */}
      <div className="flex gap-1 mb-4 flex-shrink-0">
        {order.map((cardIdx, i) => (
          <div key={i} className={`flex-1 h-1 rounded-full transition-all ${
            i < idx ? (known.has(order[i]) ? 'bg-green-400' : 'bg-red-400') :
            i === idx ? 'bg-[#D97757]' : 'bg-[#3B3835]'
          }`} />
        ))}
      </div>

      {/* Stats bar */}
      <div className="flex items-center justify-between text-[10px] text-[#8F8A80] mb-4 flex-shrink-0">
        <span className="flex items-center gap-1"><Check size={10} className="text-green-400" /> {reviewed} known</span>
        <span>{remaining} remaining</span>
        <Target size={10} className="text-[#D97757]" />
      </div>

      {/* Card */}
      <div className="flex-1 flex items-center justify-center min-h-0 mb-4">
        <div
          onClick={() => setFlipped(!flipped)}
          role="button"
          tabIndex={0}
          onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setFlipped(f => !f) } }}
          aria-label="Flashcard — press Enter or Space to flip"
          className={`w-full max-w-lg aspect-[4/3] flex flex-col items-center justify-center text-center cursor-pointer rounded-2xl border-2 p-8 transition-all duration-300 select-none ${
            flipped
              ? 'bg-gradient-to-br from-[#D97757]/10 to-[#C15F3C]/10 border-[#D97757]/40 shadow-lg shadow-[#D97757]/10'
              : 'bg-gradient-to-br from-[#302E2C] to-[#1A1918] border-[#4A4642] hover:border-[#D97757]/30 hover:shadow-lg hover:shadow-[#D97757]/5'
          }`}
        >
          <div className={`text-[10px] uppercase tracking-widest mb-4 font-medium ${
            flipped ? 'text-[#D97757]' : 'text-[#8F8A80]'
          }`}>
            {flipped ? 'Answer' : 'Question'}
          </div>
          <p className={`leading-relaxed ${flipped ? 'text-lg text-[#06b6d4]' : 'text-xl text-[#F0EEE9]'}`}>
            {flipped ? currentCard.back : currentCard.front}
          </p>
          <div className="mt-auto pt-4">
            <p className="text-[10px] text-[#84807A]">
              {flipped ? 'Press space or click to go back' : 'Click or press space to reveal'}
            </p>
          </div>
        </div>
      </div>

      {/* Controls */}
      <div className="flex items-center gap-3 flex-shrink-0 pb-2">
        <button onClick={prev} disabled={idx === 0}
          className="p-3 rounded-xl bg-[#302E2C] border border-[#4A4642] text-[#8F8A80] hover:text-[#F0EEE9] hover:border-[#5C5851] disabled:opacity-30 disabled:cursor-not-allowed transition-all">
          <ChevronLeft size={18} />
        </button>

        <div className="flex-1 flex gap-2">
          {flipped ? (
            <>
              <button onClick={markUnknown}
                className="flex-1 flex items-center justify-center gap-2 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm font-medium hover:bg-red-500/20 transition-all active:scale-[0.98]">
                <X size={14} /> Don't Know
              </button>
              <button onClick={markKnown}
                className="flex-1 flex items-center justify-center gap-2 py-3 rounded-xl bg-green-500/10 border border-green-500/20 text-green-400 text-sm font-medium hover:bg-green-500/20 transition-all active:scale-[0.98]">
                <Check size={14} /> Got It
              </button>
            </>
          ) : (
            <button onClick={() => setFlipped(true)}
              className="flex-1 py-3 rounded-xl bg-gradient-to-r from-[#D97757] to-[#C15F3C] text-white text-sm font-semibold hover:shadow-lg hover:shadow-[#D97757]/20 transition-all active:scale-[0.98]">
              Reveal Answer
            </button>
          )}
        </div>

        <button onClick={next} disabled={idx >= order.length - 1}
          className="p-3 rounded-xl bg-[#302E2C] border border-[#4A4642] text-[#8F8A80] hover:text-[#F0EEE9] hover:border-[#5C5851] disabled:opacity-30 disabled:cursor-not-allowed transition-all">
          <ChevronRight size={18} />
        </button>
      </div>

      {/* Bottom actions */}
      <div className="flex items-center justify-between flex-shrink-0 pt-2 border-t border-[#302E2C]">
        <button onClick={sendToSpacedRep}
          className="flex items-center gap-1.5 text-[10px] text-[#D97757] hover:text-[#E89B7E] transition-colors">
          <Send size={10} /> Send to Spaced Rep
        </button>
        <div className="flex gap-3 text-[10px] text-[#8F8A80]">
          <span><kbd className="px-1 py-0.5 rounded bg-[#302E2C] border border-[#4A4642]">Space</kbd> flip</span>
          <span><kbd className="px-1 py-0.5 rounded bg-[#302E2C] border border-[#4A4642]">Y</kbd> know</span>
          <span><kbd className="px-1 py-0.5 rounded bg-[#302E2C] border border-[#4A4642]">N</kbd> don't know</span>
        </div>
        <button onClick={() => { setCards([]); setSessionDone(false) }}
          className="text-[10px] text-[#8F8A80] hover:text-[#8F8A80] transition-colors">
          New Topic
        </button>
      </div>
    </div>
  )
}
