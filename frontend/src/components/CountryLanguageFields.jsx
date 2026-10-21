/**
 * §14B — country + teaching-language control, per account.
 *
 * A reusable two-select widget bound to GET/PUT /api/v2/student/profile.
 * Used by the register flow (role: 'signup', writes nothing — the values
 * ride along in the register request body) and anywhere the logged-in
 * account edits their own profile (Admin → Student, onboarding).
 *
 * Changing country re-defaults the teaching language backend-side; the
 * "Default" language choice resets the overlay so the country's default
 * applies again.
 */

import { useEffect, useState } from 'react'
import { apiFetch } from '../services/api'
import { showToast } from './Toast'
import { setUiLanguage, useI18n } from '../i18n'

const COUNTRIES = [
  { code: 'au', label: '🇦🇺 Australia (NSW)' },
  { code: 'us', label: '🇺🇸 United States' },
  { code: 'uk', label: '🇬🇧 United Kingdom (England)' },
  { code: 'cn', label: '🇨🇳 中国 China' },
  { code: 'intl', label: '🌍 International / Other' },
]

const LANGUAGES = [
  { code: '', label: 'Default (follow country)' },
  { code: 'en', label: 'English' },
  { code: 'zh-Hans', label: '中文（简体）' },
  { code: 'es', label: 'Español' },
  { code: 'hi', label: 'हिन्दी' },
  { code: 'ar', label: 'العربية' },
  { code: 'vi', label: 'Tiếng Việt' },
  { code: 'ja', label: '日本語' },
  { code: 'ko', label: '한국어' },
]

export default function CountryLanguageFields({
  role = 'own', // 'own' (live PUT) | 'signup' (values lifted by caller)
  country: countryProp,
  language: languageProp,
  onChange,
  compact = false,
}) {
  const { t } = useI18n()
  const [profile, setProfile] = useState(null)

  useEffect(() => {
    if (role === 'own') {
      apiFetch('/api/v2/student/profile')
        .then((r) => r.json())
        .then((p) => {
          setProfile(p)
          if (p.language === 'zh-Hans') setUiLanguage('zh-Hans')
        })
        .catch(() => {})
    }
  }, [])

  const cntry = role === 'signup' ? countryProp : profile?.country || 'au'
  const lang = role === 'signup' ? languageProp : profile?.language || ''

  const put = async (fields) => {
    try {
      const r = await apiFetch('/api/v2/student/profile', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(fields),
      })
      const p = await r.json()
      setProfile(p)
      if (p.language === 'zh-Hans') setUiLanguage('zh-Hans')
      showToast(t('Saved') + ' — ' + (p.country_name || ''))
      return p
    } catch (e) {
      showToast('Could not save: ' + e.message)
      return null
    }
  }

  const selCls =
    'rounded-xl border border-[color:var(--border)] bg-[color:var(--surface-2)] px-3 py-2 text-sm text-[color:var(--text)] focus:outline-none focus:ring-2 focus:ring-[color:var(--accent)]/40 w-full'

  return (
    <div className={compact ? 'grid grid-cols-1 gap-3' : 'grid grid-cols-1 sm:grid-cols-2 gap-3'}>
      <label className="block">
        <span className="mb-1 block text-xs font-medium text-[color:var(--text-dim)]">
          {t('Country & curriculum')}
        </span>
        <select
          className={selCls}
          value={cntry}
          onChange={(e) =>
            role === 'signup'
              ? onChange?.({ country: e.target.value })
              : put({ country: e.target.value })
          }
        >
          {COUNTRIES.map((c) => (
            <option key={c.code} value={c.code}>{c.label}</option>
          ))}
        </select>
      </label>
      <label className="block">
        <span className="mb-1 block text-xs font-medium text-[color:var(--text-dim)]">
          {t('Tuition language')}
        </span>
        <select
          className={selCls}
          value={lang}
          onChange={(e) =>
            role === 'signup'
              ? onChange?.({ language: e.target.value || undefined })
              : put({ language: e.target.value })
          }
        >
          {LANGUAGES.map((l) => (
            <option key={l.code} value={l.code}>{l.label}</option>
          ))}
        </select>
      </label>
      {role === 'own' && profile?.curriculum_system && (
        <p className={'text-xs text-[color:var(--text-dim)] sm:col-span-2'}>
          {profile.curriculum_system} · {profile.grade_label}
        </p>
      )}
    </div>
  )
}
