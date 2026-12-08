import { useId } from 'react'

/**
 * Brand system — product: ARIA (AI Study Assistant).
 * Single source of truth for the product name, wordmark and logo mark.
 * Mark: a radiating "spark" of rounded rays in flat coral — thinking,
 * warming up. (Claude/Anthropic-style asterisk, redrawn for ARIA.)
 */
export const BRAND = {
  product: 'ARIA',
  tagline: 'AI Study Assistant',
}

/** The spark ray angles & lengths — organic asterisk, alternating reach. */
const RAYS = [
  { a: -90, r1: 4.2, r2: 12.5 },   // N
  { a: -45, r1: 4.4, r2: 10.0 },   // NE shorter
  { a: 0, r1: 4.2, r2: 12.5 },     // E
  { a: 45, r1: 4.4, r2: 10.0 },    // SE shorter
  { a: 90, r1: 4.2, r2: 12.5 },    // S
  { a: 135, r1: 4.4, r2: 10.0 },   // SW shorter
  { a: 180, r1: 4.2, r2: 12.5 },   // W
  { a: -135, r1: 4.4, r2: 10.0 },  // NW shorter
]

function rayEndpoints(cx, cy, aDeg, r1, r2) {
  const rad = (aDeg * Math.PI) / 180
  const cos = Math.cos(rad), sin = Math.sin(rad)
  return {
    x1: cx + cos * r1, y1: cy + sin * r1,
    x2: cx + cos * r2, y2: cy + sin * r2,
  }
}

/** The logo mark — works at 20px favicon sizes and 64px hero sizes. */
export function BrandMark({ size = 28, glow = false, className = '', color = '#D97757' }) {
  const gid = useId().replace(/[^a-zA-Z0-9]/g, '')
  const cx = 16, cy = 16
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
      style={glow ? { filter: 'drop-shadow(0 0 14px rgba(217, 119, 87,0.45))' } : undefined}
    >
      <defs>
        <linearGradient id={`aria-s-${gid}`} x1="6" y1="6" x2="26" y2="26" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor={color} />
          <stop offset="1" stopColor={color} stopOpacity="0.82" />
        </linearGradient>
      </defs>
      {RAYS.map(({ a, r1, r2 }, i) => {
        const { x1, y1, x2, y2 } = rayEndpoints(cx, cy, a, r1, r2)
        return (
          <line
            key={i}
            x1={x1} y1={y1} x2={x2} y2={y2}
            stroke={`url(#aria-s-${gid})`}
            strokeWidth="3.1"
            strokeLinecap="round"
          />
        )
      })}
      {/* warm center dot — the spark's heart */}
      <circle cx={cx} cy={cy} r="1.6" fill={color} />
    </svg>
  )
}

/** Mark + wordmark (+ optional tagline) — used in headers, login, onboarding. */
export function BrandLockup({
  markSize = 26,
  showProduct = true,
  showTagline = false,
  productClass = 'text-[19px] font-semibold tracking-tight text-aria-text',
  taglineClass = 'text-[10.5px] text-aria-muted',
  className = '',
}) {
  return (
    <div className={`flex items-center gap-2.5 select-none ${className}`}>
      <BrandMark size={markSize} />
      {showProduct && (
        <div className="flex flex-col leading-tight">
          <span className={productClass}>{BRAND.product}</span>
          {showTagline && <span className={taglineClass}>{BRAND.tagline}</span>}
        </div>
      )}
    </div>
  )
}
