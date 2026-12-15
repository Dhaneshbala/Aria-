import { useState, useEffect, useRef } from 'react'
import {
  clearAllMemory, getComputerUseStatus, getConfig, getDiagnostics, getHealth,
  getModels, getProviderKeys, getUsageSummary, panicComputerUse, saveConfig,
  setProviderKey, unloadModel,
} from '../services/api'
import { getWebVitals, clearWebVitals } from '../services/perf'
import { adminUnlock } from '../services/auth'
import { showToast } from '../components/Toast'
import CountryLanguageFields from '../components/CountryLanguageFields'
import {
  AlertTriangle, BarChart3, Check, Cpu, HardDrive, KeyRound, Lock,
  MousePointer2, RefreshCw, Server, Settings, Trash2, Zap,
} from 'lucide-react'
import { useStore } from '../store'

// 16 GB MacBook Air recommended models — 4B normal, 9B hard, one at a time
const RECOMMENDED = [
  { name: 'qwen3.5:4b',        ram: '~5 GB',  disk: '4.0 GB', role: 'main',      note: '⭐ Normal chat, vision, flashcards, worksheets' },
  { name: 'qwen3.5:9b',        ram: '~9 GB',  disk: '7.6 GB', role: 'hard',      note: '⭐ Deep thinking, quizzes, exams, dense OCR' },
  { name: 'qwen3-embedding:0.6b', ram: '0.6 GB', disk: '639 MB', role: 'embedding', note: '⭐ Embedding — memory & RAG only (not for chat)' },
]

// Cloud provider credential rows (field = backend settings name, whitelisted).
// `shape` = cheap paste-guard: warn if the value doesn't look like that
// vendor's key format (blocks the classic "pasted the error text" accident).
const KEY_ROWS = [
  { field: 'openrouter_api_key', label: 'OpenRouter', hint: 'openrouter.ai — one key, 400+ models incl. Gemma 4 :free', shape: /^sk-or-v1-/, example: 'sk-or-v1-…' },
  { field: 'google_api_key', label: 'Google AI Studio', hint: 'aistudio.google.com — Gemma 4 direct', shape: /^AIza/, example: 'AIza…' },
  { field: 'nvidia_api_key', label: 'NVIDIA NIM', hint: 'build.nvidia.com — Nemotron models', shape: /^nvapi-/, example: 'nvapi-…' },
  { field: 'poolside_api_key', label: 'Poolside', hint: 'poolside.ai — Laguna coding models' },
  { field: 'anthropic_api_key', label: 'Anthropic', hint: 'console.anthropic.com — Claude models', shape: /^sk-ant-/, example: 'sk-ant-…' },
  { field: 'fish_audio_api_key', label: 'Fish Audio (reserved)', hint: 'cloud voice — adapter not wired yet; local Whisper stays active' },
]

