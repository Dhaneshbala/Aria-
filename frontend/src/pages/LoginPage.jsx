import { useEffect, useRef, useState } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import { LogIn, UserPlus, AlertTriangle } from 'lucide-react'
import { fetchAuthConfig, login, register, setToken } from '../services/auth'
import { useStore } from '../store'
import { BrandMark, BRAND } from '../components/Brand'
import CountryLanguageFields from '../components/CountryLanguageFields'
import { t } from '../i18n'

const TURNSTILE_SCRIPT = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit'
const TURNSTILE_FAILED = 'Human verification could not load. Check your connection, then retry. You can still sign in.'

/** Load Cloudflare's explicit-render script once, sharing the promise. */
function loadTurnstile() {
  if (window.turnstile) return Promise.resolve()
  if (!window.__ariaTurnstileLoad) {
    window.__ariaTurnstileLoad = new Promise((resolve, reject) => {
      const script = document.createElement('script')
      script.src = TURNSTILE_SCRIPT
      script.async = true
      script.defer = true
      script.onload = () => resolve()
      script.onerror = () => {
        window.__ariaTurnstileLoad = null
        script.remove()
        reject(new Error('Turnstile failed to load'))
      }
      document.head.appendChild(script)
    })
  }
  return window.__ariaTurnstileLoad
}

/**
 * The sign-in / sign-up page (Section 13). Shown only when the backend
 * runs in accounts mode and no valid session exists. Local mode never
 * routes here — the family keeps exactly its open behavior.
 *
 * The public online instance adds Cloudflare Turnstile on the register
 * tab when the backend reports a site key. With no site key (local mode,
 * or an intentionally unprotected pilot) this page behaves exactly as
 * before: no script is loaded and no token is required.
 */
