import { useState, useRef, useCallback, useEffect, forwardRef, useImperativeHandle } from 'react'
import { Send, X, Image, Camera, Brain, Square, MessageCircleQuestion, Flame, Plus, Check, Ghost, ListChecks, GraduationCap, FileText, Network, BookOpen, Sigma, Loader } from 'lucide-react'
import { useStore } from '../store'
import { getActiveAbort } from '../hooks/useChat'
import { getSkills, listKBDocuments } from '../services/api'

/* Slash commands — Claude's `/` opens the tools menu; here it inserts a
   ready-made prompt (light-model friendly: skills teach formats, these
   teach intent). */
const SLASH_COMMANDS = [
  { icon: <ListChecks size={14} />, name: 'quiz',      template: 'Make a quiz on ___ — 5 questions, medium, with explanations.' },
  { icon: <BookOpen size={14} />,   name: 'flashcards', template: 'Make flashcards to memorise the key terms of ___.' },
  { icon: <Network size={14} />,    name: 'mindmap',    template: 'Draw a mind map of ___ with 5 branches.' },
  { icon: <GraduationCap size={14} />, name: 'notes',   template: 'Create one-page study notes on ___ for a Year 9 class.' },
  { icon: <FileText size={14} />,   name: 'worksheet',  template: 'Create a worksheet on ___ with 8 questions and an answer key.' },
  { icon: <Sigma size={14} />,      name: 'cheatsheet', template: 'Make a cheat sheet for ___ — one printable page with formulas and traps.' },
  { icon: <Ghost size={14} />,      name: 'explain simply', template: 'Explain ___ like I am ten, with one worked example.' },
]

let _skillsCache = null
async function loadSkills() {
  if (_skillsCache) return _skillsCache
  try {
    const got = await getSkills()
    _skillsCache = (got || []).map(s => ({
      name: s.slug,
      label: s.name,
      skill: true,
    }))
  } catch {
    _skillsCache = []
  }
  return _skillsCache
}

/* Mode metadata for the [+] menu rows and the active-mode chip. */
const MODE_META = {
  think:    { icon: <Brain size={11} />,                label: 'Deep thinking' },
  socratic: { icon: <MessageCircleQuestion size={11} />, label: 'Socratic' },
  hype:     { icon: <Flame size={11} />,                label: 'Hype tutor' },
}

function MenuRow({ icon, label, active, onClick }) {
  return (
    <button
      onClick={onClick}
      className="w-full flex items-center gap-2.5 px-3 py-2.5 rounded-xl hover:bg-[#302E2C] text-[13px] text-aria-text transition-colors text-left"
      aria-pressed={!!active}
    >
      <span className="text-aria-muted">{icon}</span>
      <span className="flex-1">{label}</span>
      {active && <Check size={14} className="text-[#D97757]" />}
    </button>
  )
}

const MAX_MESSAGE_CHARS = 8000 // matches backend /api/chat
const MAX_IMAGE_BYTES = 20 * 1024 * 1024 // matches backend MAX_IMAGE_SIZE
const MAX_DOC_BYTES = 50 * 1024 * 1024 // matches backend MAX_DOC_SIZE