export default function AdminPage() {
  const [config, setConfig] = useState({})
  const [models, setModels] = useState([])
  const [health, setHealth] = useState(null)
  const [memory, setMemory] = useState(null)
  const [unloading, setUnloading] = useState(false)
  const [vitals, setVitals] = useState(() => getWebVitals())
  const [usage, setUsage] = useState(null)
  const [keyState, setKeyState] = useState(null)
  const [keyDraft, setKeyDraft] = useState({})
  const [keySaving, setKeySaving] = useState(null)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [clearing, setClearing] = useState(false)
  const [computerUse, setComputerUse] = useState(null)
  const [computerUseBusy, setComputerUseBusy] = useState(false)
  const [apiToken, setApiToken] = useState(() => {
    try { return localStorage.getItem('aria_api_token') ? '••••••••' : '' } catch { return '' }
  })
  const [hasToken, setHasToken] = useState(() => {
    try { return !!localStorage.getItem('aria_api_token') } catch { return false }
  })

  const saveApiToken = () => {
    // '••••••••' placeholder means "keep what's saved" — only store real input
    if (apiToken && apiToken !== '••••••••') {
      try { localStorage.setItem('aria_api_token', apiToken) } catch {}
      setHasToken(true)
      showToast('Server password saved', 'success', 2500)
    } else if (hasToken) {
      showToast('Password unchanged', 'info', 2000)
    } else {
      showToast('Paste the server password first', 'error', 2500)
    }
    setApiToken('••••••••')
  }

  const clearApiToken = () => {
    try { localStorage.removeItem('aria_api_token') } catch {}
    setApiToken('')
    setHasToken(false)
    showToast('Server password removed', 'success', 2000)
  }
  const { setConfig: setStoreConfig, uiPrefs, setUiPrefs, authUser } = useStore()

  // ── Admin step-up: when the gate refuses a change with `admin_locked`
  // (the 15-minute unlock window expired), open a password re-verify and
  // auto-retry that one change. Mirrors AdminDashboard's flow.
  const [stepUp, setStepUp] = useState(null) // { label, run, onFail }
  const [stepUpPw, setStepUpPw] = useState('')
  const stepUpPwRef = useRef(null)
  const [stepUpError, setStepUpError] = useState('')
  const [stepUpBusy, setStepUpBusy] = useState(false)

  useEffect(() => {
    if (!stepUp) return
    const timer = setTimeout(() => stepUpPwRef.current?.focus(), 0)
    return () => clearTimeout(timer)
  }, [stepUp])
  const isLocked = (e) => String(e?.message || '').includes('admin_locked')

  const attempt = async (label, run, onFail) => {
    try {
      await run()
    } catch (e) {
      if (!isLocked(e)) {
        onFail(e)
        return
      }
      setStepUp({ label, run, onFail })
      setStepUpPw('')
      setStepUpError('')
    }
  }

  const confirmStepUp = async () => {
    const job = stepUp
    if (!job || stepUpBusy) return
    setStepUpBusy(true)
    setStepUpError('')
    try {
      await adminUnlock(authUser?.username || '', stepUpPw)
    } catch (e) {
      setStepUpBusy(false)
      setStepUpError(
        String(e?.message || '').includes('401')
          ? 'Wrong password — try again.'
          : e.message || 'Re-verification failed.',
      )
      return
    }
    // Unlocked — close first so a failing retry surfaces as a normal toast.
    setStepUp(null)
    setStepUpPw('')
    try {
      await job.run()
    } catch (e) {
      job.onFail(e)
    } finally {
      setStepUpBusy(false)
    }
  }

  const dismissStepUp = () => {
    setStepUp(null)
    setStepUpPw('')
    setStepUpError('')
  }

  useEffect(() => {
    getConfig().then(setConfig).catch((e) => console.warn('admin config failed', e))
    getModels().then(d => setModels(d.models || [])).catch((e) => console.warn('admin models failed', e))
    getHealth().then(setHealth).catch((e) => console.warn('admin health failed', e))
    getUsageSummary(30).then(setUsage).catch((e) => console.warn('usage summary failed', e))
    getProviderKeys().then(setKeyState).catch((e) => console.warn('provider keys failed', e))
    refreshMemory()
    refreshComputerUse()
  }, [])

  const saveKey = (field, value) => attempt(
    'Save AI provider keys',
    async () => {
      setKeySaving(field)
      try {
        await setProviderKey(field, value)
        setKeyState(await getProviderKeys())
        setKeyDraft(d => ({ ...d, [field]: '' }))
        showToast(value ? 'Key saved — applies immediately' : 'Stored key removed', 'success', 2500)
      } finally {
        setKeySaving(null)
      }
    },
    (e) => showToast(`Key save failed — ${e.message || e}`, 'error', 3500),
  )

  const maybeSaveKey = (row, value) => {
    // Defend pasted text: trim stray spaces/newlines and copied quotes so a
    // good key never trips the format guard.
    const clean = String(value || '').trim().replace(/^["'`]+|["'`]+$/g, '')
    if (clean && row.shape && !row.shape.test(clean)) {
      const ok = window.confirm(
        `This doesn't look like a ${row.label} key (expected something like "${row.example}"). Save anyway?`,
      )
      if (!ok) return
    }
    saveKey(row.field, clean)
  }

  const refreshMemory = () => {
    getDiagnostics()
      .then(d => setMemory(d?.checks?.memory || null))
      .catch((e) => console.warn('admin memory failed', e))
  }

  const refreshComputerUse = () => {
    getComputerUseStatus()
      .then(setComputerUse)
      .catch((e) => console.warn('computer-use status failed', e))
  }

  const freeRam = () => attempt(
    'Free up memory',
    async () => {
      setUnloading(true)
      try {
        const main = config.model || config.reasoning_model || 'qwen3.5:4b'
        const hard = config.hard_model || 'qwen3.5:9b'
        const emb = config.embedding_model || 'qwen3-embedding:0.6b'
        for (const m of [...new Set([main, hard, emb])]) {
          try {
            await unloadModel(m)
          } catch (e) {
            if (isLocked(e)) throw e // escalate the gate instead of swallowing it
          }
        }
        showToast('AI models unloaded — memory freed', 'success', 3000)
        refreshMemory()
      } catch (e) {
        if (isLocked(e)) throw e
        showToast('Unload failed — is Ollama running?', 'error', 3000)
      } finally {
        setUnloading(false)
      }
    },
    (e) => showToast(`Unload failed — ${e.message || e}`, 'error', 3000),
  )

  const refresh = () => {
    getHealth().then(setHealth).catch((e) => console.warn('admin health failed', e))
    getModels().then(d => setModels(d.models || [])).catch((e) => console.warn('admin models failed', e))
  }

  const save = () => attempt(
    'Save settings',
    async () => {
      setSaving(true)
      try {
        const result = await saveConfig(config)
        setStoreConfig(result)
        setSaved(true)
        refreshComputerUse()
        setTimeout(() => setSaved(false), 2500)
      } finally {
        setSaving(false)
      }
    },
    (e) => {
      console.warn('Save settings failed', e)
      showToast('Saving settings failed — check the backend is running', 'error')
    },
  )

  const handleClearMemory = () => {
    if (!window.confirm('Clear all conversation memory and study profiles? This cannot be undone.')) return
    attempt(
      'Clear memory',
      async () => {
        setClearing(true)
        try {
          await clearAllMemory()
          showToast('Memory cleared successfully.', 'success')
        } finally {
          setClearing(false)
        }
      },
      () => showToast('Could not clear memory — try again', 'error'),
    )
  }

  const revokeComputerUse = () => attempt(
    'Revoke computer-use session',
    async () => {
      setComputerUseBusy(true)
      try {
        const snapshot = await panicComputerUse()
        setComputerUse(snapshot)
        showToast('Computer-use session revoked — pointer control is off', 'success', 3500)
      } finally {
        setComputerUseBusy(false)
      }
    },
    (e) => showToast(`Could not revoke computer use — ${e.message || e}`, 'error', 3500),
  )

  const modelNames = models.map(m => m.name || m)
  const totalDisk = models.reduce((sum, m) => sum + (m.size_gb || 0), 0)
  const computerUseDefaultsOff = new Set([
    'computer_access_enabled', 'computer_use_enabled', 'computer_allow_shell',
  ])
  const configuredApps = Array.isArray(config.computer_use_allow_apps)
    ? config.computer_use_allow_apps
    : (computerUse?.allowlist?.configured || [])

  return (
    <div className="w-full px-6 lg:px-8 py-6 page-enter overflow-y-auto h-full">
      <div className="flex items-center gap-2 mb-6">
        <Settings size={20} className="text-[#D97757]" />
        <h1 className="text-lg font-semibold text-[#F0EEE9]">Admin Settings</h1>
      </div>

      {/* 16GB Hardware info banner */}
      <div className="bg-[#D97757]/8 border border-[#D97757]/20 rounded-xl p-4 mb-4">
        <div className="flex items-center gap-2 mb-2">
          <Zap size={14} className="text-[#D97757]" />
          <span className="text-xs font-semibold text-[#E89B7E]">Optimised for MacBook Air M4 16 GB — Task-Based Routing</span>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-center">
          <div className="bg-[#1F1E1D] rounded-lg p-2">
            <p className="text-xs text-[#D97757] font-semibold">qwen3.5:4b</p>
            <p className="text-[10px] text-[#8F8A80] mt-0.5">Main (multimodal)</p>
            <p className="text-[10px] text-[#8F8A80]">4.0 GB · Normal + vision</p>
          </div>
          <div className="bg-[#1F1E1D] rounded-lg p-2">
            <p className="text-xs text-[#D97757] font-semibold">qwen3.5:9b</p>
            <p className="text-[10px] text-[#8F8A80] mt-0.5">Hard / Deep thinking</p>
            <p className="text-[10px] text-[#8F8A80]">7.6 GB · Exams + dense OCR</p>
          </div>
          <div className="bg-[#1F1E1D] rounded-lg p-2">
            <p className="text-xs text-[#D97757] font-semibold">qwen3-embedding:0.6b</p>
            <p className="text-[10px] text-[#8F8A80] mt-0.5">Embedding</p>
            <p className="text-[10px] text-[#8F8A80]">0.6 GB · Memory/RAG only</p>
          </div>
          <div className="bg-[#1F1E1D] rounded-lg p-2">
            <p className="text-xs text-green-400 font-semibold">Pollinations.ai</p>
            <p className="text-[10px] text-[#8F8A80] mt-0.5">Image Gen</p>
            <p className="text-[10px] text-[#8F8A80]">Free · No CPU Or GPU</p>
          </div>
        </div>
        <p className="text-[10px] text-[#8F8A80] mt-2 text-center">
          Qwen3.5 4B handles normal chat, vision and study; 9B switches in for Deep thinking and exams. Only one text model stays loaded.
        </p>
      </div>

      {/* System health */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <div className="flex items-center justify-between mb-3">
          <div className="flex items-center gap-2">
            <Server size={14} className="text-[#D97757]" />
            <h3 className="text-sm font-medium text-[#F0EEE9]">System Status</h3>
          </div>
          <button onClick={refresh} className="text-[#8F8A80] hover:text-[#8F8A80] transition-colors">
            <RefreshCw size={13} />
          </button>
        </div>
        <div className="space-y-2 mb-3">
          <StatusRow label="Ollama"
            ok={health?.ollama}
            desc={health?.ollama ? 'Running — Metal GPU active' : 'Not running — open Terminal and type: ollama serve'} />
          <StatusRow label="Pollinations.ai"
            ok={health?.pollinations !== false}
            desc="Free image generation — needs internet" />
        </div>
        {/* Installed models */}
        {models.length > 0 && (
          <div className="pt-3 border-t border-[#302E2C]">
            <div className="flex items-center justify-between mb-2">
              <p className="text-[10px] text-[#8F8A80] uppercase tracking-wider">Installed models</p>
              <p className="text-[10px] text-[#8F8A80]">~{totalDisk.toFixed(1)} GB used</p>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {models.map(m => (
                <div key={m.name || m}
                  className="flex items-center gap-1.5 text-[10px] px-2.5 py-1 rounded-full bg-[#302E2C] text-[#8F8A80]">
                  <span className="w-1.5 h-1.5 rounded-full bg-green-400 flex-shrink-0" />
                  {m.name || m}
                  {m.size_gb ? <span className="text-[#8F8A80]">{m.size_gb}GB</span> : null}
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Provider keys — UI-entered credentials, applied live */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <div className="flex items-center gap-2 mb-2">
          <KeyRound size={14} className="text-[#D97757]" />
          <h3 className="text-sm font-medium text-[#F0EEE9]">AI Provider Keys</h3>
          <span className="text-[10px] text-[#8F8A80] ml-auto">paste · save · live — no restart</span>
        </div>
        <p className="text-[10px] text-[#8F8A80] mb-3">
          Keys apply immediately and are stored per-instance with 0600 file perms. A saved key
          overrides .env; removing it restores the .env value after restart. Only the last 4
          characters are ever shown or logged.
        </p>
        <div className="space-y-2">
          {KEY_ROWS.map(row => {
            const { field, label, hint } = row
            const st = (keyState?.keys || {})[field] || {}
            const source = st.stored ? '' : ' (.env)'
            return (
              <div key={field} className="flex items-center gap-2">
                <div className="w-40 flex-shrink-0">
                  <p className="text-xs text-[#A8A196]">{label}</p>
                  <p className="text-[10px] text-[#8F8A80] font-mono">
                    {st.set ? `••••${st.tail || ''}${source}` : 'not set'}
                  </p>
                </div>
                <input
                  type="password"
                  aria-label={`${label} API key`}
                  autoComplete="off"
                  value={keyDraft[field] || ''}
                  onChange={e => setKeyDraft(d => ({ ...d, [field]: e.target.value }))}
                  onKeyDown={e => { if (e.key === 'Enter' && keyDraft[field]) maybeSaveKey(row, keyDraft[field]) }}
                  placeholder={st.set ? 'replace key' : 'paste key'}
                  className="flex-1 min-w-0 bg-[#1F1E1D] border border-[#302E2C] rounded-lg px-3 py-1.5 text-xs text-[#84807A] font-mono outline-none focus:border-[#D97757]/40 placeholder-[#45423C]"
                />
                <button
                  onClick={() => maybeSaveKey(row, keyDraft[field] || '')}
                  disabled={!keyDraft[field] || keySaving === field}
                  className="text-[10px] px-2.5 py-1 rounded-md bg-[#D97757]/20 text-[#b9a5ff] hover:bg-[#D97757]/30 disabled:opacity-40 disabled:cursor-not-allowed flex-shrink-0"
                >
                  {keySaving === field ? '…' : 'Save'}
                </button>
                {st.stored ? (
                  <button
                    onClick={() => saveKey(field, '')}
                    title="Remove stored key (.env value returns after restart)"
                    className="text-[#8F8A80] hover:text-[#ff6b6b] flex-shrink-0 p-1"
                  >
                    <Trash2 size={12} />
                  </button>
                ) : null}
                <span className="text-[10px] text-[#84807A] w-56 flex-shrink-0 hidden md:block">{hint}</span>
              </div>
            )
          })}
          <div className="pt-2 mt-2 border-t border-[#302E2C]">
            <ToggleRow
              label="Cloud consent"
              desc="Explicit consent that student messages go to the chosen cloud provider — required alongside a key for any cloud model to respond (same as ARIA_CLOUD_CONSENT=1). Cloud stays off until this is on."
              value={!!keyState?.cloud_consent}
              onChange={v => saveKey('aria_cloud_consent', v)}
            />
          </div>
        </div>
      </div>

      {/* Model selection — task-based routing */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <div className="flex items-center gap-2 mb-4">
          <Cpu size={14} className="text-[#D97757]" />
          <h3 className="text-sm font-medium text-[#F0EEE9]">AI Models — Task-Based Routing</h3>
          <span className="text-[10px] text-[#8F8A80] ml-auto">4B normal · 9B hard</span>
        </div>
        <div className="space-y-4">
          <ModelPicker
            label="Main Model"
            desc="Normal chat, tutoring, vision, flashcards and worksheets — fast 4B"
            value={config.model || config.reasoning_model || 'qwen3.5:4b'}
            installed={modelNames}
            recommended={RECOMMENDED.filter(m => m.role === 'main')}
            onChange={v => setConfig(c => ({ ...c, model: v, reasoning_model: v, coding_model: v, pptx_model: v }))}
          />
          <ModelPicker
            label="Hard Model (Deep thinking)"
            desc="Used for Deep thinking, quizzes, exam-level study and dense worksheet/OCR work; unloaded when normal chat resumes"
            value={config.hard_model || 'qwen3.5:9b'}
            installed={modelNames}
            recommended={RECOMMENDED.filter(m => m.role === 'hard' || m.role === 'main')}
            onChange={v => setConfig(c => ({ ...c, hard_model: v }))}
          />
          <ModelPicker
            label="Fallback Model (offline safety net)"
            desc="Used automatically when the active model fails — keep a local model here and chat never dies"
            value={config.fallback_model || config.hard_model || config.model || 'qwen3.5:9b'}
            installed={modelNames}
            recommended={RECOMMENDED.filter(m => m.role === 'main' || m.role === 'hard')}
            onChange={v => setConfig(c => ({ ...c, fallback_model: v }))}
          />
          <ModelPicker
            label="Embedding Model"
            desc="ONLY for memory/RAG retrieval — tiny, never used for chat"
            value={config.embedding_model || 'qwen3-embedding:0.6b'}
            installed={modelNames}
            recommended={RECOMMENDED.filter(m => m.role === 'embedding')}
            onChange={v => setConfig(c => ({ ...c, embedding_model: v }))}
          />
          <details className="pt-2">
            <summary className="text-xs text-[#8F8A80] cursor-pointer hover:text-[#8F8A80]">Advanced — legacy model overrides (optional)</summary>
            <div className="space-y-4 mt-3">
              <ModelPicker
                label="Vision Model (optional override)"
                desc="Qwen3.5 4B reads ordinary images; hard mode swaps to the 9B automatically. Override only for a specialist model"
                value={config.vision_model || config.model || 'qwen3.5:4b'}
                installed={modelNames}
                recommended={RECOMMENDED.filter(m => m.role === 'main' || m.role === 'hard')}
                onChange={v => setConfig(c => ({ ...c, vision_model: v }))}
              />
              <ModelPicker
                label="Coding Model (optional specialist)"
                desc="Handles coding-intent messages (code/debug/build) — the configured Fallback covers any failures. Leave same as Main for single-model setup"
                value={config.coding_model || config.model || ''}
                installed={modelNames}
                recommended={[]}
                onChange={v => setConfig(c => ({ ...c, coding_model: v }))}
              />
              <ModelPicker
                label="Organizer Model (optional)"
                desc="File organizer — leave blank to use Main model"
                value={config.organizer_model || ''}
                installed={modelNames}
                recommended={RECOMMENDED.filter(m => m.role === 'main')}
                onChange={v => setConfig(c => ({ ...c, organizer_model: v }))}
              />
            </div>
          </details>
        </div>
        <p className="text-[10px] text-[#8F8A80] mt-3">ARIA swaps between the Main and Hard models per task and keeps only one loaded at a time. Legacy models still work if installed. The Fallback Model is your safety net and stays as you set it.</p>
      </div>

      {/* Accessibility */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <div className="flex items-center gap-2 mb-1">
          <Settings size={14} className="text-[#D97757]" />
          <h3 className="text-sm font-medium text-[#F0EEE9]">Display &amp; Accessibility</h3>
        </div>
        <p className="text-[10px] text-[#8F8A80] mb-3">
          Adjust text size and contrast to make ARIA easier to read. Settings save automatically.
        </p>
        <div className="space-y-3">
          <div>
            <p className="text-xs text-[#8F8A80] mb-1">Text size</p>
            <div className="flex gap-2">
              {[['sm', 'Small'], ['md', 'Medium'], ['lg', 'Large']].map(([val, label]) => (
                <button key={val}
                  onClick={() => setUiPrefs({ fontSize: val })}
                  className={`flex-1 py-2 rounded-lg text-xs transition-colors ${
                    uiPrefs.fontSize === val
                      ? 'bg-[#D97757] text-white'
                      : 'bg-[#302E2C] border border-aria-border text-[#84807A] hover:text-[#A8A196]'
                  }`}>
                  {label}
                </button>
              ))}
            </div>
          </div>
          <button
            onClick={() => setUiPrefs({ contrast: !uiPrefs.contrast })}
            className={`w-full py-2 rounded-lg text-xs transition-colors ${
              uiPrefs.contrast
                ? 'bg-[#D97757] text-white'
                : 'bg-[#302E2C] border border-aria-border text-[#84807A] hover:text-[#A8A196]'
            }`}>
            {uiPrefs.contrast ? '✓ High contrast: ON' : 'High contrast: OFF'}
          </button>
        </div>
      </div>

      {/* Image generation */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <div className="flex items-center gap-2 mb-4">
          <HardDrive size={14} className="text-[#D97757]" />
          <h3 className="text-sm font-medium text-[#F0EEE9]">Image Generation</h3>
        </div>
        <div className="bg-green-500/8 border border-green-500/20 rounded-lg p-3">
          <p className="text-xs text-green-400 font-medium mb-1">✅ Pollinations.ai (recommended for M4)</p>
          <p className="text-[10px] text-[#8F8A80]">
            Free · No GPU needed · No disk space · No install · Uses internet
          </p>
        </div>
      </div>

      {/* Memory — the #1 crash cause on 16 GB Macs */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <div className="flex items-center gap-2 mb-1">
          <Cpu size={14} className="text-[#D97757]" />
          <h3 className="text-sm font-medium text-[#F0EEE9]">Memory</h3>
          <button onClick={refreshMemory} aria-label="Refresh memory status"
            className="ml-auto p-1.5 rounded-full text-[#8F8A80] hover:text-[#A8A196] hover:bg-[#302E2C] transition-colors">
            <RefreshCw size={13} />
          </button>
        </div>
        <p className="text-[10px] text-[#8F8A80] mb-3">
          {memory ? memory.message : 'Checking RAM pressure…'}
          {memory && memory.swap_percent != null && ` · swap ${memory.swap_percent}%`}
        </p>
        <button onClick={freeRam} disabled={unloading}
          className="w-full py-2 rounded-lg bg-[#302E2C] border border-aria-border text-xs text-[#F0EEE9] hover:border-[#D97757]/50 transition-colors disabled:opacity-60">
          {unloading ? 'Unloading…' : 'Unload AI models (~8 GB)'}
        </button>
        <p className="text-[10px] text-[#8F8A80] mt-2">
          Models reload automatically on next use. Biggest RAM savers: fewer Chrome tabs,
          quit Slack/heavy apps while studying.
        </p>
      </div>

      {/* AI usage ledger — server-side accounting (last 30 days) */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <div className="flex items-center gap-2 mb-1">
          <BarChart3 size={14} className="text-[#D97757]" />
          <h3 className="text-sm font-medium text-[#F0EEE9]">AI Usage</h3>
          <span className="text-[10px] text-[#8F8A80] ml-auto">last 30 days</span>
        </div>
        {usage ? (
          <>
            <div className="grid grid-cols-3 gap-2 mb-2">
              <div className="bg-[#1F1E1D] border border-aria-border rounded-lg p-2 text-center">
                <div className="text-sm font-semibold text-[#F0EEE9]">{usage.totals?.requests ?? 0}</div>
                <div className="text-[10px] text-[#8F8A80]">Requests</div>
              </div>
              <div className="bg-[#1F1E1D] border border-aria-border rounded-lg p-2 text-center">
                <div className="text-sm font-semibold text-[#F0EEE9]">
                  {((usage.totals?.prompt_tokens ?? 0) + (usage.totals?.completion_tokens ?? 0)).toLocaleString()}
                </div>
                <div className="text-[10px] text-[#8F8A80]">Tokens</div>
              </div>
              <div className="bg-[#1F1E1D] border border-aria-border rounded-lg p-2 text-center">
                <div className="text-sm font-semibold text-[#F0EEE9]">
                  {usage.totals?.estimated_cost_usd > 0 ? `$${usage.totals.estimated_cost_usd.toFixed(2)}` : '$0'}
                </div>
                <div className="text-[10px] text-[#8F8A80]">Est. cost</div>
              </div>
            </div>
            <p className="text-[10px] text-[#8F8A80]">
              Token counts are reported by the model server (exact). Costs are estimates from
              config — local Ollama inference is free. Failures:{' '}
              {usage.totals?.failures ?? 0}
            </p>
          </>
        ) : (
          <p className="text-[10px] text-[#8F8A80]">No usage recorded yet — it fills in as ARIA answers.</p>
        )}
      </div>

      {/* Performance — real-device Web Vitals ring buffer */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <div className="flex items-center gap-2 mb-1">
          <Zap size={14} className="text-[#D97757]" />
          <h3 className="text-sm font-medium text-[#F0EEE9]">Performance</h3>
          <button onClick={() => { clearWebVitals(); setVitals([]) }} aria-label="Clear performance data"
            className="ml-auto p-1.5 rounded-full text-[#8F8A80] hover:text-[#A8A196] hover:bg-[#302E2C] transition-colors">
            <Trash2 size={13} />
          </button>
        </div>
        {vitals.length === 0 ? (
          <p className="text-[10px] text-[#8F8A80]">No measurements yet — browse the app and they appear here (LCP/INP/CLS).</p>
        ) : (
          <div className="space-y-1">
            {vitals.slice(-8).reverse().map((v, i) => (
              <div key={`${v.ts}-${i}`} className="flex items-center gap-2 text-[11px]">
                <span className="font-mono text-[#8F8A80] w-10">{v.name}</span>
                <span className="text-[#F0EEE9]">{v.value}{v.name === 'CLS' ? '' : 'ms'}</span>
                <span className={`ml-auto px-1.5 py-0.5 rounded text-[10px] ${
                  v.rating === 'good' ? 'bg-green-500/10 text-green-400'
                  : v.rating === 'needs-improvement' ? 'bg-amber-500/10 text-amber-400'
                  : 'bg-red-500/10 text-red-400'}`}>
                  {v.rating}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Remote access — server password for LAN/shared hosting */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <div className="flex items-center gap-2 mb-1">
          <Server size={14} className="text-[#D97757]" />
          <h3 className="text-sm font-medium text-[#F0EEE9]">Remote Access</h3>
        </div>
        <p className="text-[10px] text-[#8F8A80] mb-3">
          Only needed when the backend sets <code className="font-mono">ARIA_API_TOKEN</code> and
          you connect over the network (not localhost). Stored in this browser only.
        </p>
            <label htmlFor="aria-server-password" className="text-xs text-[#8F8A80] mb-1.5 block">Server password</label>
        <div className="flex gap-2">
          <input
            type="password"
            value={apiToken}
            onChange={e => setApiToken(e.target.value)}
            onFocus={() => { if (apiToken === '••••••••') setApiToken('') }}
            placeholder={hasToken ? '•••••••• (saved)' : 'Paste server password'}
            aria-label="Server password"
            id="aria-server-password"
            className="flex-1 bg-[#1F1E1D] border border-aria-border rounded-lg px-3 py-2 text-sm text-[#F0EEE9] outline-none focus:border-[#D97757]/50" />
          <button onClick={saveApiToken}
            className="px-4 py-2 rounded-lg bg-[#D97757] hover:bg-[#C15F3C] text-white text-xs font-medium transition-colors">
            Save
          </button>
          {hasToken && (
            <button onClick={clearApiToken} aria-label="Remove saved server password"
              className="px-3 py-2 rounded-lg bg-[#302E2C] border border-aria-border text-[#84807A] hover:text-[#A8A196] transition-colors">
              <Trash2 size={14} />
            </button>
          )}
        </div>
      </div>

      {/* Student settings — grade is the source of truth for grade-locking */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <h3 className="text-sm font-medium text-[#F0EEE9] mb-1">Student</h3>
        <p className="text-[10px] text-[#8F8A80] mb-4">
          🔒 ARIA is locked to this grade — chat, quizzes, worksheets and visuals are all built
          for it only. To see younger or older content, change the grade here first.
        </p>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label htmlFor="aria-student-name" className="text-xs text-[#8F8A80] mb-1.5 block">Name</label>
            <input id="aria-student-name" value={config.student_name || ''}
              onChange={e => setConfig(c => ({ ...c, student_name: e.target.value }))}
              className="w-full bg-[#1F1E1D] border border-aria-border rounded-lg px-3 py-2 text-sm text-[#F0EEE9] outline-none focus:border-[#D97757]/50" />
          </div>
          <div>
            <label htmlFor="aria-student-grade" className="text-xs text-[#8F8A80] mb-1.5 block">Grade</label>
            <select
              id="aria-student-grade"
              value={config.student_grade || 'Year 7'}
              onChange={e => {
                const year = parseInt(String(e.target.value).replace(/\D/g, ''), 10) || 7
                setConfig(c => ({ ...c, student_grade: `Year ${year}`, student_age: year + 6 }))
              }}
              className="w-full bg-[#1F1E1D] border border-aria-border rounded-lg px-3 py-2 text-sm text-[#F0EEE9] outline-none focus:border-[#D97757]/50">
              {Array.from({ length: 12 }, (_, i) => i + 1).map(y => (
                <option key={y} value={`Year ${y}`}>Year {y}</option>
              ))}
            </select>
          </div>
        </div>
        <p className="text-[10px] text-[#8F8A80] mt-2">
          Age auto-syncs to grade (Year {parseInt(String(config.student_grade || 'Year 7').replace(/\D/g, ''), 10) || 7} ≈ age {(parseInt(String(config.student_grade || 'Year 7').replace(/\D/g, ''), 10) || 7) + 6}).
          Changing grade re-customises all of ARIA — save below to apply.
        </p>
        {/* Country + language for the signed-in account (saves on change,
            no Save button needed) */}
        <div className="mt-4">
          <CountryLanguageFields mode="own" />
        </div>
      </div>

      {/* Feature toggles */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <h3 className="text-sm font-medium text-[#F0EEE9] mb-3">Features</h3>
        <div className="space-y-3">
          {[
            ['web_search_enabled', 'Web Search',     'Search the web for current info (needs internet)'],
            ['voice_enabled',      'Voice Input',    'Microphone speech-to-text'],
            ['memory_enabled',     'Memory',         'Remember past conversations (uses ~50MB disk)'],
            ['image_gen_enabled',  'Image Generation','Generate images via Pollinations.ai (needs internet)'],
            ['computer_access_enabled', 'Computer Access', 'Let ARIA open files, folders and read browser tabs on this Mac — grants expire, students never get it'],
            ['computer_use_enabled',    'Computer Use (pointer & keyboard)', 'Operator switch for clicks and typing — still requires a separate expiring session grant and an app allowlist'],
            ['computer_allow_shell',    'Shell Commands (ARIA)', 'Allow ARIA to run allowlisted shell commands — separate session grant required'],
          ].map(([key, label, desc]) => (
            <ToggleRow key={key}
              label={label} desc={desc}
              value={computerUseDefaultsOff.has(key) ? config[key] === true : config[key] !== false}
              onChange={v => setConfig(c => ({ ...c, [key]: v }))} />
          ))}
        </div>
      </div>

      {/* Computer use — two gates, app allowlist, OS permissions, panic */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <div className="flex items-center gap-2 mb-1">
          <MousePointer2 size={14} className="text-[#D97757]" />
          <h3 className="text-sm font-medium text-[#F0EEE9]">Computer Use</h3>
          <span className={`ml-auto rounded-full px-2 py-0.5 text-[10px] ${
            computerUse?.grant_active
              ? 'bg-green-500/10 text-green-400'
              : 'bg-[#302E2C] text-[#8F8A80]'
          }`}>
            {computerUse?.grant_active ? 'session active' : 'no session'}
          </span>
        </div>
        <p className="text-[10px] text-[#8F8A80] mb-3">
          Pointer and keyboard control needs both the operator switch and a separate
          expiring session grant. Every action is checked against the app allowlist and
          written to the local audit log. Students never get this.
        </p>

        {computerUse ? (
          <>
            <div className="grid grid-cols-2 gap-2 mb-3">
              <PermissionRow label="PyObjC available" value={computerUse.available} />
              <PermissionRow label="Accessibility" value={computerUse.permissions?.accessibility} />
              <PermissionRow label="Screen Recording" value={computerUse.permissions?.screen_recording} />
              <div className="rounded-lg bg-[#1F1E1D] px-2.5 py-2">
                <p className="text-[10px] text-[#8F8A80]">Frontmost app</p>
                <p className="mt-0.5 truncate text-[11px] text-[#A8A196]" title={computerUse.frontmost?.bundle_id || ''}>
                  {computerUse.frontmost?.name || 'Unknown'}
                </p>
              </div>
            </div>

            {computerUse.disabled_by_env ? (
              <p className="mb-3 flex items-start gap-1.5 text-[10px] text-amber-400">
                <AlertTriangle size={12} className="mt-0.5 shrink-0" />
                Computer use is disabled by an environment flag; the Admin switch cannot override it.
              </p>
            ) : null}
            {!computerUse.available ? (
              <p className="mb-3 flex items-start gap-1.5 text-[10px] text-amber-400">
                <AlertTriangle size={12} className="mt-0.5 shrink-0" />
                PyObjC is not installed. Install the computer-use extra before enabling this.
              </p>
            ) : null}
            {computerUse.permissions?.accessibility !== true || computerUse.permissions?.screen_recording !== true ? (
              <p className="mb-3 text-[10px] leading-relaxed text-[#8F8A80]">
                Grant permissions to the Study Buddy app in System Settings → Privacy &amp; Security.
                Accessibility is required for clicks/typing; Screen Recording is only needed for screenshots.
                {' '}<a className="text-[#D97757] hover:underline" href="x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility" target="_blank" rel="noreferrer">Open Accessibility</a>
                {' · '}<a className="text-[#D97757] hover:underline" href="x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture" target="_blank" rel="noreferrer">Open Screen Recording</a>
              </p>
            ) : null}

            <label htmlFor="aria-computer-use-apps" className="mb-1 block text-[10px] text-[#8F8A80]">
              Allowed apps — one bundle ID or app name per line
            </label>
            <textarea
              id="aria-computer-use-apps"
              rows={3}
              spellCheck={false}
              value={configuredApps.join('\n')}
              onChange={e => setConfig(c => ({
                ...c,
                computer_use_allow_apps: e.target.value
                  .split(/[\n,]+/)
                  .map(item => item.trim())
                  .filter(Boolean),
              }))}
              placeholder={'com.apple.Safari\ncom.apple.Notes'}
              className="w-full resize-y rounded-lg border border-aria-border bg-[#1F1E1D] px-3 py-2 font-mono text-[11px] text-[#F0EEE9] outline-none placeholder:text-[#8F8A80]/60 focus:border-[#D97757]/50"
            />
            <p className="mt-1 text-[10px] text-[#8F8A80]">
              Empty means deny everything. Login window and SecurityAgent are always blocked.
              Terminal/iTerm are high-risk even when listed. Save settings to apply.
            </p>
            {computerUse.allowlist?.unresolved?.length ? (
              <p className="mt-1 break-words text-[10px] text-amber-400">
                Unresolved: {computerUse.allowlist.unresolved.join(', ')}
              </p>
            ) : null}

            <div className="mt-3 flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={refreshComputerUse}
                className="inline-flex items-center gap-1.5 rounded-lg border border-aria-border px-3 py-1.5 text-[10px] text-[#A8A196] hover:bg-[#302E2C]"
              >
                <RefreshCw size={11} /> Refresh status
              </button>
              <button
                type="button"
                onClick={revokeComputerUse}
                disabled={computerUseBusy}
                className="inline-flex items-center gap-1.5 rounded-lg border border-red-500/20 bg-red-500/8 px-3 py-1.5 text-[10px] text-red-400 hover:bg-red-500/15 disabled:opacity-50"
              >
                <AlertTriangle size={11} />
                {computerUseBusy ? 'Revoking…' : 'Revoke session now'}
              </button>
              <span className="text-[10px] text-[#8F8A80]">
                {computerUse.rate_limit?.used || 0}/{computerUse.rate_limit?.limit || 0} actions in window
              </span>
            </div>
          </>
        ) : (
          <p className="text-[10px] text-[#8F8A80]">Loading computer-use status…</p>
        )}
      </div>

      {/* Memory management */}
      <div className="bg-[#1A1918] border border-aria-border rounded-xl p-4 mb-4">
        <h3 className="text-sm font-medium text-[#F0EEE9] mb-2">Memory</h3>
        <p className="text-xs text-[#8F8A80] mb-3">
          Conversations and study progress are saved to <code className="text-[#8F8A80]">~/.aria_data/</code>
        </p>
        <button onClick={handleClearMemory} disabled={clearing}
          className="flex items-center gap-2 px-4 py-2 rounded-xl bg-red-500/8 border border-red-500/15 text-red-400 hover:bg-red-500/15 text-xs transition-colors disabled:opacity-50">
          <Trash2 size={13} />
          {clearing ? 'Clearing...' : 'Clear All Memory & Profiles'}
        </button>
      </div>

      {/* Save */}
      <button onClick={save} disabled={saving}
        className="w-full flex items-center justify-center gap-2 py-3 rounded-xl bg-[#D97757] hover:bg-[#C15F3C] text-white text-sm font-medium disabled:opacity-60 transition-colors">
        {saved ? <><Check size={14} /> Saved!</> : saving ? 'Saving...' : 'Save Settings'}
      </button>

      {/* Step-up modal — re-verify password when the 15-min window expired */}
      {stepUp ? (
        <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center px-4" role="dialog" aria-modal="true" aria-label="Confirm admin change">
          <form
            onSubmit={e => { e.preventDefault(); confirmStepUp() }}
            className="bg-[#1A1918] border border-[#3B3835] rounded-2xl p-5 w-full max-w-sm"
          >
            <div className="flex items-center gap-2 mb-3">
              <Lock size={16} className="text-[#D97757]" />
              <h2 className="text-sm font-semibold text-[#F0EEE9]">Confirm it&apos;s you</h2>
            </div>
            <p className="text-[11px] text-[#9C968A] mb-3">
              <span className="text-[#F0EEE9]">{stepUp.label}</span> is a protected admin change
              (audit-logged with your name on it). This box wants your <span className="text-[#F0EEE9]">ARIA login
              password</span> — the one you sign into ARIA with, <em>not</em> an API key. Re-enter it to
              unlock admin actions for 15 minutes.
            </p>
            <input
              ref={stepUpPwRef}
              type="password"
              autoComplete="current-password"
              value={stepUpPw}
              onChange={e => setStepUpPw(e.target.value)}
              aria-label="Admin password"
              className="w-full bg-[#1F1E1D] border border-[#302E2C] rounded-lg px-3 py-2 text-xs text-[#F0EEE9] outline-none focus:border-[#D97757]/40 mb-2"
            />
            {stepUpError ? <p className="text-[10px] text-[#ff6b6b] mb-2">{stepUpError}</p> : null}
            <div className="flex justify-end gap-2 mt-1">
              <button type="button" onClick={dismissStepUp}
                className="text-[10px] px-3 py-1.5 rounded-md text-[#8F8A80] hover:text-[#A8A196]">
                Cancel
              </button>
              <button type="submit" disabled={stepUpBusy || !stepUpPw}
                className="text-[10px] px-3 py-1.5 rounded-md bg-[#D97757] text-white hover:bg-[#C15F3C] disabled:opacity-40 disabled:cursor-not-allowed">
                {stepUpBusy ? 'Unlocking…' : 'Unlock & retry'}
              </button>
            </div>
          </form>
        </div>
      ) : null}
    </div>
  )
}

function PermissionRow({ label, value }) {
  const unknown = value === null || value === undefined
  const ok = value === true
  return (
    <div className="flex items-center gap-2 rounded-lg bg-[#1F1E1D] px-2.5 py-2">
      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${
        unknown ? 'bg-amber-400' : ok ? 'bg-green-400' : 'bg-red-400'
      }`} />
      <div className="min-w-0">
        <p className="text-[10px] text-[#8F8A80]">{label}</p>
        <p className={`truncate text-[11px] ${
          unknown ? 'text-amber-400' : ok ? 'text-green-400' : 'text-red-400'
        }`}>
          {unknown ? 'Unknown' : ok ? 'Ready' : 'Not granted'}
        </p>
      </div>
    </div>
  )
}

function StatusRow({ label, ok, desc }) {
  return (
    <div className="flex items-center gap-2.5">
      <div className={`w-2 h-2 rounded-full flex-shrink-0 ${ok ? 'bg-green-400' : 'bg-red-400 animate-pulse'}`} />
      <span className="text-xs text-[#A8A196] w-32 flex-shrink-0">{label}</span>
      <span className="text-xs text-[#8F8A80]">{desc}</span>
    </div>
  )
}

function ModelPicker({ label, desc, value, installed, recommended, onChange }) {
  return (
    <div>
      <label className="text-xs text-[#8F8A80] font-medium block mb-0.5">{label}</label>
      <p className="text-[10px] text-[#8F8A80] mb-2">{desc}</p>
      <div className="space-y-1.5 mb-2">
        {recommended.map(m => (
          <button key={m.name} onClick={() => onChange(m.name)}
            className={`w-full flex items-center gap-2 px-3 py-2 rounded-lg text-xs text-left transition-colors border ${
              value === m.name
                ? 'border-[#D97757]/50 bg-[#D97757]/8 text-[#E89B7E]'
                : 'border-[#302E2C] bg-[#1F1E1D] text-[#8F8A80] hover:border-aria-border hover:text-[#A8A196]'
            }`}>
            <div className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${installed.some(i => i.includes(m.name.split(':')[0])) ? 'bg-green-400' : 'bg-[#45423C]'}`} />
            <span className="font-mono flex-1">{m.name}</span>
            <span className="text-[10px] opacity-60">{m.disk} disk · {m.ram} RAM</span>
            <span className="text-[10px] opacity-50">{m.note}</span>
          </button>
        ))}
      </div>
      {/* Manual input for other models */}
      <input value={value} onChange={e => onChange(e.target.value)}
        placeholder="or type any model name"
        className="w-full bg-[#1F1E1D] border border-[#302E2C] rounded-lg px-3 py-1.5 text-xs text-[#84807A] font-mono outline-none focus:border-[#D97757]/40 placeholder-[#45423C]" />
    </div>
  )
}

function ToggleRow({ label, desc, value, onChange }) {
  return (
    <div className="flex items-center justify-between gap-4">
      <div>
        <p className="text-xs text-[#A8A196]">{label}</p>
        <p className="text-[10px] text-[#8F8A80]">{desc}</p>
      </div>
      <button onClick={() => onChange(!value)}
        className={`w-10 h-5 rounded-full transition-colors relative flex-shrink-0 ${value ? 'bg-[#D97757]' : 'bg-[#3B3835]'}`}>
        <div className={`w-3.5 h-3.5 rounded-full bg-white absolute top-0.5 transition-all ${value ? 'left-5' : 'left-0.5'}`} />
      </button>
    </div>
  )
}
