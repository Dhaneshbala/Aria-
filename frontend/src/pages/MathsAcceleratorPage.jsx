import { useEffect, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import { getMathsTopics, generateMathsSet, submitMathsSet, getMathsMastery } from '../services/api'
import { showToast } from '../components/Toast'
import { Sigma, Clock, Lightbulb, AlertTriangle, Zap, Trophy, Lock } from 'lucide-react'

const MathText = ({ children, className }) => (
  <ReactMarkdown
    remarkPlugins={[remarkMath]}
    rehypePlugins={[rehypeKatex]}
    className={className}
    components={{ p: ({ children }) => <span>{children}</span> }}
  >
    {children || ''}
  </ReactMarkdown>
)

const TIER_LABELS = [
  { id: 'foundation', label: 'Foundation', hint: 'fluency pace' },
  { id: 'selective', label: 'Selective', hint: 'exam style' },
  { id: 'extension', label: 'Extension', hint: 'next stage' },
]

export default function MathsAcceleratorPage() {
  const [topicsData, setTopicsData] = useState(null)
  const [tier, setTier] = useState('selective')
  const [topicId, setTopicId] = useState('')
  const [count, setCount] = useState(5)
  const [timed, setTimed] = useState(true)
  const [secsLeft, setSecsLeft] = useState(0)
  const [questions, setQuestions] = useState([])
  const [sessionId, setSessionId] = useState(null)
  const [loading, setLoading] = useState(false)
  const [revealed, setRevealed] = useState({})
  const [marks, setMarks] = useState({}) // idx -> true/false self-mark
  const [mastery, setMastery] = useState({})
  const [submitted, setSubmitted] = useState(false)

  const topics = topicsData?.topics || []
  const extensionUnlocked = !topicsData?.extension_locked

  useEffect(() => {
    getMathsTopics().then(d => {
      setTopicsData(d)
      const first = d.topics?.[0]?.id || ''
      setTopicId(tid => (tid && d.topics?.find(t => t.id === tid)) ? tid : first)
    }).catch(() => { showToast("Couldn't load maths topics", 'error', 2500) })
    getMathsMastery().then(d => setMastery(d.mastery || {})).catch(() => { showToast("Couldn't load maths mastery", 'error', 2500) })

  }, [])

  const pickTopic = (id, isExtTopic) => {
    setTopicId(id)
    if (isExtTopic) setTier('extension')
    else if (tier === 'extension') setTier('selective')
  }

  useEffect(() => {
    if (!timed || questions.length === 0 || submitted) return
    setSecsLeft(questions.reduce((a, q) => a + (q.marks || 2), 0) * 120)
    const t = setInterval(() => setSecsLeft(s => Math.max(0, s - 1)), 1000)
    return () => clearInterval(t)

  }, [questions.length, submitted])

  const start = async () => {
    if (tier === 'extension' && !extensionUnlocked) {
      const c = topicsData?.extension_gate?.completion
      showToast(
        `🔒 Extension unlocks when every ${topicsData?.stage_label || ''} maths outcome is confident (${c?.confident ?? 0}/${c?.total ?? '?'}). Finish them in the Syllabus tracker.`,
        'error', 4200
      )
      return
    }
    setLoading(true)
    setQuestions([])
    setRevealed({})
    setMarks({})
    setSessionId(null)
    setSubmitted(false)
    try {
      const data = await generateMathsSet(topicId, tier, count)
      setQuestions(data.questions || [])
      setSessionId(data.session_id || null)
      if (!data.questions?.length) showToast('No questions — try again', 'error')
      else if (data.source === 'fallback') showToast('Offline bank — still exam-sharp', 'info')
    } catch (e) {
      showToast('Could not generate set: ' + e.message, 'error')
    } finally {
      setLoading(false)
    }
  }

  const toggleMark = (i, val) => {
    setMarks(m => ({ ...m, [i]: val }))
  }

  const submit = async () => {
    const total = questions.length
    const correct = Object.values(marks).filter(Boolean).length
    const mistakes = questions
      .map((q, i) => ({ q: q.question, correct: !!marks[i], answer: q.answer }))
      .filter(m => !m.correct)
      .slice(0, 10)
    try {
      await submitMathsSet(
        topicId,
        tier,
        correct,
        total,
        mistakes,
        sessionId,
        questions.map((q, i) => !!marks[i])
      )
      const m = await getMathsMastery().catch((e) => { console.warn('maths mastery refresh failed', e); return null })
      if (m) setMastery(m.mastery || {})
      setSubmitted(true)
      showToast(`Logged: ${correct}/${total} — mastery updated`, 'success')
    } catch (e) {
      showToast('Could not save mastery: ' + e.message, 'error')
    }
  }

  const activeTopic =
    topics.find(t => t.id === topicId) ||
    topicsData?.extension_topics?.find(t => t.id === topicId)
  const mmss = `${Math.floor(secsLeft / 60)}:${String(secsLeft % 60).padStart(2, '0')}`
  const score = Object.values(marks).filter(Boolean).length

  return (
    <div className="w-full px-6 lg:px-8 py-6 page-enter max-w-3xl mx-auto">
      <div className="flex items-center gap-2 mb-1">
        <Sigma size={20} className="text-[#D97757]" />
        <h1 className="text-lg font-semibold text-[#F0EEE9]">Maths Accelerator</h1>
        <span className="ml-2 text-[10px] px-2 py-0.5 rounded-full bg-[#D97757]/15 border border-[#D97757]/30 text-[#E89B7E]">
          {topicsData
            ? `${topicsData.stage_label}${topicsData.stage_years ? ` · Y${topicsData.stage_years}` : ''}`
            : 'your stage'}
        </span>
      </div>
      <p className="text-xs text-[#8F8A80] mb-5">
        {topicsData?.stream === 'extension' && 'Extension stream — working one stage ahead. '}
        Full worked solutions, traps, shortcuts — self-mark honestly.
      </p>

      {/* Topic grid */}
      <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 mb-1">
        {topics.map(t => {
          const m = mastery[t.id]
          return (
            <button key={t.id} onClick={() => pickTopic(t.id, false)}
              className={`text-left p-3 rounded-xl border text-xs transition-colors ${topicId === t.id ? 'border-[#D97757] bg-[#D97757]/10' : 'border-aria-border bg-[#262624] hover:border-[#5C5851]'}`}>
              <span className="block font-medium text-[#F0EEE9] text-[13px]">{t.name}</span>
              <span className="block text-[10px] text-[#8F8A80] mt-0.5">{t.focus.split(',')[0]}</span>
              {m?.attempts > 0 && (
                <span className="block mt-1.5 h-1 rounded-full bg-[#3B3835] overflow-hidden">
                  <span className={`block h-1 rounded-full ${m.accuracy >= 80 ? 'bg-green-500' : m.accuracy >= 60 ? 'bg-blue-500' : 'bg-amber-500'}`}
                    style={{ width: `${m.accuracy}%` }} />
                </span>
              )}
              {m?.attempts > 0 && <span className="block text-[10px] text-[#8F8A80] mt-1">{m.accuracy}% · {m.correct}/{m.attempts}</span>}
            </button>
          )
        })}
      </div>

      {/* Extension section */}
      <div className="mt-3 mb-4">
        <div className="flex items-center justify-between mb-1.5">
          <p className="text-[11px] uppercase tracking-wide text-[#8F8A80]">
            Extension · {topicsData?.extension_stage_label || 'next stage'}
            {topicsData?.extension_locked && ' 🔒'}
          </p>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
          {(topicsData?.extension_topics || []).map(t => {
            const m = mastery[t.id]
            return (
              <button key={t.id} onClick={() => pickTopic(t.id, true)}
                className={`text-left p-3 rounded-xl border text-xs transition-colors ${topicId === t.id ? 'border-amber-400 bg-amber-400/10' : 'border-aria-border bg-[#262624] hover:border-[#5C5851]'}`}>
                <span className="block font-medium text-[#F0EEE9] text-[13px]">{t.name}</span>
                <span className="block text-[10px] text-[#8F8A80] mt-0.5">{t.focus.split(',')[0]}</span>
                {m?.attempts > 0 && <span className="block text-[10px] text-[#8F8A80] mt-1">{m.accuracy}% · {m.correct}/{m.attempts}</span>}
              </button>
            )
          })}
        </div>
        {topicsData?.extension_locked && (
          <p className="text-[10px] text-[#8F8A80] mt-1.5 flex items-center gap-1">
            <Lock size={9} />
            Locked — finish every {topicsData?.stage_label || ''} maths outcome as confident in the Syllabus tracker ({topicsData?.extension_gate?.completion?.confident ?? 0}/{topicsData?.extension_gate?.completion?.total ?? '?'}).
          </p>
        )}
      </div>
      {activeTopic && <p className="text-[11px] text-[#8F8A80] mb-3">Focus: {activeTopic.focus} · Needs: {activeTopic.prereq}</p>}

      {/* Tier + options */}
      <div className="flex gap-2 mb-3">
        {TIER_LABELS.map(t => (
          <button key={t.id} onClick={() => setTier(t.id)}
            className={`flex-1 py-2 rounded-xl text-xs transition-colors ${tier === t.id ? 'bg-[#D97757] text-white' : 'bg-[#262624] border border-aria-border text-[#8F8A80] hover:text-[#F0EEE9]'} ${t.id === 'extension' && !extensionUnlocked ? 'opacity-60' : ''}`}>
            <span className="block font-medium capitalize">{t.label}{t.id === 'extension' && !extensionUnlocked ? ' 🔒' : ''}</span>
            <span className="block text-[10px] opacity-70">{t.hint}</span>
          </button>
        ))}
      </div>
      {topicsData?.tiers?.[tier] && (
        <p className="text-[11px] text-[#8F8A80] mb-3">
          {topicsData.tiers[tier].desc} · {topicsData.tiers[tier].marks_hint}
        </p>
      )}

      <div className="flex items-center gap-3 mb-4">
        <span className="text-xs text-[#8F8A80]">Questions:</span>
        {[3, 5, 8].map(n => (
          <button key={n} onClick={() => setCount(n)}
            className={`w-10 h-8 rounded-lg text-xs ${count === n ? 'bg-[#D97757] text-white' : 'bg-[#262624] border border-aria-border text-[#8F8A80]'}`}>{n}</button>
        ))}
        <label className="ml-auto flex items-center gap-1.5 text-xs text-[#8F8A80] cursor-pointer">
          <input type="checkbox" checked={timed} onChange={e => setTimed(e.target.checked)} className="accent-[#D97757]" />
          <Clock size={12} /> Timed (2 min/mark)
        </label>
        <button onClick={start} disabled={loading}
          className="px-5 py-2 rounded-xl bg-[#D97757] hover:bg-[#C15F3C] text-white text-sm font-medium disabled:opacity-50">
          {loading ? 'Writing…' : 'Generate set'}
        </button>
      </div>

      {questions.length > 0 && timed && !submitted && (
        <div className={`mb-4 text-center text-sm font-mono ${secsLeft === 0 ? 'text-red-400' : 'text-[#E89B7E]'}`}>
          ⏱ {secsLeft === 0 ? 'Time! Finish up + self-mark.' : `${mmss} left`}
        </div>
      )}

      {/* Questions */}
      <div className="space-y-3">
        {questions.map((q, i) => (
          <div key={i} className="bg-[#262624] border border-aria-border rounded-2xl p-4">
            <div className="flex items-start justify-between gap-2">
              <p className="text-sm text-[#F0EEE9] flex-1">Q{i + 1}. <MathText>{q.question}</MathText></p>
              <span className="text-[10px] px-2 py-0.5 rounded-full bg-[#3B3835] text-[#8F8A80] shrink-0">[{q.marks} marks]</span>
            </div>
            {!revealed[i] ? (
              <button onClick={() => setRevealed(r => ({ ...r, [i]: true }))}
                className="mt-3 text-xs px-3 py-1.5 rounded-lg bg-[#3B3835] hover:bg-[#45423C] text-[#CCC8BF]">
                Reveal solution
              </button>
            ) : (
              <div className="mt-3 space-y-2 text-xs">
                <div className="p-2.5 rounded-lg bg-[#1F1E1D] border border-aria-border">
                  <p className="text-[#8F8A80] font-medium mb-1">Solution</p>
                  <ol className="list-decimal ml-4 space-y-1 text-[#A8A196]">
                    {(q.solution_steps || []).map((s, j) => <li key={j}><MathText>{s}</MathText></li>)}
                  </ol>
                  <p className="mt-2 text-green-300">Answer: <MathText>{q.answer}</MathText></p>
                </div>
                {q.trap && <p className="flex gap-1.5 text-amber-300/90"><AlertTriangle size={12} className="shrink-0 mt-0.5" /><MathText>{q.trap}</MathText></p>}
                {q.shortcut && <p className="flex gap-1.5 text-[#E89B7E]"><Zap size={12} className="shrink-0 mt-0.5" /><MathText>{q.shortcut}</MathText></p>}
                <div className="flex gap-2 pt-1">
                  <span className="text-[11px] text-[#8F8A80] flex items-center gap-1"><Lightbulb size={11} /> Self-mark:</span>
                  <button onClick={() => toggleMark(i, true)}
                    className={`text-[11px] px-3 py-1 rounded-full border ${marks[i] === true ? 'bg-green-500/20 border-green-500/50 text-green-300' : 'border-[#45423C] text-[#8F8A80]'}`}>✓ Got it</button>
                  <button onClick={() => toggleMark(i, false)}
                    className={`text-[11px] px-3 py-1 rounded-full border ${marks[i] === false ? 'bg-red-500/20 border-red-500/50 text-red-300' : 'border-[#45423C] text-[#8F8A80]'}`}>✗ Missed</button>
                </div>
              </div>
            )}
          </div>
        ))}
      </div>

      {questions.length > 0 && !submitted && (
        <button onClick={submit}
          className="mt-4 w-full py-3 rounded-xl bg-green-600 hover:bg-green-500 text-white text-sm font-medium flex items-center justify-center gap-2">
          <Trophy size={14} /> Log {score}/{questions.length} to mastery
        </button>
      )}
      {submitted && (
        <div className="mt-4 p-3 rounded-xl bg-green-500/10 border border-green-500/30 text-green-300 text-xs text-center">
          ✓ Saved — {score}/{questions.length}. Weak sets repeat automatically in Exam Countdown.
        </div>
      )}
    </div>
  )
}