const ChatInput = forwardRef(function ChatInput({ onSend, disabled, text: controlledText, onTextChange, focusOnMount }, ref) {
  const { mode, setMode, isStreaming, tempMode, setTempMode } = useStore()
  const [draft, setDraft] = useState('')
  const [attachedImage, setAttachedImage] = useState(null)
  const [attachedDocs, setAttachedDocs] = useState([])
  const [dragOver, setDragOver] = useState(false)
  const [fileError, setFileError] = useState('')
  const [menuOpen, setMenuOpen] = useState(false)
  // Notebooks (knowledge-base docs) attachable as conversation context
  const [kbOpen, setKbOpen] = useState(false)
  const [kbList, setKbList] = useState(null) // null = not loaded yet
  const [kbPicks, setKbPicks] = useState([])
  const toggleKbPick = (doc) => {
    setKbPicks(picks => {
      const on = picks.some(p => p.file_hash === doc.file_hash)
      return on
        ? picks.filter(p => p.file_hash !== doc.file_hash)
        : picks.length >= 4 ? picks : [...picks, doc]
    })
  }
  const openNotebooks = async () => {
    setMenuOpen(false)
    setKbOpen(true)
    if (kbList === null) {
      try {
        const res = await listKBDocuments()
        setKbList(Array.isArray(res?.documents) ? res.documents : [])
      } catch {
        setKbList([])
      }
    }
  }
  const [slashOpen, setSlashOpen] = useState(false)
  const [slashQuery, setSlashQuery] = useState('')
  const [slashSkills, setSlashSkills] = useState([])
  const [slashIdx, setSlashIdx] = useState(0)
  const textareaRef = useRef()
  const addInputRef = useRef()
  const cameraInputRef = useRef()

  const flagError = (msg) => {
    setFileError(msg)
    setTimeout(() => setFileError(''), 4000)
  }

  useEffect(() => {
    if (focusOnMount) textareaRef.current?.focus()
  }, [focusOnMount])

  const text = controlledText !== undefined ? controlledText : draft
  const setText = (updater) => {
    const next = typeof updater === 'function' ? updater(text) : updater
    if (controlledText !== undefined) onTextChange?.(next)
    else setDraft(next)
  }

  useImperativeHandle(ref, () => ({
    focus: () => textareaRef.current?.focus(),
  }))

  const handleSend = () => {
    if (text.length > MAX_MESSAGE_CHARS) return
    if (!text.trim() && !attachedImage && attachedDocs.length === 0 && kbPicks.length === 0) return
    // Send as documents array for multiple, or single document for backward compat
    if (attachedDocs.length > 1) {
      onSend({ text: text.trim(), image: attachedImage, documents: attachedDocs, kbDocIds: kbPicks })
    } else {
      onSend({ text: text.trim(), image: attachedImage, document: attachedDocs[0] || null, kbDocIds: kbPicks })
    }
    setText('')
    setAttachedImage(null)
    setAttachedDocs([])
    setKbPicks([])
  }

  const handleKeyDown = (e) => {
    // Slash palette interception — Enter fires BEFORE the send handler.
    if (slashOpen && (e.key === 'Enter' || e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Escape')) {
      e.preventDefault()
      if (e.key === 'Escape') { setSlashOpen(false); return }
      const len = slashMatches().length
      if (e.key === 'Enter') { pickSlash(slashIdx); return }
      if (len) setSlashIdx(i => (e.key === 'ArrowDown' ? (i + 1) % len : (i - 1 + len) % len))
      return
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
  }

  const slashMatches = () => {
    const q = slashQuery.replace('/', '').toLowerCase()
    const base = SLASH_COMMANDS.filter(c => !q || c.name.includes(q))
    const skills = slashSkills.filter(s => !q || s.name.includes(q))
    return [...base, ...skills]
  }

  const pickSlash = (idx) => {
    const hit = slashMatches()[idx]
    if (!hit) { setSlashOpen(false); return }
    if (hit.skill) {
      setText(`${hit.name} `)  // skill slug dispatched by the backend matcher
    } else {
      setText(hit.template)
    }
    setSlashOpen(false)
    if (hit.skill) textareaRef.current?.focus()
  }

  // Typing "/" at the start opens the palette; typing past any word closes it.
  useEffect(() => {
    const t = text || ''
    const shouldOpen = t.startsWith('/') && !t.includes(' ')
    if (shouldOpen && !slashOpen) {
      setSlashOpen(true)
      setSlashQuery(t)
      setSlashIdx(0)
      loadSkills().then(setSlashSkills)
    } else if (!shouldOpen && slashOpen) {
      setSlashOpen(false)
    } else if (shouldOpen && slashOpen) {
      setSlashQuery(t)
      setSlashIdx(0)
    }
  }, [text]) // eslint-disable-line react-hooks/exhaustive-deps

  const handleImageFile = (file) => {
    if (!file || !file.type.startsWith('image/')) return
    if (file.size > MAX_IMAGE_BYTES) {
      flagError(`Image too large (${(file.size / 1048576).toFixed(1)}MB, max 20MB)`)
      return
    }
    setAttachedImage(file)
  }

  // (the old quick-shot chips are superseded by the [+] menu)


  const handleDocFile = (file) => {
    if (!file) return
    const allowed = ['.pdf', '.docx', '.doc', '.pptx', '.xlsx', '.txt', '.csv', '.md', '.zip']
    const ok = allowed.some(ext => file.name.toLowerCase().endsWith(ext))
    if (!ok) return
    if (file.size > MAX_DOC_BYTES) {
      flagError(`File too large (${(file.size / 1048576).toFixed(1)}MB, max 50MB)`)
      return
    }
    if (ok) setAttachedDocs(prev => {
      if (prev.length >= 10) return prev
      if (prev.some(f => f.name === file.name && f.size === file.size)) return prev
      return [...prev, file]
    })
  }

  const handleDocFiles = (files) => {
    const list = Array.from(files || [])
    list.forEach(handleDocFile)
  }

  const onDrop = useCallback((e) => {
    e.preventDefault();
    setDragOver(false)
    const files = Array.from(e.dataTransfer.files || [])
    if (files.length === 0) return
    // handle all dropped files — images vs docs
    files.forEach(file => {
      if (file.type.startsWith('image/')) handleImageFile(file)
      else handleDocFile(file)
    })
  }, [])

  return (
  <>
    {/* Drag & drop for attachments; paste and the file picker are the keyboard paths */}
    {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions */}
    <div
      className={`relative ${dragOver ? 'ring-1 ring-[#D97757]' : ''} w-full`}
      onDragOver={e => { e.preventDefault(); setDragOver(true) }}
      onDragLeave={() => setDragOver(false)}
      onDrop={onDrop}
    >
      {dragOver && (
        <div className="absolute inset-0 bg-[#D97757]/10 border-2 border-dashed border-[#D97757]/50 rounded-[28px] flex items-center justify-center text-[#E89B7E] text-sm pointer-events-none z-10">
          Drop image or document here
        </div>
      )}

      {/* Attachments preview — Gemini chip style */}
      {/* Temp-chat chip — the incognito contract, visible while active */}
      {tempMode && (
        <div className="mb-2 px-1 flex items-center justify-center">
          <button
            onClick={() => setTempMode(false)}
            className="inline-flex items-center gap-2 px-3 py-1.5 rounded-full text-[11px] text-[#B5B0A7] border border-dashed border-[#4A4642] hover:text-aria-text transition-colors"
            title="Turn off temp chat"
          >
            <Ghost size={12} /> Temp chat — this won't be saved or remembered. Tap to exit.
          </button>
        </div>
      )}
      {/* Slash palette — Claude's `/` tools, inserts guided prompts */}
      {slashOpen && (
        <>
          <div className="fixed inset-0 z-20" onClick={() => setSlashOpen(false)} aria-hidden="true" />
          <div className="absolute bottom-full left-0 right-0 mb-2 z-30 max-w-lg mx-auto rounded-2xl bg-[#262624] border border-[#3B3835] shadow-2xl p-1.5 max-h-72 overflow-y-auto" role="listbox" aria-label="Slash commands">
            <p className="px-3 pt-1.5 pb-1 text-[10px] font-medium text-aria-muted uppercase tracking-wider">Commands</p>
            {slashMatches().slice(0, 10).map((c, i) => (
              <button
                key={`${c.name}-${i}`}
                onMouseDown={e => e.preventDefault()} // keep textarea selection
                onClick={() => pickSlash(i)}
                className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-[13px] text-aria-text transition-colors text-left ${i === slashIdx ? 'bg-[#302E2C]' : 'hover:bg-[#302E2C]'}`}
                role="option"
                aria-selected={i === slashIdx}
              >
                <span className="text-aria-muted">{c.icon}</span>
                <span className="font-medium">{c.skill ? `skill:${c.name}` : `/${c.name}`}</span>
                <span className="flex-1 text-[11px] text-aria-muted truncate">{c.skill ? 'Study skill — insert the skill slug' : 'fills a guided prompt'}</span>
              </button>
            ))}
          </div>
        </>
      )}

      {(attachedImage || attachedDocs.length > 0 || kbPicks.length > 0) && (
        <div className="flex gap-2 mb-3 px-1 flex-wrap">
          {attachedImage && (
            <AttachmentChip
              icon={<Image size={12} />}
              name={attachedImage.name}
              file={attachedImage}
              onRemove={() => setAttachedImage(null)}
            />
          )}
          {kbPicks.map(doc => (
            <AttachmentChip
              key={doc.file_hash}
              icon={<BookOpen size={12} />}
              name={doc.title || doc.filename || doc.name || doc.file_hash?.slice(0, 8)}
              onRemove={() => setKbPicks(prev => prev.filter(p => p.file_hash !== doc.file_hash))}
            />
          ))}
          {attachedDocs.map((doc, idx) => (
            <AttachmentChip
              key={`${doc.name}-${idx}`}
              icon={<FileText size={12} />}
              name={doc.name}
              onRemove={() => setAttachedDocs(prev => prev.filter((_, i) => i !== idx))}
            />
          ))}
        </div>
      )}

      {/* Gemini pill container */}
      <div className="gemini-pill-input px-4 pt-3 pb-2.5 flex flex-col gap-2">
        {/* Textarea — Gemini single-line that expands */}
        <label htmlFor="aria-chat-input" className="sr-only">Ask ARIA</label>
        <textarea
          id="aria-chat-input"
          ref={textareaRef}
          value={text}
          onChange={e => setText(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder={disabled ? "ARIA is thinking..." : "Ask ARIA"}
          rows={1}
          maxLength={MAX_MESSAGE_CHARS + 500}
          aria-describedby="aria-char-count"
          className="w-full bg-transparent text-[16px] leading-6 text-aria-text placeholder-[#9C968A] resize-none outline-none max-h-40 py-1"
          style={{ height: 'auto', minHeight: '24px' }}
          onInput={e => {
            e.target.style.height = 'auto'
            e.target.style.height = Math.min(e.target.scrollHeight, 160) + 'px'
          }}
        />

        {/* Bottom toolbar inside pill — Claude minimal: one [+] menu */}
        <div className="flex items-center justify-between pt-1">
          <div className="flex items-center gap-1.5 relative">
            {/* Claude-style [+] — attachments & modes live here, not on the surface */}
            <button
              onClick={() => setMenuOpen(v => !v)}
              className="w-8 h-8 rounded-full hover:bg-[#4A4642] flex items-center justify-center text-aria-muted hover:text-aria-text transition-colors"
              title="Attach files, photos — or pick a mode"
              aria-label="Attach and modes menu"
              aria-expanded={menuOpen}
            >
              <Plus size={18} />
            </button>
            <input ref={addInputRef} type="file" multiple hidden
              accept="image/*,.pdf,.docx,.doc,.pptx,.xlsx,.txt,.csv,.md,.zip"
              onChange={e => { handleDocFiles(e.target.files); Array.from(e.target.files || []).forEach(f => { if (f.type.startsWith('image/')) handleImageFile(f) }); e.target.value = '' }} />
            <input ref={cameraInputRef} type="file" accept="image/*" capture="environment" hidden
              onChange={e => { handleImageFile(e.target.files[0]); e.target.value = '' }} />

            {/* Active-mode chip — visible only when you've picked one (Claude shows chosen tools) */}
            {mode !== 'normal' && (
              <button
                onClick={() => setMode('normal')}
                className="flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium bg-[#D97757]/15 text-[#E89B7E] border border-[#D97757]/25 hover:bg-[#D97757]/25 transition-colors"
                title="Tap to clear the mode"
              >
                {MODE_META[mode]?.icon}{MODE_META[mode]?.label}
                <X size={11} className="opacity-70" />
              </button>
            )}

            {/* [+] popover — the whole feature drawer, Claude vertical menu */}
            {menuOpen && (
              <>
                <div className="fixed inset-0 z-20" onClick={() => setMenuOpen(false)} aria-hidden="true" />
                <div className="absolute bottom-11 left-0 z-30 w-64 rounded-2xl bg-[#262624] border border-[#3B3835] shadow-2xl p-1.5">
                  <p className="px-3 pt-1.5 pb-1 text-[10px] font-medium text-aria-muted uppercase tracking-wider">Attach</p>
                  <MenuRow icon={<Image size={15} />} label="Photos & files" onClick={() => { setMenuOpen(false); addInputRef.current?.click() }} />
                  <MenuRow icon={<Camera size={15} />} label="Take a photo" onClick={() => { setMenuOpen(false); cameraInputRef.current?.click() }} />
                  <MenuRow icon={<BookOpen size={15} />} label="My notebooks" onClick={openNotebooks} />
                  <div className="border-t border-[#3B3835] my-1" />
                  <p className="px-3 pt-1 pb-1 text-[10px] font-medium text-aria-muted uppercase tracking-wider">Mode</p>
                  <MenuRow icon={<Brain size={15} />} label="Deep thinking" active={mode === 'think'}
                    onClick={() => { setMode(mode === 'think' ? 'normal' : 'think'); setMenuOpen(false) }} />
                  <MenuRow icon={<MessageCircleQuestion size={15} />} label="Socratic" active={mode === 'socratic'}
                    onClick={() => { setMode(mode === 'socratic' ? 'normal' : 'socratic'); setMenuOpen(false) }} />
                  <MenuRow icon={<Flame size={15} />} label="Hype tutor" active={mode === 'hype'}
                    onClick={() => { setMode(mode === 'hype' ? 'normal' : 'hype'); setMenuOpen(false) }} />
                  <div className="border-t border-[#3B3835] my-1" />
                  <MenuRow icon={<Ghost size={15} />} label={`Temp chat${tempMode ? ' — ON (not saved)' : ''}`} active={tempMode}
                    onClick={() => { setTempMode(!tempMode); setMenuOpen(false) }} />
                </div>
              </>
            )}

            {/* Notebooks picker — second-level panel, Claude Projects feel */}
            {kbOpen && (
              <>
                <div className="fixed inset-0 z-20" onClick={() => setKbOpen(false)} aria-hidden="true" />
                <div className="absolute bottom-11 left-0 z-30 w-64 rounded-2xl bg-[#262624] border border-[#3B3835] shadow-2xl p-1.5">
                  <button onClick={() => setKbOpen(false)} className="w-full flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-medium text-aria-muted hover:text-aria-text" aria-label="Back to attach menu">
                    <span className="rotate-180 inline-flex">➜</span> Attach
                  </button>
                  <p className="px-3 pt-0.5 pb-1 text-[10px] font-medium text-aria-muted uppercase tracking-wider">My notebooks</p>
                  {kbList === null ? (
                    <div className="px-3 py-3 text-xs text-aria-muted flex items-center gap-2"><Loader size={13} className="animate-spin" /> Loading…</div>
                  ) : kbList.length === 0 ? (
                    <div className="px-3 py-3 text-xs text-aria-muted leading-relaxed">No notebooks yet. Upload a file in Photos &amp; files, or ask ARIA to remember something.</div>
                  ) : (
                    <div className="max-h-56 overflow-y-auto">
                      {kbList.map(doc => {
                        const on = kbPicks.some(p => p.file_hash === doc.file_hash)
                        return (
                          <button
                            key={doc.file_hash}
                            onClick={() => toggleKbPick(doc)}
                            className="w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-left text-xs text-aria-text hover:bg-[#302E2C]"
                            aria-pressed={on}
                          >
                            <BookOpen size={14} className="shrink-0 text-aria-muted" />
                            <span className="flex-1 truncate">{doc.title || doc.filename || doc.name || doc.file_hash?.slice(0, 8)}</span>
                            {on && <Check size={14} className="shrink-0 text-[#D97757]" />}
                          </button>
                        )
                      })}
                    </div>
                  )}
                  {kbPicks.length > 0 && (
                    <div className="px-2.5 pt-1.5 pb-1 text-[10px] text-aria-muted">{kbPicks.length} attached — they guide the next reply</div>
                  )}
                </div>
              </>
            )}
          </div>

          <div className="flex items-center gap-1.5">
            {text.length > 6000 && (
              <span id="aria-char-count" className={`text-[11px] tabular-nums ${text.length > MAX_MESSAGE_CHARS ? 'text-[#f87171]' : 'text-aria-muted'}`} aria-live="polite">
                {text.length}/{MAX_MESSAGE_CHARS}
              </span>
            )}
            {/* Stop */}
            {isStreaming && (
              <button
                onClick={() => { const c = getActiveAbort(); if (c) c.abort() }}
                className="w-8 h-8 rounded-full bg-[#8A8578] hover:bg-[#8A8578]/80 flex items-center justify-center text-white transition-colors"
                title="Stop"
                aria-label="Stop generating"
              >
                <Square size={12} className="fill-current" />
              </button>
            )}

            {/* Send — Gemini blue pill */}
            <button
              onClick={handleSend}
              disabled={disabled || text.length > MAX_MESSAGE_CHARS || (!text.trim() && !attachedImage && attachedDocs.length === 0 && kbPicks.length === 0)}
              className="w-9 h-9 rounded-full bg-[#D97757] text-[#ffffff] disabled:bg-[#302E2C] disabled:text-aria-muted hover:bg-[#C15F3C] disabled:hover:bg-[#302E2C] flex items-center justify-center transition-colors shrink-0"
              aria-label="Send message"
            >
              <Send size={16} className={text.trim() || attachedImage || attachedDocs.length > 0 ? 'translate-x-[1px]' : ''} />
            </button>
          </div>
        </div>
        {fileError && (
          <p className="text-[11px] text-[#f87171] pt-1" role="alert">{fileError}</p>
        )}
      </div>
    </div>
  </>
  )
})

function AttachmentChip({ icon, name, file, onRemove }) {
  const [preview, setPreview] = useState(null)

  useEffect(() => {
    if (file && file.type?.startsWith('image/')) {
      const url = URL.createObjectURL(file)
      setPreview(url)
      return () => URL.revokeObjectURL(url)
    }
  }, [file])

  return (
    <div className="flex items-center gap-1.5 bg-[#302E2C] border border-[#4A4642] rounded-full px-3 py-1.5 text-xs text-aria-text">
      {preview && <img src={preview} className="w-5 h-5 rounded-full object-cover" alt="" />}
      {!preview && <span className="text-aria-muted">{icon}</span>}
      <span className="max-w-24 truncate">{name}</span>
      <button onClick={onRemove} className="ml-1 w-5 h-5 rounded-full hover:bg-[#4A4642] flex items-center justify-center text-aria-muted hover:text-[#f87171]">
        <X size={11} />
      </button>
    </div>
  )
}

export default ChatInput
