import { useEffect, useRef, useState } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { useStore } from '../store'
import { getConversation } from '../services/api'
import { showToast } from '../components/Toast'
import { useChat } from '../hooks/useChat'
import Message from '../components/Message'
import ChatInput from '../components/ChatInput'
import ExportButton from '../components/ExportButton'
import PermissionCard from '../components/PermissionCard'
import { BrandMark } from '../components/Brand'
import ArtifactPanel from '../components/ArtifactPanel'
import { stripDiagramJson } from '../components/diagramText'
import { Zap, MessageCircleQuestion, Drama, Flame, Brain, Network, History, ListChecks } from 'lucide-react'

const GEMINI_CHIPS = [
  { icon: ListChecks, label: 'Make a quiz', prompt: 'Make a quiz on my weakest topic — medium, 5 questions' },
  { icon: Brain,      label: 'Explain',     prompt: 'Explain photosynthesis step by step' },
  { icon: Network,    label: 'Mind map',    prompt: 'Draw me a mind map of the water cycle' },
  { icon: History,    label: 'Timeline',    prompt: 'Make a timeline for World War 2' },
]

/* Claude-style quiet activity line. Claude never advertises the model
   name, a percentage, or a fake task checklist while it works — just one
   muted shimmering label. Tool-activity labels stay informative
   ("Searching your notes"), but "Thinking with <model>" collapses to
   "Thinking". */
function ClaudeThinking() {
  const { progress, isStreaming } = useStore()
  if (!isStreaming || !progress) return null
  let label = (progress.label || '').replace(/\s*with\s+[A-Za-z0-9.:+\-_/]+.*$/i, '') || 'Thinking'
  if (/thinking|understanding|analys/i.test(label)) label = 'Thinking'
  return (
    <div className="px-6 lg:px-8 pt-3 pb-1">
      <span className="shimmer-text text-[13px]">{label}…</span>
    </div>
  )
}

