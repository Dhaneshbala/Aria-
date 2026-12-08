import { useState, useMemo } from 'react'
import { X, Eye, Braces, Copy, Download, Layers, Check } from 'lucide-react'
import { useStore } from '../store'
import { InlineQuiz, InlineFlashcards, InlineMindMap, InlineWorksheet } from './Message'

/* ArtifactPanel — Claude's side panel: when ARIA produces structured work
   (quiz, flashcards, mind map, sheet) it auto-opens here, next to the chat,
   instead of burying the conversation. Preview / Source tabs + export. */

const LETTERS = ['A', 'B', 'C', 'D']

function toAnkiCsv(items) {
  if (!items?.length) return ''
  const esc = (s) => String(s || '').replace(/"/g, "'").replace(/\n/g, ' ')
  return items.map(it => {
    const front = it.front ?? it.question ?? ''
    let back = it.back ?? ''
    if (!back && it.options?.length) {
      const idx = LETTERS.indexOf(String(it.correct || '').toUpperCase())
      back = it.options[idx >= 0 ? idx : 0] || ''
      if (it.explanation) back += ` — ${it.explanation}`
    }
    return `"${esc(front)}","${esc(back)}"`
  }).join('\n')
}

export default function ArtifactPanel() {
  const { activeArtifact, artifactOpen, closeArtifact } = useStore()
  const [tab, setTab] = useState('preview')
  const [copied, setCopied] = useState(false)

  const { kind, title, extras, messageId } = activeArtifact || {}

  const source = useMemo(() => {
    if (!extras) return ''
    if (kind === 'quiz') return JSON.stringify(extras.quiz || extras.exam_sim || extras.practice_quiz || [], null, 2)
    if (kind === 'flashcards') return JSON.stringify(extras.flashcards || [], null, 2)
    if (kind === 'mindmap') return JSON.stringify(extras.mindmap || {}, null, 2)
    return extras.worksheet || extras.cheatsheet || ''
  }, [kind, extras])

  if (!artifactOpen || !activeArtifact) return null

  const questions = extras.quiz || extras.exam_sim || extras.practice_quiz || []
  const cards = extras.flashcards || []
  const fileBase = (title || 'artifact').toLowerCase().replace(/[^a-z0-9]+/g, '-')

  const download = (name, text) => {
    const blob = new Blob([text], { type: 'text/plain' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a'); a.href = url; a.download = name; a.click()
    URL.revokeObjectURL(url)
  }

  const copy = async () => {
    try { await navigator.clipboard.writeText(source); setCopied(true); setTimeout(() => setCopied(false), 1600) } catch {}
  }

  const preview = (() => {
    if (kind === 'quiz' && questions.length) return <InlineQuiz questions={questions} label={title} />
    if (kind === 'flashcards' && cards.length) return <InlineFlashcards cards={cards} label={title} />
    if (kind === 'mindmap') return <InlineMindMap data={extras.mindmap} />
    return <InlineWorksheet markdown={source || 'Working…'} title={title} fileName={`${fileBase}.md`} />
  })()

  return (
    <div className="flex flex-col h-full min-h-0">
      {/* Head — type chip, title, close */}
      <div className="flex items-center gap-2 px-4 py-2.5 border-b border-[#302E2C] shrink-0">
        <span className="w-7 h-7 rounded-full bg-[#262624] border border-[#3B3835] flex items-center justify-center text-[#E89B7E] shrink-0">
          <Layers size={13} />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-[13px] font-medium text-aria-text truncate leading-tight">{title || 'Artifact'}</p>
          <p className="text-[10px] text-aria-muted leading-tight">Live artifact · updates as ARIA edits</p>
        </div>
        <button
          onClick={() => closeArtifact()}
          className="w-7 h-7 rounded-full hover:bg-[#302E2C] flex items-center justify-center text-aria-muted hover:text-aria-text transition-colors shrink-0"
          title="Close panel"
          aria-label="Close panel"
        >
          <X size={14} />
        </button>
      </div>

      {/* Tabs */}
      <div className="flex items-center gap-1 px-3 pt-2 pb-1.5 border-b border-[#302E2C] shrink-0">
        {[
          { id: 'preview', icon: <Eye size={12} />, label: 'Preview' },
          { id: 'source', icon: <Braces size={12} />, label: 'Source' },
        ].map(t => (
          <button
            key={t.id}
            onClick={() => setTab(t.id)}
            className={`px-3 py-1.5 rounded-full text-xs font-medium inline-flex items-center gap-1.5 transition-colors ${
              tab === t.id ? 'bg-[#302E2C] text-aria-text' : 'text-aria-muted hover:text-aria-text'
            }`}
            aria-pressed={tab === t.id}
          >
            {t.icon} {t.label}
          </button>
        ))}
      </div>

      {/* Body */}
      <div className="flex-1 min-h-0 overflow-y-auto p-3">
        {tab === 'preview' ? preview : (
          <pre className="text-[11px] leading-relaxed text-[#B5B0A7] whitespace-pre-wrap font-mono">{source}</pre>
        )}
      </div>

      {/* Export strip */}
      <div className="flex items-center gap-1.5 px-3 py-2 border-t border-[#302E2C] shrink-0">
        <button
          onClick={copy}
          className="text-[11px] px-2.5 py-1.5 rounded-full bg-[#302E2C] text-[#A8A196] hover:text-aria-text inline-flex items-center gap-1 transition-colors"
        >
          {copied ? <Check size={11} /> : <Copy size={11} />} {copied ? 'Copied' : 'Copy source'}
        </button>
        {kind === 'doc' ? (
          <>
            <button
              onClick={() => download(`${fileBase}.md`, source)}
              className="text-[11px] px-2.5 py-1.5 rounded-full bg-[#302E2C] text-[#A8A196] hover:text-aria-text inline-flex items-center gap-1 transition-colors"
            >
              <Download size={11} /> .md
            </button>
            <button
              onClick={() => download(`anki-${fileBase}.csv`, toAnkiCsv(questions.length ? questions : cards))}
              className="text-[11px] px-2.5 py-1.5 rounded-full bg-[#302E2C] text-[#A8A196] hover:text-aria-text inline-flex items-center gap-1 transition-colors"
            >
              <Download size={11} /> Anki CSV
            </button>
          </>
        ) : (
          <button
            onClick={() => download(`${fileBase}.json`, source)}
            className="text-[11px] px-2.5 py-1.5 rounded-full bg-[#302E2C] text-[#A8A196] hover:text-aria-text inline-flex items-center gap-1 transition-colors"
          >
            <Download size={11} /> .json
          </button>
        )}
        {kind === 'quiz' && (
          <button
            onClick={() => download(`anki-${fileBase}.csv`, toAnkiCsv(questions))}
            className="text-[11px] px-2.5 py-1.5 rounded-full bg-[#302E2C] text-[#A8A196] hover:text-aria-text inline-flex items-center gap-1 transition-colors"
          >
            <Download size={11} /> Anki CSV
          </button>
        )}
        <span className="flex-1" />
        {messageId && <span className="text-[10px] text-[#5c5851] pr-1">from chat ↗</span>}
      </div>
    </div>
  )
}
