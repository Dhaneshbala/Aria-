/** Country + language picker, shared by sign-up, onboarding and Admin.
 *
 * | 'mode="signup"' just shows the selects and reports values upward (the
 * register request carries them). mode="own" loads the signed-in
 * account's profile and PUTs changes straight away.
 * Changing the country re-defaults the language on the server side;
 * the "Auto" option removes an explicit language choice the same way.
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
  { code: '', label: 'Auto (same as country)' },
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
  mode = 'own', // 'own' (live PUT) | 'signup' (values lifted by caller)
  country: countryProp,
  language: languageProp,
  onChange,
  compact = false,
}) {
  const { t } = useI18n()
  const [profile, setProfile] = useState(null)

  useEffect(() => {
    if (mode === 'own') {
      apiFetch('/api/v2/student/profile')
        .then((r) => r.json())
        .then((p) => {
          setProfile(p)
          if (p.language === 'zh-Hans') setUiLanguage('zh-Hans')
        })
        .catch(() => {})
    }
  }, [])

  const cntry = mode === 'signup' ? countryProp : profile?.country || 'au'
  const lang = mode === 'signup' ? languageProp : profile?.language || ''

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
      showToast(fields.country ? `Now teaching ${p.country_name} stuff` : t('Saved'))
      return p
    } catch (e) {
      showToast('Could not save: ' + e.message)
      return null
    }
  }

  const selCls =
    'mt-1 w-full bg-aria-bg border border-aria-border rounded-lg px-3 py-2 text-sm text-aria-text outline-none transition-colors focus:border-aria-accent focus:ring-2 focus:ring-aria-accent/25'

  return (
    <div className={compact ? 'grid grid-cols-1 gap-3' : 'grid grid-cols-1 sm:grid-cols-2 gap-3'}>
      <label className="block">
        <span className="text-[11px] text-aria-muted">
          {t('Country')}
        </span>
        <select
          className={selCls}
          value={cntry}
          onChange={(e) =>
            mode === 'signup'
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
        <span className="text-[11px] text-aria-muted">
          {t('Tuition language')}
        </span>
        <select
          className={selCls}
          value={lang}
          onChange={(e) =>
            mode === 'signup'
              ? onChange?.({ language: e.target.value || undefined })
              : put({ language: e.target.value })
          }
        >
          {LANGUAGES.map((l) => (
            <option key={l.code} value={l.code}>{l.label}</option>
          ))}
        </select>
      </label>
      {mode === 'own' && profile?.curriculum_system && (
        <p className="mt-1 text-[11px] text-aria-muted sm:col-span-2">
          {profile.curriculum_system} · {profile.grade_label}
        </p>
      )}
    </div>
  )
}
