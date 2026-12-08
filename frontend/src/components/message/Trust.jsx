import { useState } from 'react'
import { ShieldCheck, ShieldAlert, BookOpen, ChevronDown, ChevronUp, ExternalLink } from 'lucide-react'

function VerificationBadge({ verification }) {
  const { verified, notes } = verification
  if (verified) {
    return (
      <div className="flex items-start gap-1.5 text-xs text-green-400/90 bg-green-500/8 border border-green-500/20 rounded-lg px-3 py-1.5">
        <ShieldCheck size={13} className="flex-shrink-0 mt-0.5" />
        <span>Fact-checked against web sources — no errors found{notes ? ` · ${notes}` : ''}</span>
      </div>
    )
  }
  return (
    <div className="flex items-start gap-1.5 text-xs text-amber-400/90 bg-amber-500/8 border border-amber-500/20 rounded-lg px-3 py-1.5">
      <ShieldAlert size={13} className="flex-shrink-0 mt-0.5" />
      <span>Fact-check flag: {notes || 'some claims may need verification'}</span>
    </div>
  )
}
// ── Citations panel (source-grounded references) ──────────────────────────────

function CitationsPanel({ citations = [], sources = [] }) {
  const [expanded, setExpanded] = useState(false)
  if (!citations?.length && !sources?.length) return null

  // Prefer the complete registered source list: it also shows sources the
  // model read but did not cite, which is exactly what a student needs when
  // deciding whether an answer is well grounded.
  const citedKeys = new Set(
    (citations || []).map(c => `${c.source_type}-${c.source_url || c.source_title}`)
  )
  const items = (sources?.length ? sources : citations).map((s, i) => {
    const type = s.type || s.source_type || 'source'
    const title = s.title || s.source_title || 'Source'
    const url = s.url || s.source_url || ''
    const date = s.date || s.source_date || ''
    return {
      key: `${type}-${url || title}-${i}`,
      index: s.index ?? i + 1,
      type,
      title,
      url,
      date,
      snippet: s.snippet || '',
      cited: citedKeys.size === 0 ? true : citedKeys.has(`${type}-${url || title}`),
    }
  })

  return (
    <div className="border border-[#2E2C2A] rounded-xl overflow-hidden text-xs">
      <button onClick={() => setExpanded(!expanded)}
        className="w-full flex items-center gap-2 px-3 py-2 text-left hover:bg-[#1B1A19] transition-colors">
        <BookOpen size={12} className="text-[#D97757]" />
        <span className="text-[#8F8A80]">
          {citations?.length ? `${citations.length} citation${citations.length > 1 ? 's' : ''}` : 'Sources'}
          {items.length > (citations?.length || 0) ? ` · ${items.length} source${items.length > 1 ? 's' : ''}` : ''}
        </span>
        <span className="ml-auto text-[#8F8A80]">{expanded ? <ChevronUp size={11}/> : <ChevronDown size={11}/>}</span>
      </button>
      {expanded && (
        <div className="bg-[#111] border-t border-[#2E2C2A] px-3 py-2 max-h-64 overflow-y-auto">
          {items.map((src) => (
            <div key={src.key} className="mb-2 pb-2 border-b border-[#262624] last:border-0">
              <div className="flex items-center gap-1.5">
                <span className="text-[10px] text-[#F0EEE9] font-mono bg-[#262624] rounded px-1.5 py-0.5">
                  [{src.index}]
                </span>
                <span className="text-[10px] text-[#8F8A80] font-mono bg-[#262624] rounded px-1.5 py-0.5">
                  {src.type}
                </span>
                {src.url ? (
                  <a href={src.url} target="_blank" rel="noreferrer" className="text-[#D97757] hover:underline flex items-center gap-1">
                    {src.title} <ExternalLink size={9} />
                  </a>
                ) : (
                  <span className="text-[#8F8A80]">{src.title}</span>
                )}
                {src.date && <span className="text-[10px] text-[#8F8A80] ml-auto whitespace-nowrap">{src.date}</span>}
                {!src.cited && <span className="text-[10px] text-[#8F8A80]">read</span>}
              </div>
              {src.snippet && (
                <p className="mt-1 text-[11px] leading-snug text-[#A8A196] line-clamp-2">
                  {src.snippet}
                </p>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export { VerificationBadge, CitationsPanel }