export default function ChatPage() {
  const { id } = useParams()
  const navigate = useNavigate()
  const {
    conversationId, messages, isStreaming, ollamaStatus, mode,
    setConversationId, setMessages, artifactOpen, activeArtifact,
  } = useStore()
  const { sendMessage } = useChat()
  // Artifacts auto-open the panel too aggressively during long streams?
  // No — extras arrive once, complete (backend parses before emitting).
  const bottomRef = useRef()
  const [convMissing, setConvMissing] = useState(false)
  const touchX = useRef(null)

  // Swipe left/right to move between recent chats (mobile)
  const onTouchStart = (e) => {
    if (e.touches.length === 1) touchX.current = e.touches[0].clientX
  }
  const onTouchEnd = (e) => {
    if (touchX.current == null) return
    const dx = e.changedTouches[0].clientX - touchX.current
    touchX.current = null
    if (Math.abs(dx) < 80 || useStore.getState().isStreaming) return
    const list = useStore.getState().conversations || []
    const cur = useStore.getState().conversationId
    const i = list.findIndex(c => c.id === cur)
    if (i === -1) return
    // swipe left → older chat, swipe right → newer chat
    const next = dx < 0 ? list[i + 1] : list[i - 1]
    if (next) navigate(`/chat/${next.id}`)
  }

  // Load existing conversation when navigating to /chat/:id
  // Don't clobber an in-flight stream — the live messages are in the store
  useEffect(() => {
    const { isStreaming: streamingNow } = useStore.getState()
    if (streamingNow) return
    if (id && id !== conversationId) {
      setConvMissing(false)
      setConversationId(id)
      getConversation(id).then(turns => {
        // If a stream started while we were fetching, don't overwrite
        if (useStore.getState().isStreaming) return
        if (!Array.isArray(turns)) { setMessages([]); return }
        const msgs = turns.flatMap(t => ([
          { id: `u-${t.timestamp}`, role: 'user',      content: t.user, timestamp: t.timestamp },
          // Diagram specs are not persisted as rendered visuals yet. Strip
          // any raw spec JSON from restored turns instead of showing it.
          { id: `a-${t.timestamp}`, role: 'assistant', content: stripDiagramJson(t.ai), timestamp: t.timestamp, tools: [], extras: null },
        ]))
        setMessages(msgs)
      }).catch((e) => {
        console.warn('conversation load failed', e)
        if (/404/.test(String(e?.message || e))) setConvMissing(true)
        else {
          setMessages([])
          showToast('Could not load conversation', 'error', 5000,
            { label: 'New chat', onClick: () => navigate('/chat') })
        }
      })
    } else if (!id && !conversationId && messages.length === 0) {
      // Stay on current chat — don't clear
    }
  }, [id])

  // Auto-scroll
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  const isEmpty = messages.length === 0

  return (
    <div className="flex h-full w-full bg-aria-bg" onTouchStart={onTouchStart} onTouchEnd={onTouchEnd}>
      <div className="flex flex-col flex-1 min-w-0 h-full">
      {/* Toolbar — only when chatting */}
      {messages.length > 0 && (
        <div className="flex items-center justify-end px-4 py-1.5">
          <ExportButton messages={messages} conversationId={conversationId} />
        </div>
      )}

      {/* Offline banner — Gemini style subtle */}
      {ollamaStatus === 'error' && (
        <div className="mx-4 mt-2 px-4 py-2.5 bg-[#26161a] border border-[#45212a] rounded-xl text-center">
          <p className="text-xs text-[#f87171]">
            Ollama offline — ARIA can’t answer. Run <code className="px-1.5 py-0.5 rounded bg-[#45212a] text-[#f87171] font-mono">ollama serve</code> then refresh.
          </p>
        </div>
      )}

      {/* Active mode indicator — pill */}
      {mode === 'think' && (
        <div className="flex justify-center pt-2">
          <span className="px-3 py-1 rounded-full bg-aria-accent/15 border border-aria-accent/25 text-[11px] text-aria-accent-light flex items-center gap-1.5">
            <Zap size={13} /> Think mode — deeper reasoning
          </span>
        </div>
      )}
      {mode === 'hype' && (
        <div className="flex justify-center pt-2">
          <span className="px-3 py-1 rounded-full bg-orange-500/15 border border-orange-500/30 text-[11px] text-orange-300 flex items-center gap-1.5">
            <Flame size={13} /> Hype tutor — LET'S GOOO, free marks incoming
          </span>
        </div>
      )}
      {mode === 'socratic' && (
        <div className="flex justify-center pt-2">
          <span className="px-3 py-1 rounded-full bg-[#f59e0b]/15 border border-[#f59e0b]/20 text-[11px] text-[#fbbf24] flex items-center gap-1.5">
            <MessageCircleQuestion size={13} /> Socratic mode — guiding, not answering
          </span>
        </div>
      )}
      {mode === 'roleplay' && (
        <div className="flex justify-center pt-2">
          <span className="px-3 py-1 rounded-full bg-[#ec4899]/15 border border-[#ec4899]/20 text-[11px] text-[#f9a8d4] flex items-center gap-1.5">
            <Drama size={13} /> Roleplay mode — in character
          </span>
        </div>
      )}

      {/* Claude-style permission card — ARIA awaits an Allow to touch the Mac */}
      <PermissionCard sendMessage={sendMessage} />

      {/* Quiet activity line — Claude style */}
      <ClaudeThinking />

      {/* Messages / Welcome / Not-found */}
      <div className="flex-1 overflow-y-auto">
        {convMissing && isEmpty ? (
          <div className="flex flex-col items-center justify-center min-h-full px-6 py-12 text-center">
            <p className="text-4xl mb-3">🗑️</p>
            <h1 className="text-lg font-semibold text-aria-text mb-1">Conversation not found</h1>
            <p className="text-sm text-aria-muted mb-5">It may have been deleted on another device.</p>
            <button onClick={() => { setConvMissing(false); navigate('/chat') }}
              className="px-4 py-2 rounded-xl bg-[#D97757] hover:bg-[#C15F3C] text-white text-sm transition-colors">
              Start new chat
            </button>
          </div>
        ) : isEmpty ? (
          <Welcome onSuggest={(text) => sendMessage({ text })} sendMessage={sendMessage} isStreaming={isStreaming} />
        ) : (
          <div className="w-full px-6 lg:px-8 py-6">
            {messages.map((msg, idx) => {
              // Retry target: the user message right before this assistant reply
              let prevUserText = null
              for (let j = idx - 1; j >= 0; j--) {
                if (messages[j].role === 'user') { prevUserText = messages[j].content; break }
              }
              const isLastAssistant = idx === messages.length - 1 || messages.slice(idx + 1).every(m => m.role !== 'assistant')
              return (
                <Message key={msg.id} msg={msg} onSuggest={(text) => sendMessage({ text })}
                  prevUserText={prevUserText} isLastAssistant={isLastAssistant}
                  onRetry={(payload) => sendMessage({ ...payload, isRetry: true })} />
              )
            })}
            <div ref={bottomRef} />
          </div>
        )}
      </div>

      {/* Input bar — hidden when empty because Welcome has centered input (Gemini behavior) */}
      {!isEmpty && (
        <div className="w-full px-6 lg:px-8 pt-2 bg-gradient-to-t from-aria-bg via-aria-bg to-transparent pb-[calc(0.5rem+env(safe-area-inset-bottom))] md:pb-4">
          <ChatInput onSend={sendMessage} disabled={isStreaming} />
          <p className="text-center text-[11px] text-aria-muted mt-3">
            ARIA can make mistakes. Check important info. · Private & on-device
          </p>
        </div>
      )}
      </div>

      {/* Artifact side panel — Claude keeps the conversation flowing while
          structured work lives at half the canvas, opened automatically. */}
      {artifactOpen && activeArtifact && (
        <aside className="hidden lg:flex w-[440px] xl:w-[500px] shrink-0 border-l border-[#302E2C] bg-aria-surface" aria-label="Artifact panel">
          <ArtifactPanel />
        </aside>
      )}
    </div>
  )
}

