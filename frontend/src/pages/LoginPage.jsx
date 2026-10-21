import { useState } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import { LogIn, UserPlus, AlertTriangle } from 'lucide-react'
import { login, register, setToken } from '../services/auth'
import { useStore } from '../store'
import { BrandMark, BRAND } from '../components/Brand'
import CountryLanguageFields from '../components/CountryLanguageFields'
import { t } from '../i18n'
/**
 * The sign-in / sign-up page (Section 13). Shown only when the backend
 * runs in accounts mode and no valid session exists. Local mode never
 * routes here — the family keeps exactly its open behavior.
 */
export default function LoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const setAuth = useStore(s => s.setAuth)
  const [tab, setTab] = useState('login') // login | register
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [displayName, setDisplayName] = useState('')
  // §14B — the new account's curriculum country + teaching language; the
  // backend stores these on the account (per-account profile overlay).
  const [country, setCountry] = useState('au')
  const [language, setLanguage] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const from = location.state?.from || '/'

  async function submit(e) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const me = tab === 'login'
        ? await login(username.trim().toLowerCase(), password)
        : await register(username.trim().toLowerCase(), password, displayName.trim(), {
            country,
            ...(language ? { language } : {}),
          })
      setToken(me.token)
      setAuth(me)
      navigate(from, { replace: true })
    } catch (err) {
      setError(err.message || 'Something went wrong.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="h-full w-full relative flex items-center justify-center px-4 overflow-hidden bg-aria-bg">
      {/* Ambient accent glow — premium first impression */}
      <div aria-hidden="true" className="absolute inset-0 pointer-events-none"
        style={{ background: 'radial-gradient(ellipse 65% 45% at 50% -8%, rgba(124, 92, 255, 0.16), transparent 62%)' }} />
      <div className="relative w-full max-w-sm">
        <div className="text-center mb-7">
          <div className="w-14 h-14 rounded-2xl bg-aria-accent/15 ring-1 ring-aria-accent/30 flex items-center justify-center mx-auto mb-4 shadow-[0_0_36px_rgba(124,92,255,0.28)]">
            <BrandMark size={30} />
          </div>
          <h1 className="text-xl font-semibold tracking-tight text-aria-text">{t('Sign in')} to {BRAND.product}</h1>
          <p className="text-[13px] text-aria-muted mt-1.5">
            {t('Your chats, notes and progress stay private to your account.')}
          </p>
        </div>

        <div className="flex gap-1 mb-4 bg-aria-surface border border-aria-border rounded-full p-1">
          {[
            { id: 'login', label: t('Sign in'), icon: LogIn },
            { id: 'register', label: t('New account'), icon: UserPlus },
          ].map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              onClick={() => { setTab(id); setError('') }}
              className={`flex-1 flex items-center justify-center gap-1.5 py-2 rounded-full text-xs font-medium transition-colors ${
                tab === id ? 'bg-aria-surface-variant text-aria-accent-light' : 'text-aria-muted hover:text-aria-text'
              }`}
            >
              <Icon size={14} /> {label}
            </button>
          ))}
        </div>

        <form onSubmit={submit} className="bg-aria-surface border border-aria-border rounded-2xl p-5 space-y-3.5 shadow-pop">
          {tab === 'register' && (
            <>
              <label className="block">
                <span className="text-[11px] text-aria-muted">{t('Display name')} ({'optional'})</span>
                <input
                  value={displayName}
                  onChange={e => setDisplayName(e.target.value)}
                  autoComplete="name"
                  className="mt-1 w-full bg-aria-bg border border-aria-border rounded-lg px-3 py-2 text-sm text-aria-text placeholder-aria-muted transition-colors focus:border-aria-accent focus:ring-2 focus:ring-aria-accent/25 outline-none"
                />
              </label>
              <CountryLanguageFields
                role="signup"
                country={country}
                language={language}
                onChange={({ country: c, language: l }) => {
                  if (c !== undefined) setCountry(c)
                  if (l !== undefined) setLanguage(l)
                }}
                compact
              />
            </>
          )}
          <label className="block">
            <span className="text-[11px] text-aria-muted">{t('Username')}</span>
            <input
              value={username}
              onChange={e => setUsername(e.target.value)}
              autoComplete="username"
              required
              className="mt-1 w-full bg-aria-bg border border-aria-border rounded-lg px-3 py-2 text-sm text-aria-text placeholder-aria-muted transition-colors focus:border-aria-accent focus:ring-2 focus:ring-aria-accent/25 outline-none"
            />
          </label>
          <label className="block">
            <span className="text-[11px] text-aria-muted">{t('Password')}</span>
            <input
              type="password"
              value={password}
              onChange={e => setPassword(e.target.value)}
              autoComplete={tab === 'login' ? 'current-password' : 'new-password'}
              required
              className="mt-1 w-full bg-aria-bg border border-aria-border rounded-lg px-3 py-2 text-sm text-aria-text placeholder-aria-muted transition-colors focus:border-aria-accent focus:ring-2 focus:ring-aria-accent/25 outline-none"
            />
            {tab === 'register' && (
              <span className="text-[10px] text-aria-muted/70 mt-1 block">
                {t('At least 10 characters with letters and digits.')}
              </span>
            )}
          </label>

          {error && (
            <div className="flex items-start gap-2 bg-red-500/10 border border-red-500/25 rounded-lg px-3 py-2">
              <AlertTriangle size={14} className="text-red-400 shrink-0 mt-0.5" />
              <p className="text-xs text-red-300 break-words">{error}</p>
            </div>
          )}

          <button
            type="submit"
            disabled={busy || !username || !password}
            className="w-full py-2.5 rounded-full bg-aria-accent hover:bg-aria-accent-dark shadow-accent-glow disabled:opacity-40 disabled:cursor-not-allowed disabled:shadow-none text-white text-sm font-medium transition-all"
          >
            {busy ? 'Please wait…' : tab === 'login' ? t('Sign in') : t('Create account')}
          </button>
        </form>

        <p className="text-[10px] text-aria-muted/70 text-center mt-5">
          {t('New accounts are always student accounts. Admin accounts can only be created by the operator on the server.')}
        </p>
      </div>
    </div>
  )
}
