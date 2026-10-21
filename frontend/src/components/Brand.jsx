import { useId } from 'react'

/**
 * Brand system — product: ARIA (AI Study Assistant).
 * Single source of truth for the product name, wordmark and logo mark.
 * Mark: an ascending curve of nodes inside a violet→cyan gradient
 * squircle — a mind evolving upward.
 */
export const BRAND = {
  product: 'ARIA',
  tagline: 'AI Study Assistant',
}

/** The logo mark — works at 20px favicon sizes and 64px hero sizes. */
export function BrandMark({ size = 28, glow = false, className = '' }) {
  const gid = useId().replace(/[^a-zA-Z0-9]/g, '')
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
      style={glow ? { filter: 'drop-shadow(0 0 14px rgba(124,92,255,0.45))' } : undefined}
    >
      <defs>
        <linearGradient id={`aria-g-${gid}`} x1="4" y1="26" x2="28" y2="5" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#6946f3" />
          <stop offset="0.55" stopColor="#7c5cff" />
          <stop offset="1" stopColor="#22d3ee" />
        </linearGradient>
      </defs>
      <rect x="1" y="1" width="30" height="30" rx="9" fill={`url(#aria-g-${gid})`} />
      {/* evolution curve — rising thought */}
      <path
        d="M8.6 22.9c3.1-.15 5-1.7 7.3-4.6 2.4-3 4.2-4.3 7-4.9"
        stroke="#fff"
        strokeWidth="2.2"
        strokeLinecap="round"
      />
      {/* origin node (small) */}
      <circle cx="8.6" cy="22.9" r="2.1" fill="#fff" fillOpacity="0.85" />
      {/* evolved node (bright, with soft ring) */}
      <circle cx="22.9" cy="13.4" r="5.4" fill="#fff" fillOpacity="0.18" />
      <circle cx="22.9" cy="13.4" r="2.9" fill="#fff" />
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