function Welcome({ onSuggest, sendMessage, isStreaming }) {
  const { config, authUser } = useStore()
  const cfgName = config.student_name && config.student_name !== 'Student' ? config.student_name : ''
  const acctName = authUser?.display_name || authUser?.username || ''
  const name = cfgName || (acctName && !/^(student|local user|user)$/i.test(acctName) ? acctName : 'there')
  const displayName = name.charAt(0).toUpperCase() + name.slice(1)
  const handleSend = sendMessage || (({ text }) => onSuggest(text))
  const h = new Date().getHours()
  const greeting = h < 12 ? 'Good morning' : h < 17 ? 'Good afternoon' : 'Good evening'
  // Prefill handed off from the dashboard shortcuts (one-shot).
  const [draft, setDraft] = useState(() => {
    try {
      const p = sessionStorage.getItem('aria_chat_prefill')
      if (p) { sessionStorage.removeItem('aria_chat_prefill'); return p }
    } catch {}
    return ''
  })
  return (
    <div className="flex flex-col items-center justify-center min-h-full px-6 lg:px-8 py-8 md:py-12">
      <div className="w-full flex flex-col items-center">
        {/* Claude welcome: the mark, one serene greeting, the composer. */}
        <BrandMark size={34} className="mb-6" />
        <h1 className="text-[32px] sm:text-[38px] md:text-[42px] font-normal leading-[1.1] tracking-tight text-center text-[#F5F1E8]" style={{ fontFamily: "'Copernicus', ui-serif, Georgia, serif" }}>
          {greeting}, {displayName}
        </h1>
        <p className="text-sm text-aria-muted mt-2 mb-8 text-center">Working for you — offline, on-device, private</p>

        {/* Centered composer */}
        <div className="w-full">
          <ChatInput onSend={handleSend} disabled={isStreaming} focusOnMount text={draft} onTextChange={setDraft} />
          <p className="text-center text-[11px] text-aria-muted mt-3">ARIA can make mistakes — verify important work</p>
        </div>

        {/* Quiet feature chips — synonyms for what a full ask handles */}
        <div className="flex flex-wrap justify-center gap-2 mt-6 w-full">
          {GEMINI_CHIPS.map(c => (
            <button
              key={c.label}
              onClick={() => onSuggest(c.prompt)}
              className="inline-flex items-center gap-2 px-4 py-2 rounded-full bg-aria-surface hover:bg-[#302E2C] border border-aria-border hover:border-[#4A4642] text-sm text-aria-text transition-colors"
            >
              <c.icon size={15} className="text-[#A8A196]" /> {c.label}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2 mt-8 text-[11px] text-aria-muted">
          <span className="w-1.5 h-1.5 rounded-full bg-green-400" />
          Runs locally on your Mac · No data leaves your device
        </div>
      </div>
    </div>
  )
}
