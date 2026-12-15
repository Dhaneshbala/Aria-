import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { showToast } from '../components/Toast'
import { apiFetch, API_BASE as API } from '../services/api'
import { Lock, Unlock, TrendingUp } from 'lucide-react'

const NEXT = { none: 'learning', learning: 'confident', confident: 'none' }
const DOT = { none: 'bg-[#6E6A62]', learning: 'bg-amber-400', confident: 'bg-green-400' }

/**
 * SyllabusPage — NSW outcomes tracker with per-stage browsing (§14A).
 * Tap a code to cycle none → learning → confident; Practice asks ARIA
 * about it. Stages above the student's year are locked until every
 * outcome of that subject is confident — ADVANCE then moves that one
 * subject to the next stage's content.
 */
export default function SyllabusPage() {
  const navigate = useNavigate()
  const [overview, setOverview] = useState(null)
  const [kla, setKla] = useState(null)
  const [outcomes, setOutcomes] = useState([])
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)

  const loadOverview = async (stage = null) => {
    try {
      const r = await apiFetch(
        `${API}/v2/syllabus/overview${stage ? `?stage=${encodeURIComponent(stage)}` : ''}`
      )
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      setOverview(await r.json())
    } catch (e) {
      console.warn('syllabus overview failed', e)
      showToast('Could not load syllabus', 'error', 2500)
    }
  }

  useEffect(() => { loadOverview() }, [])

  const openSubject = async (k) => {
    if (!overview) return
    setKla(k)
    setLoading(true)
    try {
      const r = await apiFetch(
        `${API}/v2/syllabus/outcomes?kla=${encodeURIComponent(k)}&stage=${overview.stage}`
      )
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      setOutcomes((await r.json()).outcomes || [])
    } catch (e) {
      console.warn('syllabus outcomes failed', e)
      showToast('Could not load outcomes', 'error', 2500)
    }
    setLoading(false)
  }

  const cycle = async (code, status) => {
    const next = NEXT[status] || 'learning'
    setOutcomes(os => os.map(o => (o.code === code ? { ...o, status: next } : o)))
    try {
      await apiFetch(`${API}/v2/syllabus/progress`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kla, stage: overview.stage, code, status: next }),
      })
      loadOverview(overview.stage)
    } catch (e) {
      console.warn('syllabus save failed', e)
    }
  }

  const advance = async (subjectKla) => {
    if (busy) return
    setBusy(true)
    try {
      const r = await apiFetch(`${API}/v2/syllabus/advance`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kla: subjectKla }),
      })
      const data = await r.json().catch(() => ({}))
      if (!r.ok) {
        const msg = data?.error?.message || data?.detail || 'Stage locked'
        showToast(`🔒 ${msg}`, 'error', 4200)
        return
      }
      showToast(`🎉 Advanced to ${data.advanced_to_label} — new content unlocked`, 'success', 3500)
      setKla(null)
      loadOverview()
    } catch (e) {
      showToast('Advance failed: ' + e.message, 'error', 3000)
    } finally {
      setBusy(false)
    }
  }

  const retreat = async (subjectKla) => {
    if (busy) return
    setBusy(true)
    try {
      await apiFetch(`${API}/v2/syllabus/retreat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kla: subjectKla }),
      })
      showToast('Back to your grade\'s stage', 'info', 2000)
      setKla(null)
      loadOverview()
    } finally {
      setBusy(false)
    }
  }

  const pickStage = async (code) => {
    await loadOverview(code)
    setKla(null)
  }

  const practice = (code, name) => {
    try {
      sessionStorage.setItem(
        'aria_chat_prefill',
        `Teach me NSW syllabus outcome ${code} (${name}, stage ${overview?.stage_label || overview?.stage}): explain it simply, give an example, then quiz me with 3 questions.`
      )
    } catch {}
    navigate('/chat')
  }

  if (!overview) {
    return (
      <div className="flex flex-col items-center justify-center h-full gap-2 text-[#8F8A80]">
        <p className="text-3xl">📚</p>
        <p className="text-sm">Loading syllabus…</p>
      </div>
    )
  }

  const studentStage = overview.student_stage

  return (
    <div className="flex flex-col h-full w-full max-w-2xl mx-auto px-4 py-6 overflow-y-auto">
      <h1 className="text-xl font-bold text-[#F0EEE9]">Syllabus · {overview.stage_label || overview.stage}</h1>
      <p className="text-xs text-[#8F8A80] mt-1 mb-2">
        {overview.stage_years ? `Years ${overview.stage_years}. ` : ''}
        Tap a code to cycle none → learning → confident. Practice drills it in chat.
      </p>

      {/* Stage switcher */}
      <div className="flex flex-wrap gap-1.5 mb-4">
        {(overview.stages || []).map(stg => {
          const active = overview.stage === stg.code
          const locked = !(stg.code <= studentStage) && !overview.is_admin
          return (
            <button
              key={stg.code}
              onClick={() => (locked
                ? showToast("🔒 Locked — finish your current stage's outcomes and press ADVANCE, or ask an admin", 'info', 3200)
                : pickStage(stg.code))}
              className={`px-2.5 py-1 rounded-full text-[11px] border transition-colors ${
                active
                  ? 'bg-[#D97757] text-white border-[#D97757]'
                  : locked
                    ? 'bg-[#262624] text-[#8A8578] border-aria-border'
                    : 'bg-[#262624] text-[#A8A196] border-aria-border hover:border-[#D97757]/40'
              }`}
              title={stg.years ? `${stg.name} · Years ${stg.years}` : stg.name}>
              {locked && <Lock size={9} className="inline mr-0.5 -mt-0.5" />}
              {stg.name.replace('Stage ', 'S').replace('Early Stage 1', 'ES1')}{stg.years ? ` (${stg.years})` : ''}
            </button>
          )
        })}
      </div>

      {!kla ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          {overview.subjects.map(s => {
            const completion = s.total ? s.confident / s.total : 1
            const canAdvance = (!s.total || completion === 1) && s.effective_stage !== 'S6'
            const isExtension = s.stream === 'extension'
            const showAdvance = s.is_own_stage && s.effective_stage === overview.stage
            return (
              <div key={s.kla}
                role="button"
                tabIndex={0}
                className="text-left p-4 rounded-2xl bg-[#2A2827] border border-[#302E2C] hover:border-[#4A4642] transition-colors cursor-pointer focus:outline-none focus:ring-1 focus:ring-aria-accent/50"
                onClick={() => openSubject(s.kla)}
                onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openSubject(s.kla) } }}>
                <div className="flex items-center justify-between mb-2">
                  <p className="text-sm font-medium text-[#F0EEE9]">{s.name}</p>
                  <p className="text-xs text-[#E89B7E]">{s.pct}%</p>
                </div>
                <div className="w-full bg-[#131314] rounded-full h-2 overflow-hidden mb-2">
                  <div className="bg-gradient-to-r from-[#D97757] to-[#E4B586] h-2 rounded-full" style={{ width: `${s.pct}%` }} />
                </div>
                <p className="text-[11px] text-[#8F8A80]">
                  {s.confident}/{s.total || 0} confident{s.learning ? ` · ${s.learning} learning` : ''}
                </p>
                <div className="flex items-center gap-2 mt-2">
                  {isExtension && (
                    <span className="text-[10px] px-2 py-0.5 rounded-full bg-[#D97757]/15 border border-[#D97757]/30 text-[#E89B7E]">
                      Extension → {s.effective_label}
                    </span>
                  )}
                  {showAdvance && canAdvance && (
                    <button onClick={e => { e.stopPropagation(); advance(s.kla) }} disabled={busy}
                      className="text-[10px] px-2 py-0.5 rounded-full bg-green-500/15 border border-green-500/40 text-green-300 hover:bg-green-500/25 disabled:opacity-50 flex items-center gap-1">
                      <TrendingUp size={9} /> ADVANCE{s.total ? '' : ' (no outcomes here)'}
                    </button>
                  )}
                  {showAdvance && !canAdvance && s.total > 0 && (
                    <span className="text-[10px] text-[#8A8578] flex items-center gap-1">
                      <Unlock size={9} />
                      {s.confident}/{s.total} to advance
                    </span>
                  )}
                  {isExtension && (
                    <button onClick={e => { e.stopPropagation(); retreat(s.kla) }} disabled={busy}
                      className="text-[10px] text-[#8A8578] hover:text-[#9C968A] disabled:opacity-50">
                      ✕ back
                    </button>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      ) : (
        <div>
          <button onClick={() => setKla(null)}
            className="text-xs text-[#E89B7E] hover:underline mb-3">← All subjects</button>
          {loading ? (
            <p className="text-sm text-[#8F8A80]">Loading outcomes…</p>
          ) : (
            <div className="space-y-2">
              {outcomes.map(o => (
                <div key={o.code}
                  className="flex items-center gap-3 p-3 rounded-xl bg-[#2A2827] border border-[#302E2C]">
                  <button onClick={() => cycle(o.code, o.status)}
                    aria-label={`Mark ${o.code} as ${NEXT[o.status] || 'learning'}`}
                    className={`w-3 h-3 rounded-full flex-shrink-0 ${DOT[o.status] || DOT.none}`} />
                  <span className="text-sm font-mono text-[#F0EEE9]">{o.code}</span>
                  <span className="text-[10px] text-[#8F8A80] uppercase">{o.status}</span>
                  <button onClick={() => practice(o.code, overview.subjects.find(s => s.kla === kla)?.name || kla)}
                    className="ml-auto text-xs text-[#E89B7E] hover:underline flex-shrink-0">
                    Practice →
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
