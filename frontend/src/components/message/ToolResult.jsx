import { useState } from 'react'
import { Globe, Eye, Youtube, CheckCircle, BookOpen, ChevronDown, ChevronUp, Monitor } from 'lucide-react'
import { isSafeUrl } from './utils'

// ── Tool result (web search, vision, youtube) ─────────────────────────────────

function ToolResult({ tool }) {
  const [open, setOpen] = useState(false)
  const META = {
    web_search:      { icon: <Globe size={12} />, label: 'Web Research', color: 'text-blue-400' },
    cross_check:     { icon: <Globe size={12} />, label: 'Web Cross-Check', color: 'text-green-400' },
    browser:         { icon: <Globe size={12} />, label: 'Chrome', color: 'text-sky-400' },
    vision:          { icon: <Eye size={12} />,   label: 'Image Analysis',     color: 'text-[#E4B586]' },
    youtube:         { icon: <Youtube size={12} />, label: 'YouTube Transcript', color: 'text-red-400' },
    todo:            { icon: <CheckCircle size={12} />, label: 'Todo Added', color: 'text-green-400' },
    todos:           { icon: <BookOpen size={12} />, label: 'Your Todos', color: 'text-amber-400' },
    worksheet:       { icon: <BookOpen size={12} />, label: 'Worksheet', color: 'text-[#E4B586]' },
    cheatsheet:      { icon: <BookOpen size={12} />, label: 'Cheat Sheet', color: 'text-amber-400' },
    computer:        { icon: <Monitor size={12} />, label: 'This Mac', color: 'text-[#E89B7E]' },
  }
  const meta = META[tool.tool] || { icon: <Monitor size={12} />, label: tool.tool, color: 'text-[#8F8A80]' }

  return (
    <div className="border border-[#2E2C2A] rounded-xl overflow-hidden text-xs">
      <button onClick={() => setOpen(!open)}
        className="w-full flex items-center gap-2 px-3 py-2 text-left hover:bg-[#1B1A19] transition-colors">
        <span className={meta.color}>{meta.icon}</span>
        <span className="text-[#8F8A80]">{meta.label}</span>
        <span className="ml-auto text-[#8F8A80]">{open ? <ChevronUp size={11}/> : <ChevronDown size={11}/>}</span>
      </button>
      {open && (
        <div className="bg-[#111] border-t border-[#2E2C2A] px-3 py-2 max-h-48 overflow-y-auto">
          {tool.tool === 'web_search' && Array.isArray(tool.content) && tool.content.map((r, i) => (
            <div key={i} className="mb-2 pb-2 border-b border-[#262624] last:border-0">
              {isSafeUrl(r.url) ? <a href={r.url} target="_blank" rel="noreferrer" className="text-[#D97757] hover:underline block">{r.title}</a> : <span className="text-[#D97757] block">{r.title}</span>}
              <p className="text-[#8F8A80] mt-0.5 leading-relaxed">{r.snippet}</p>
            </div>
          ))}
          {tool.tool === 'cross_check' && Array.isArray(tool.content) && tool.content.map((r, i) => (
            <div key={i} className="mb-2 pb-2 border-b border-[#262624] last:border-0">
              <div className="flex items-center gap-1.5">
                <span className="text-[10px] text-[#8F8A80] font-mono bg-[#262624] rounded px-1.5 py-0.5">[{i + 1}]</span>
                {isSafeUrl(r.url) ? <a href={r.url} target="_blank" rel="noreferrer" className="text-green-400 font-medium hover:underline">{r.title}</a> : <span className="text-green-400 font-medium">{r.title}</span>}
              </div>
              <p className="text-[#8F8A80] mt-0.5 leading-relaxed">{r.snippet}</p>
            </div>
          ))}
          {tool.tool === 'vision' && (
            <p className="text-[#84807A] whitespace-pre-wrap leading-relaxed">{tool.content}</p>
          )}
          {tool.tool === 'browser' && tool.content && (
            <div>
              <p className="text-[#A8A196]">{tool.content.text || 'Browser'}</p>
              {tool.content.url && isSafeUrl(tool.content.url) && (
                <a href={tool.content.url} target="_blank" rel="noreferrer"
                  className="text-[#D97757] hover:underline break-all mt-1 block">{tool.content.url}</a>
              )}
            </div>
          )}
          {tool.tool === 'youtube' && tool.content && (
            <div>
              <p className="text-[#A8A196] font-medium">{tool.content.title}</p>
              <p className="text-[#8F8A80] mt-1 leading-relaxed line-clamp-4">{tool.content.transcript?.slice(0, 400)}…</p>
            </div>
          )}
          {tool.tool === 'todo' && tool.content && (
            <div className="text-[#A8A196]">
              <p className="font-medium text-green-400">{tool.content.subject}: {tool.content.task}</p>
              <p className="text-[#8F8A80] mt-1">Due {tool.content.due_date || '—'} · {tool.content.estimated_mins}m · {tool.content.priority}</p>
            </div>
          )}
          {tool.tool === 'todos' && Array.isArray(tool.content) && (
            <div className="space-y-1">
              {tool.content.length === 0 ? <p className="text-[#8F8A80]">All caught up!</p> : tool.content.map((t, i) => (
                <div key={i} className="flex items-center justify-between py-1 border-b border-[#262624] last:border-0">
                  <span className="text-[#A8A196] truncate">{t.subject}: {t.task}</span>
                  <span className="text-[10px] text-[#8F8A80] ml-2">{t.due_date || ''}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export { ToolResult }
