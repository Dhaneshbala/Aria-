import { useStore } from '../store'
import { getHealth, getDiagnostics } from '../services/api'
import { useEffect, useState } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import {
  Eye, ClipboardList, FileText, Layers, NotebookPen, PenLine,
  Youtube as YoutubeIcon, Search, Image as ImageIcon, Shapes, Sigma,
  AlignLeft, Lightbulb, Code, FunctionSquare, History, Bot, Monitor,
  Brain, Zap, Flame, MessageCircleQuestion, Drama,
} from 'lucide-react'

/* Intent badges — quiet line icons + text, no emoji glyphs (Claude style). */
const INTENT_BADGES = {
  image_analysis:   { icon: Eye,               text: 'Vision' },
  quiz:             { icon: ClipboardList,     text: 'Quiz' },
  exam_mode:        { icon: FileText,          text: 'Exam' },
  flashcard:        { icon: Layers,            text: 'Flashcards' },
  notes:            { icon: NotebookPen,       text: 'Notes' },
  worksheet_solver: { icon: PenLine,           text: 'Worksheet' },
  youtube:          { icon: YoutubeIcon,       text: 'YouTube' },
  web_search:       { icon: Search,            text: 'Search' },
  image_gen:        { icon: ImageIcon,         text: 'Image Gen' },
  diagram:          { icon: Shapes,            text: 'Diagram' },
  math:             { icon: Sigma,             text: 'Maths' },
  summary:          { icon: AlignLeft,         text: 'Summary' },
  explain:          { icon: Lightbulb,         text: 'Explain' },
  doc_chat:         { icon: FileText,          text: 'Document' },
  coding:           { icon: Code,              text: 'Code' },
  essay_feedback:   { icon: PenLine,           text: 'Essay' },
  formula:          { icon: FunctionSquare,    text: 'Formula' },
  timeline:         { icon: History,           text: 'Timeline' },
  agent:            { icon: Bot,               text: 'Agent' },
  computer:         { icon: Monitor,           text: 'Computer' },
}

const MODE_BADGES = {
  think:     { icon: Brain,                  text: 'Think' },
  fast:      { icon: Zap,                    text: 'Fast' },
  hype:      { icon: Flame,                  text: 'Hype' },
  socratic:  { icon: MessageCircleQuestion,  text: 'Socratic' },
  roleplay:  { icon: Drama,                  text: 'Roleplay' },
}

export default function StatusBar() {
  const { ollamaStatus, currentIntents, config, isStreaming, mode, setOllamaStatus, authUser } = useStore()
  const [checking, setChecking] = useState(false)
  const [memLow, setMemLow] = useState(false)
  const navigate = useNavigate()
  const location = useLocation()

  // /api/system/diagnostics is an operator surface (accounts mode denies
  // students) — only poll it for admins/local owner; the health dot
  // still covers connectivity for everyone.
  const canProbeSystem = !authUser || authUser.role === 'admin' || authUser.role === 'superadmin'

  const recheck = async () => {
    setChecking(true)
    try {
      const h = await getHealth()
      setOllamaStatus(h.ollama ? 'ok' : 'error')
    } catch {
      setOllamaStatus('error')
    }
    if (canProbeSystem) {
      try {
        const d = await getDiagnostics()
        setMemLow(d?.checks?.memory?.ok === false)
      } catch {
        // diagnostics is best-effort; health dot already covers outages
      }
    }
    setChecking(false)
  }

  // Poll RAM pressure alongside health — silent unless degraded.
  useEffect(() => {
    if (!canProbeSystem) return undefined
    let cancelled = false
    const checkMem = async () => {
      try {
        const d = await getDiagnostics()
        if (!cancelled) setMemLow(d?.checks?.memory?.ok === false)
      } catch {
        // best-effort
      }
    }
    checkMem()
    const interval = setInterval(() => {
      if (document.visibilityState === 'visible') checkMem()
    }, 120000)
    return () => { cancelled = true; clearInterval(interval) }
  }, [canProbeSystem])

  /* Claude keeps the chrome silent — this bar only exists when it has
     something to say: connection trouble, RAM pressure, or ARIA working
     while you're on another page. On a healthy chat view it disappears
     (the quiet shimmer line covers streaming there). */
  const onChat = location.pathname.startsWith('/chat')
  if (ollamaStatus === 'ok' && !memLow && !(isStreaming && !onChat)) return null

  return (
    <div className="flex items-center gap-3 px-4 py-1.5 border-b border-[#302E2C] bg-[#111] text-xs min-h-[34px]">
      {/* Ollama status dot — click to recheck */}
      <button onClick={recheck} disabled={checking}
        className="flex items-center gap-1.5 flex-shrink-0 group" title="Click to re-check connection">
        <div className={`w-1.5 h-1.5 rounded-full ${
          ollamaStatus === 'ok'       ? 'bg-green-400' :
          ollamaStatus === 'error'    ? 'bg-red-400' :
                                        'bg-yellow-400 animate-pulse'
        }`} />
        <span className={`${checking ? 'text-[#8F8A80]' : 'text-[#4A4642] group-hover:text-[#8F8A80] transition-colors'}`}>
          {checking ? 'Checking...' :
           ollamaStatus === 'ok'    ? (config.reasoning_model || 'Ollama') :
           ollamaStatus === 'error' ? 'Ollama offline — click to retry (ollama serve)' :
                                      'Connecting...'}
        </span>
      </button>

      {/* RAM pressure — early crash warning; click jumps to Admin → Memory */}
      {memLow && (
        <button
          onClick={() => navigate('/admin')}
          className="flex items-center gap-1.5 flex-shrink-0 text-amber-300 hover:text-amber-200 transition-colors"
          title="RAM nearly full — click for Admin → Memory → Unload AI models">
          <div className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse" />
          <span>RAM low — risk of crash</span>
        </button>
      )}

      {/* Streaming — clickable to jump back to chat */}
      {isStreaming && (
        <button
          onClick={() => { if (!location.pathname.startsWith('/chat')) navigate('/chat') }}
          className="flex items-center gap-1.5 text-[#D97757] hover:text-[#E89B7E] transition-colors"
          title={location.pathname.startsWith('/chat') ? 'ARIA is working...' : 'Click to return to chat — work continues in background'}>
          <div className="flex gap-0.5 items-end h-3">
            {[0, 1, 2].map(i => (
              <div key={i}
                className="w-0.5 rounded-full bg-[#D97757] animate-bounce"
                style={{ height: `${6 + i * 2}px`, animationDelay: `${i * 0.12}s` }}
              />
            ))}
          </div>
          <span>{location.pathname.startsWith('/chat') ? 'Thinking' : 'Working in background — click to return'}</span>
        </button>
      )}

      {/* Active badges — line icons, no emoji */}
      <div className="flex gap-1.5 flex-wrap">
        {mode !== 'normal' && MODE_BADGES[mode] && (() => {
          const M = MODE_BADGES[mode]
          return (
            <span key={`mode-${mode}`}
              className="px-2 py-0.5 rounded-full bg-[#D97757]/15 text-[#E89B7E] border border-[#D97757]/25 text-[10px] font-medium flex items-center gap-1">
              <M.icon size={10} /> {M.text}
            </span>
          )
        })()}
        {currentIntents.map(intent => {
          const item = INTENT_BADGES[intent]
          if (!item) return null
          return (
            <span key={intent}
              className="px-2 py-0.5 rounded-full bg-[#D97757]/10 text-[#D97757] border border-[#D97757]/20 flex items-center gap-1">
              <item.icon size={10} /> {item.text}
            </span>
          )
        })}
      </div>
    </div>
  )
}
