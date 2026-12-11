import { useEffect, useRef, useState } from 'react'
import { Mic, Square, Loader, History, X, MessageSquare, Trash2 } from 'lucide-react'
import { streamChat, transcribeAudio, synthesizeSpeech, getMemoryConversations, getMemoryConversation, deleteMemoryConversation } from '../services/api'
import { createRecorder, recorderBlob } from '../services/audio'
import { stripDiagramJson } from '../components/diagramText'
import { showToast } from '../components/Toast'

const MAX_RECORD_SECS = 45

export default function VoiceTutorPage() {
  const [phase, setPhase] = useState('idle')
  const [turns, setTurns] = useState([])
  const [loop, setLoop] = useState(false)
  const [showHistory, setShowHistory] = useState(false)
  const [history, setHistory] = useState([])
  const [historyTurns, setHistoryTurns] = useState([])
  const [selectedHistory, setSelectedHistory] = useState(null)
  const [loadingHistory, setLoadingHistory] = useState(false)
  const loopRef = useRef(false)
  const convRef = useRef(null)
  const recRef = useRef(null)
  const streamRef = useRef(null)
  const chunksRef = useRef([])
  const audioRef = useRef(null)
  const abortRef = useRef(null)
  const timerRef = useRef(null)
  const urlsRef = useRef([])
  const speechSeqRef = useRef(0)

  const busy = phase !== 'idle'

  useEffect(() => () => stopEverything(false), [])

  function stopTracks() {
    try { streamRef.current?.getTracks().forEach(t => t.stop()) } catch {}
    streamRef.current = null
  }

  function stopEverything(updateLoop = true) {
    speechSeqRef.current += 1
    if (updateLoop) { setLoop(false); loopRef.current = false }
    try { abortRef.current?.abort() } catch {}
    abortRef.current = null
    try { if (recRef.current?.state !== 'inactive') recRef.current?.stop() } catch {}
    recRef.current = null
    try { audioRef.current?.pause() } catch {}
    audioRef.current = null
    clearTimeout(timerRef.current)
    stopTracks()
    urlsRef.current.forEach(u => { try { URL.revokeObjectURL(u) } catch {} })
    urlsRef.current = []
    setPhase('idle')
  }

  async function listen() {
    if (!loopRef.current) return
    setPhase('listening')
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      streamRef.current = stream
      chunksRef.current = []
      const rec = createRecorder(stream)
      recRef.current = rec
      rec.ondataavailable = e => { if (e.data.size > 0) chunksRef.current.push(e.data) }
      rec.onstop = () => {
        stopTracks()
        clearTimeout(timerRef.current)
        const blob = recorderBlob(chunksRef.current, rec)
        if (blob.size < 500) {
          if (loopRef.current) listen()
          else setPhase('idle')
          return
        }
        handleAudio(blob)
      }
      rec.start()
      timerRef.current = setTimeout(() => {
        try { if (recRef.current?.state === 'recording') recRef.current.stop() } catch {}
      }, MAX_RECORD_SECS * 1000)
    } catch {
      stopTracks()
      showToast('Microphone blocked — allow mic access and try again', 'error')
      setLoop(false); loopRef.current = false
      setPhase('idle')
    }
  }

  async function handleAudio(blob) {
    if (!loopRef.current && phase !== 'listening') return
    setPhase('transcribing')
    let text = ''
    try {
      const data = await transcribeAudio(blob)
      text = (data?.transcript || data?.text || '').trim()
    } catch (e) {
      if (!loopRef.current) return
      showToast('Transcribe failed: ' + e.message, 'error')
    }
    // The user may have pressed Stop while the request was in flight.
    if (!loopRef.current) {
      setPhase('idle')
      return
    }
    if (!text) {
      showToast('Heard nothing — listening again', 'error')
      if (loopRef.current) listen()
      else setPhase('idle')
      return
    }
    askChat(text)
  }

  async function askChat(text) {
    setTurns(t => [...t, { role: 'user', text }])
    setPhase('thinking')
    abortRef.current = new AbortController()
    let reply = ''
    try {
      await streamChat({
        message: text,
        conversationId: convRef.current,
        mode: 'normal',
        signal: abortRef.current.signal,
        onChunk: (data) => {
          if (data.type === 'text') reply += data.content || ''
        },
        onDone: (newConvId) => {
          if (newConvId) convRef.current = newConvId
          speak(reply || "Sorry, I didn't catch that clearly. Could you say it again?")
        },
      })
    } catch (e) {
      if (e.name === 'AbortError') return
      showToast('Chat failed: ' + e.message, 'error')
      if (loopRef.current) listen()
      else setPhase('idle')
    }
  }

  async function speak(text) {
    const seq = ++speechSeqRef.current
    setTurns(t => [...t, { role: 'assistant', text }])
    setPhase('speaking')
    try {
      // VoiceService converts Markdown/LaTeX to spoken prose server-side.
      const url = await synthesizeSpeech(stripDiagramJson(text))
      if (seq !== speechSeqRef.current) {
        URL.revokeObjectURL(url)
        return
      }
      urlsRef.current.push(url)
      const audio = new Audio(url)
      audioRef.current = audio
      audio.onended = () => {
        audioRef.current = null
        if (loopRef.current) listen()
        else setPhase('idle')
      }
      audio.onerror = () => {
        showToast('Audio playback failed', 'error')
        if (loopRef.current) listen()
        else setPhase('idle')
      }
      await audio.play()
    } catch (e) {
      if (seq !== speechSeqRef.current) return
      showToast('Speech failed: ' + e.message, 'error')
      if (loopRef.current) listen()
      else setPhase('idle')
    }
  }

  const toggle = () => {
    if (loop) { stopEverything(true); return }
    setTurns([])
    convRef.current = null
    setLoop(true); loopRef.current = true
    listen()
  }

  const stopTalking = () => {
    try { if (recRef.current?.state === 'recording') recRef.current.stop() } catch {}
  }

  const loadHistory = async () => {
    setShowHistory(true)
    setLoadingHistory(true)
    try {
      const convs = await getMemoryConversations()
      // Filter to voice-like conversations (shorter, or mark as voice)
      setHistory(Array.isArray(convs) ? convs.slice(0, 30) : [])
    } catch {} finally { setLoadingHistory(false) }
  }

  const openHistory = async (conv) => {
    setSelectedHistory(conv)
    setLoadingHistory(true)
    try {
      const turns = await getMemoryConversation(conv.id || conv.conversation_id)
      setHistoryTurns(Array.isArray(turns) ? turns : [])
    } catch { setHistoryTurns([]) }
    setLoadingHistory(false)
  }

  const deleteHistory = async (id) => {
    if (!window.confirm('Delete this session?')) return
    try {
      await deleteMemoryConversation(id)
      setHistory(prev => prev.filter(c => (c.id || c.conversation_id) !== id))
      if (selectedHistory?.id === id) { setSelectedHistory(null); setHistoryTurns([]) }
      showToast('Session deleted', 'success', 2500)
    } catch { showToast('Delete failed', 'error') }
  }

  const PHASE_LABEL = {
    idle: 'Tap the mic to start a spoken session',
    listening: 'Listening… tap stop when done talking',
    transcribing: 'Writing down what you said…',
    thinking: 'ARIA is thinking…',
    speaking: 'ARIA is answering…',
  }

  // History panel
  if (showHistory) {
    return (
      <div className="flex flex-col h-full w-full max-w-2xl mx-auto px-6 py-6">
        <div className="flex items-center gap-2 mb-4">
          <button onClick={() => { setShowHistory(false); setSelectedHistory(null); setHistoryTurns([]) }}
            className="p-1.5 rounded-full hover:bg-[#302E2C] text-aria-muted">
            <X size={16} />
          </button>
          <History size={16} className="text-[#E89B7E]" />
          <h1 className="text-lg font-semibold text-aria-text">Voice Sessions</h1>
        </div>

        {selectedHistory ? (
          <div className="flex-1 overflow-y-auto">
            <div className="flex items-center gap-2 mb-3">
              <button onClick={() => { setSelectedHistory(null); setHistoryTurns([]) }}
                className="text-xs text-[#E89B7E] hover:underline">← Back</button>
              <span className="text-xs text-aria-muted">{selectedHistory.title || 'Voice session'}</span>
            </div>
            {loadingHistory ? (
              <div className="flex justify-center py-8"><Loader size={16} className="text-aria-muted animate-spin" /></div>
            ) : (
              <div className="space-y-3">
                {historyTurns.map((turn, i) => (
                  <div key={i} className="space-y-2">
                    {turn.user && (
                      <div className="flex justify-end">
                        <div className="max-w-[80%] px-4 py-2.5 rounded-2xl rounded-tr-sm bg-[#D97757]/10 border border-[#D97757]/20 text-sm text-aria-text">
                          🎤 {turn.user}
                        </div>
                      </div>
                    )}
                    {turn.ai && (
                      <div className="flex justify-start">
                        <div className="max-w-[80%] px-4 py-2.5 rounded-2xl rounded-tl-sm bg-[#262624] border border-aria-border text-sm text-[#CCC8BF] whitespace-pre-wrap">
                          🔊 {turn.ai.slice(0, 300)}{turn.ai.length > 300 ? '…' : ''}
                        </div>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        ) : (
          <div className="flex-1 overflow-y-auto">
            {loadingHistory ? (
              <div className="flex justify-center py-8"><Loader size={16} className="text-aria-muted animate-spin" /></div>
            ) : history.length === 0 ? (
              <div className="text-center py-12">
                <History size={32} className="text-[#302E2C] mx-auto mb-2" />
                <p className="text-sm text-aria-muted">No voice sessions yet</p>
              </div>
            ) : (
              <div className="space-y-1">
                {history.map(conv => {
                  const id = conv.id || conv.conversation_id
                  return (
                    <div key={id}
                      onClick={() => openHistory(conv)}
                      role="button"
                      tabIndex={0}
                      onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openHistory(conv) } }}
                      aria-label={`Open conversation ${conv.title || id}`}
                      className="group flex items-center gap-3 px-3 py-2.5 rounded-xl hover:bg-aria-surface cursor-pointer transition-colors">
                      <MessageSquare size={14} className="text-aria-muted shrink-0" />
                      <div className="flex-1 min-w-0">
                        <p className="text-sm text-aria-text truncate">{conv.title || 'Voice session'}</p>
                        <p className="text-[10px] text-aria-muted">{conv.turns || conv.turn_count || '?'} turns</p>
                      </div>
                      <button onClick={e => { e.stopPropagation(); deleteHistory(id) }}
                        className="p-1 rounded-full opacity-0 group-hover:opacity-100 hover:bg-red-500/20 text-aria-muted hover:text-red-400 transition-all">
                        <Trash2 size={12} />
                      </button>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        )}
      </div>
    )
  }

  // Main voice interface
  return (
    <div className="flex flex-col h-full w-full max-w-2xl mx-auto px-6 py-6">
      <div className="flex items-center justify-between mb-1">
        <h1 className="text-2xl font-bold text-[#F0EEE9] text-center flex-1">Voice Tutor</h1>
        <button onClick={loadHistory}
          className="p-2 rounded-full hover:bg-[#302E2C] text-aria-muted hover:text-aria-text transition-colors"
          title="Session history">
          <History size={18} />
        </button>
      </div>
      <p className="text-xs text-[#8F8A80] mb-4 text-center flex items-center justify-center gap-1.5">
        {busy && phase !== 'idle' && <Loader size={11} className="animate-spin" />}
        {PHASE_LABEL[phase]}
        {convRef.current && <span className="ml-1 text-aria-muted">(saved)</span>}
      </p>

      {/* Turns */}
      <div className="flex-1 overflow-y-auto space-y-3 mb-4 min-h-[200px]">
        {turns.length === 0 && (
          <div className="text-center text-xs text-[#8F8A80] py-10">
            Hands-free revision: talk, ARIA answers out loud, then listens again.<br />Best for definitions, times tables, vocab, explain-backs.
          </div>
        )}
        {turns.map((t, i) => (
          <div key={i} className={`flex ${t.role === 'user' ? 'justify-end' : 'justify-start'}`}>
            <div className={`max-w-[85%] px-4 py-2.5 rounded-2xl text-sm whitespace-pre-wrap ${
              t.role === 'user'
                ? 'bg-[#D97757]/15 border border-[#D97757]/20 text-[#F0EEE9] rounded-tr-sm'
                : 'bg-[#262624] border border-aria-border text-[#CCC8BF] rounded-tl-sm'
            }`}>
              {t.role === 'user' ? '🎤 ' : '🔊 '}{t.text}
            </div>
          </div>
        ))}
      </div>

      {/* Controls */}
      <div className="flex items-center justify-center gap-3 pb-2">
        <button onClick={toggle}
          className={`w-16 h-16 rounded-full flex items-center justify-center shadow-xl transition-all ${
            loop ? 'bg-red-500 hover:bg-red-600 animate-pulse' : 'bg-[#D97757] hover:bg-[#C15F3C]'
          } text-white`}>
          {loop ? <Square size={22} /> : <Mic size={24} />}
        </button>
        {phase === 'listening' && (
          <button onClick={stopTalking}
            className="px-4 py-2 rounded-full bg-[#3B3835] text-xs text-[#CCC8BF] hover:text-white transition-colors">
            Done talking →
          </button>
        )}
      </div>
      <p className="text-center text-[11px] text-[#8F8A80]">ARIA can make mistakes — verify important work</p>
    </div>
  )
}
