import { useEffect, useState } from 'react'
import { useStore } from '../store'
import { apiFetch, saveConfig } from '../services/api'
import { showToast } from './Toast'
import { ChevronRight, Globe2, Sparkles } from 'lucide-react'
import { BrandMark, BRAND } from './Brand'
import CountryLanguageFields from './CountryLanguageFields'
import { t } from '../i18n'

const SUBJECTS = ['Maths', 'English', 'Science', 'History', 'Geography', 'PDHPE', 'Technology', 'Art', 'Music', 'Commerce']

export default function Onboarding({ onComplete }) {
  const { config, setConfig } = useStore()
  const [step, setStep] = useState(0)
  const [name, setName] = useState('')
  const [selectedSubjects, setSelectedSubjects] = useState([])
  const [country, setCountry] = useState('au')
  const [language, setLanguage] = useState('')

  // Escape closes the welcome dialog. No dep array: re-subscribe each render so
  // the handler always sees the latest name/subjects (avoiding a stale closure
  // that would save an empty name).
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') handleFinish() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  if (config.student_name && config.student_name !== 'Student') return null

  const toggleSubject = (s) => {
    setSelectedSubjects(prev => prev.includes(s) ? prev.filter(x => x !== s) : [...prev, s])
  }

  const handleFinish = async () => {
    const finalName = name.trim() || 'Student'
    // §14B — persist the account's country + teaching language too (non-fatal
    // if the session can't write it; registration carries them anyway).
    try {
      await apiFetch('/api/v2/student/profile', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ country, ...(language ? { language } : {}) }),
      })
    } catch {}
    try {
      await saveConfig({ student_name: finalName, subjects: selectedSubjects })
      setConfig({ ...config, student_name: finalName })
      showToast(`Welcome, ${finalName}! Let's start learning.`, 'success', 3000)
      onComplete?.()
    } catch {
      showToast('Setup saved locally', 'success', 2000)
      setConfig({ ...config, student_name: finalName })
      onComplete?.()
    }
  }

  // Escape closes the dialog; window-level for reliability — keep with the hook above
  return (
    <div className="fixed inset-0 z-50 bg-aria-bg flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-label="Welcome to ARIA">
      <div className="w-full max-w-md">
        {step === 0 && (
          <div className="text-center">
            <div className="w-16 h-16 rounded-2xl bg-aria-accent/15 ring-1 ring-aria-accent/30 flex items-center justify-center mx-auto mb-4 shadow-[0_0_36px_rgba(124,92,255,0.28)]">
              <BrandMark size={34} />
            </div>
            <h1 className="text-[28px] font-normal text-aria-text mb-2">Welcome to {BRAND.product}</h1>
            <p className="text-sm text-aria-muted mb-8">Your personal AI learning coach. Let's get you set up.</p>
            <input
              type="text"
              value={name}
              aria-label="Your name"
              onChange={e => setName(e.target.value)}
              placeholder="What's your name?"
              className="w-full px-4 py-3 bg-aria-surface border border-aria-border rounded-xl text-aria-text placeholder-[#5f6368] outline-none focus:border-aria-accent text-center text-lg"
              ref={el => { if (el) el.focus() }}
              onKeyDown={e => e.key === 'Enter' && setStep(1)}
            />
            <button onClick={() => setStep(1)}
              className="mt-4 w-full py-3 rounded-xl bg-aria-accent text-white font-semibold text-sm flex items-center justify-center gap-2 hover:bg-aria-accent-dark transition-colors">
              Continue <ChevronRight size={16} />
            </button>
          </div>
        )}

        {step === 1 && (
          <div className="text-center">
            <div className="w-12 h-12 rounded-full bg-aria-accent/15 flex items-center justify-center mx-auto mb-3">
              <Globe2 size={24} className="text-aria-accent-light" />
            </div>
            <h2 className="text-[24px] font-normal text-aria-text mb-1">{t('Where do you study?')}</h2>
            <p className="text-xs text-aria-muted mb-6">
              Your curriculum, labels, examples and teaching language follow your country.
            </p>
            <div className="text-left mb-6">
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
            </div>
            <button onClick={() => setStep(2)}
              className="w-full py-3 rounded-xl bg-aria-accent text-white font-semibold text-sm flex items-center justify-center gap-2 hover:bg-aria-accent-dark transition-colors">
              Continue <ChevronRight size={16} />
            </button>
          </div>
        )}

        {step === 2 && (
          <div className="text-center">
            <div className="w-12 h-12 rounded-full bg-aria-accent/15 flex items-center justify-center mx-auto mb-3">
              <Sparkles size={24} className="text-aria-accent-light" />
            </div>
            <h2 className="text-[24px] font-normal text-aria-text mb-1">What are you studying?</h2>
            <p className="text-xs text-aria-muted mb-6">Pick your subjects — we'll tailor quizzes and focus areas.</p>
            <div className="flex flex-wrap gap-2 justify-center mb-6">
              {SUBJECTS.map(s => (
                <button key={s} onClick={() => toggleSubject(s)}
                  aria-pressed={selectedSubjects.includes(s)}
                  aria-label={`Study ${s}`}
                  className={`px-4 py-2 rounded-full text-sm border transition-all ${
                    selectedSubjects.includes(s)
                      ? 'bg-aria-accent/15 border-aria-accent/60 text-aria-accent-light'
                      : 'bg-aria-surface border-aria-border text-aria-muted hover:border-[#2f343d]'
                  }`}>
                  {s}
                </button>
              ))}
            </div>
            <button onClick={handleFinish}
              className="w-full py-3 rounded-xl bg-aria-accent text-white font-semibold text-sm flex items-center justify-center gap-2 hover:bg-aria-accent-dark transition-colors">
              Start learning <Sparkles size={14} />
            </button>
            <button onClick={handleFinish} className="mt-2 text-xs text-aria-muted hover:text-aria-text">
              Skip for now
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
