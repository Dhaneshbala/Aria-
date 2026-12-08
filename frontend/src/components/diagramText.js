const DIAGRAM_SPEC_KEY = /"(?:center|branches|visual_type|nodes|edges)"\s*:/

export function isDiagramSpec(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  return (
    typeof value.center === 'string' ||
    Array.isArray(value.branches) ||
    typeof value.visual_type === 'string' ||
    Array.isArray(value.nodes)
  )
}

// Some local models answer a diagram request with the raw {center, branches}
// or {visual_type, nodes} spec instead of prose. The diagram is already
// rendered above, so never show (or let Copy/Listen ingest) that JSON dump.
export function stripDiagramJson(md) {
  let text = String(md || '').trim()
  if (!text) return ''

  text = text
    .replace(/```(?:json)?\s*([\s\S]*?)```/gi, (whole, body) => {
      try {
        return isDiagramSpec(JSON.parse(body.trim())) ? '' : whole
      } catch {
        return whole
      }
    })
    .trim()
  if (!text) return ''

  const firstBrace = text.indexOf('{')
  const lastBrace = text.lastIndexOf('}')
  if (firstBrace !== -1 && lastBrace > firstBrace) {
    const candidate = text.slice(firstBrace, lastBrace + 1)
    try {
      if (isDiagramSpec(JSON.parse(candidate))) {
        const before = text.slice(0, firstBrace).trim()
        const after = text.slice(lastBrace + 1).trim()
        return [before, after].filter(Boolean).join('\n\n')
      }
    } catch {
      // Still streaming — handled below.
    }
  }

  // Hide a partial spec while it is still arriving. Keep any prose that came
  // before it; drop the unfinished object tail.
  if (DIAGRAM_SPEC_KEY.test(text)) {
    if (/^\s*(?:```json\s*)?\{/.test(text)) return ''
    const start = text.search(/\{\s*"(?:center|branches|visual_type|nodes)"/)
    if (start > 0) {
      const before = text.slice(0, start).trim()
      if (DIAGRAM_SPEC_KEY.test(text.slice(start))) return before
    }
  }

  return text
}