export default function LoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const setAuth = useStore(s => s.setAuth)
  const [tab, setTab] = useState('login') // login | register
  const [username, setUsername] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [displayName, setDisplayName] = useState('')
  // New accounts pick their country + teaching language right here
  const [country, setCountry] = useState('au')
  const [language, setLanguage] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  // Public sign-up capabilities (accounts mode, registration, Turnstile key)
  const [authConfig, setAuthConfig] = useState(null)
  const [configError, setConfigError] = useState('')
  const [configAttempt, setConfigAttempt] = useState(0)
  // Turnstile widget state — empty when no site key is configured
  const [turnstileToken, setTurnstileToken] = useState('')
  const [turnstileError, setTurnstileError] = useState('')
  const [turnstileAttempt, setTurnstileAttempt] = useState(0)
  const turnstileContainer = useRef(null)
  const turnstileWidget = useRef(null)

  const from = location.state?.from || '/'
  const siteKey = authConfig?.turnstile_site_key || ''
  const configLoading = authConfig === null && !configError
  const needsTurnstile = tab === 'register' && !!siteKey

  // Fetch the public config once: it decides whether this page renders a
  // Turnstile widget at all. A failure must never break the login tab.
  useEffect(() => {
    let alive = true
    setConfigError('')
    fetchAuthConfig()
      .then(cfg => {
        if (alive) setAuthConfig(cfg)
      })
      .catch(() => {
        if (!alive) return
        setAuthConfig(null)
        setConfigError(t('Could not load sign-up settings. Check your connection and reload the page.'))
      })
    return () => { alive = false }
  }, [configAttempt])

  // Explicit Turnstile render on the register tab, only when configured.
  useEffect(() => {
    if (!needsTurnstile) return undefined
    let alive = true
    setTurnstileToken('')
    setTurnstileError('')
    const container = turnstileContainer.current
    loadTurnstile()
      .then(() => {
        if (!alive || !container) return
        try {
          turnstileWidget.current = window.turnstile.render(container, {
            sitekey: siteKey,
            theme: 'dark',
            callback: token => {
              if (!alive) return
              setTurnstileToken(token || '')
              setTurnstileError('')
            },
            'expired-callback': () => {
              if (!alive) return
              setTurnstileToken('')
              setTurnstileError(t('Human verification expired — please complete it again.'))
            },
            'error-callback': () => {
              if (!alive) return
              setTurnstileToken('')
              setTurnstileError(t('Human verification failed to load. Please retry.'))
            },
          })
        } catch {
          setTurnstileError(t(TURNSTILE_FAILED))
        }
      })
      .catch(() => {
        if (alive) setTurnstileError(t(TURNSTILE_FAILED))
      })
    return () => {
      alive = false
      const id = turnstileWidget.current
      turnstileWidget.current = null
      if (id != null) {
        try { window.turnstile?.remove(id) } catch {}
      }
      if (container) container.innerHTML = ''
    }
  }, [needsTurnstile, siteKey, turnstileAttempt])

  function resetTurnstile() {
    setTurnstileToken('')
    const id = turnstileWidget.current
    if (id != null && window.turnstile?.reset) {
      try { window.turnstile.reset(id) } catch {}
    }
  }

  async function submit(e) {
    e.preventDefault()
    if (busy) return
    if (tab === 'register' && configError) {
      setError(configError)
      return
    }
    if (tab === 'register' && configLoading) {
      setError(t('Still checking sign-up protection — try again in a moment.'))
      return
    }
    if (needsTurnstile && !turnstileToken) {
      setError(t('Please complete the human verification first.'))
      return
    }
    setBusy(true)
    setError('')
    try {
      const me = tab === 'login'
        ? await login(username.trim().toLowerCase(), password)
        : await register(username.trim().toLowerCase(), password, displayName.trim(), {
            email: email.trim().toLowerCase(),
            country,
            ...(language ? { language } : {}),
          }, needsTurnstile ? turnstileToken : '')
      setToken(me.token)
      setAuth(me)
      navigate(from, { replace: true })
    } catch (err) {
      setError(err.message || 'Something went wrong.')
      // Turnstile tokens are single-use; a failed attempt needs a fresh one.
      if (needsTurnstile) resetTurnstile()
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="h-full w-full relative flex items-center justify-center px-4 overflow-hidden bg-aria-bg">
      {/* Ambient accent glow — premium first impression */}
      <div aria-hidden="true" className="absolute inset-0 pointer-events-none"
        style={{ background: 'radial-gradient(ellipse 65% 45% at 50% -8%, rgba(217, 119, 87, 0.16), transparent 62%)' }} />
      <div className="relative w-full max-w-sm">
        <div className="text-center mb-7">
          <div className="w-14 h-14 rounded-2xl bg-aria-accent/15 ring-1 ring-aria-accent/30 flex items-center justify-center mx-auto mb-4 shadow-[0_0_36px_rgba(217, 119, 87,0.28)]">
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
                <span className="text-[11px] text-aria-muted">{t('Email')}</span>
                <input
                  type="email"
                  value={email}
                  onChange={e => setEmail(e.target.value)}
                  autoComplete="email"
                  maxLength={254}
                  required
                  placeholder="you@school.edu"
                  className="mt-1 w-full bg-aria-bg border border-aria-border rounded-lg px-3 py-2 text-sm text-aria-text placeholder-aria-muted transition-colors focus:border-aria-accent focus:ring-2 focus:ring-aria-accent/25 outline-none"
                />
                <span className="text-[10px] text-aria-muted/70 mt-1 block">
                  {t('Use your full email address; you can sign in with it later.')}
                </span>
              </label>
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
                mode="signup"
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
            <span className="text-[11px] text-aria-muted">
              {tab === 'login' ? t('Email or username') : `${t('Username')} (optional)`}
            </span>
            <input
              value={username}
              onChange={e => setUsername(e.target.value)}
              autoComplete="username"
              required={tab !== 'register'}
              maxLength={tab === 'login' ? 254 : 32}
              placeholder={tab === 'register' ? t('Leave blank to generate from your email') : ''}
              className="mt-1 w-full bg-aria-bg border border-aria-border rounded-lg px-3 py-2 text-sm text-aria-text placeholder-aria-muted transition-colors focus:border-aria-accent focus:ring-2 focus:ring-aria-accent/25 outline-none"
            />
            {tab === 'register' && username && (
              <span className="text-[10px] text-aria-muted/70 mt-1 block">
                {t('3–32 chars: letters, digits, . _ -')}
              </span>
            )}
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

          {needsTurnstile && (
            <div className="rounded-lg border border-aria-border bg-aria-bg px-3 py-3">
              <div ref={turnstileContainer} className="flex justify-center min-h-[65px]" />
              {turnstileError && (
                <div className="mt-2 flex items-start justify-between gap-2">
                  <p className="text-[11px] text-red-300 break-words">{turnstileError}</p>
                  <button
                    type="button"
                    onClick={() => setTurnstileAttempt(n => n + 1)}
                    className="text-[11px] text-aria-accent-light hover:underline shrink-0"
                  >
                    {t('Retry')}
                  </button>
                </div>
              )}
            </div>
          )}

          {tab === 'register' && configError && (
            <div className="flex items-start gap-2 bg-amber-500/10 border border-amber-500/25 rounded-lg px-3 py-2">
              <AlertTriangle size={14} className="text-amber-400 shrink-0 mt-0.5" />
              <p className="text-xs text-amber-200 break-words flex-1">{configError}</p>
              <button
                type="button"
                onClick={() => setConfigAttempt(n => n + 1)}
                className="text-[11px] text-aria-accent-light hover:underline shrink-0"
              >
                {t('Retry')}
              </button>
            </div>
          )}

          {error && (
            <div className="flex items-start gap-2 bg-red-500/10 border border-red-500/25 rounded-lg px-3 py-2">
              <AlertTriangle size={14} className="text-red-400 shrink-0 mt-0.5" />
              <p className="text-xs text-red-300 break-words">{error}</p>
            </div>
          )}

          <button
            type="submit"
            disabled={
              busy || !password || (tab === 'login' ? !username : !email) ||
              (tab === 'register' &&
                (configLoading || !!configError || (!!siteKey && !turnstileToken)))
            }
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
