import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useStore } from '../store'
import { grantComputerAccess } from '../services/api'
import { showToast } from './Toast'
import { BrandMark } from './Brand'

const SCOPE_COPY = {
  computer: {
    title: 'ARIA wants to look at this Mac',
    body: 'Files, folders, running apps and browser tabs — jailed to '
        + 'Desktop, Documents and Downloads, with every action shown in '
        + 'the chat and the tap expiring in a couple of hours.',
    grant: 'Allow for this session',
  },
  computer_shell: {
    title: 'ARIA wants to run a command',
    body: 'Single commands only — no pipes, no network, no sudo, a hard '
        + 'banlist and a 25-second timeout. Everything ARIA runs is shown '
        + 'to you in the chat.',
    grant: 'Allow commands this session',
  },
  computer_use: {
    title: 'ARIA wants to click and type on this Mac',
    body: 'Only apps on the computer-use allowlist, with screen-bounds checks, '
        + 'a text cap, a rate limit and a panic switch. Typed text is never '
        + 'written to the audit log — only its length and a short preview.',
    grant: 'Allow for this session',
  },
}

/**
 * The Claude-style approval card. Raised inline in the chat when ARIA
 * signals it needs a computer-access grant. "Allow" issues the session
 * grant and re-sends the interrupted message; "Not now" just clears it.
 */
export default function PermissionCard({ sendMessage }) {
  const { permissionNeeded, pendingPermissionText, mode } = useStore()
  const [busy, setBusy] = useState(false)
  const navigate = useNavigate()
  if (!permissionNeeded) return null

  const scope = ['computer_shell', 'computer_use'].includes(permissionNeeded.scope)
    ? permissionNeeded.scope
    : 'computer'
  const copy = SCOPE_COPY[scope]
  const need = permissionNeeded.need || 'grant'

  const dismiss = () =>
    useStore.setState({ permissionNeeded: null, pendingPermissionText: '' })

  const allow = async () => {
    if (need === 'enable' || need === 'enable_shell') {
      dismiss()
      navigate('/admin')
      return
    }
    setBusy(true)
    try {
      await grantComputerAccess(scope)
      showToast('Allowed — ARIA may use the Mac for the next 2 hours', 'success', 4500)
      useStore.setState({ permissionNeeded: null })
      const text = pendingPermissionText
      useStore.setState({ pendingPermissionText: '' })
      if (text && sendMessage) await sendMessage({ text, mode })
    } catch (e) {
      showToast(e?.message?.slice(0, 120) || 'Could not save the grant', 'error', 5000)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mx-6 lg:mx-8 mt-3 mb-1 px-4 py-3.5 rounded-2xl bg-[#262624] border border-[#3B3835] shadow-sm max-w-2xl">
      <div className="flex items-start gap-3">
        <div className="w-8 h-8 rounded-full bg-[#302E2C] border border-[#3B3835] flex items-center justify-center shrink-0">
          <BrandMark size={15} />
        </div>
        <div className="min-w-0 flex-1">
          <p className="text-[13px] font-medium text-[#F0EEE9] mb-0.5">{copy.title}</p>
          <p className="text-xs leading-relaxed text-[#9C968A]">
            {need === 'enable' && (
              <>First, switch it on in <strong className="text-[#A8A196]">Admin → Features → Computer Access</strong>. Then tap Allow here.</>
            )}
            {need === 'enable_shell' && (
              <>First, switch on <strong className="text-[#A8A196]">Admin → Features → Shell Commands</strong>. It's off by default for safety.</>
            )}
            {need !== 'enable' && need !== 'enable_shell' && copy.body}
          </p>
          <div className="flex items-center gap-2 mt-3">
            <button
              onClick={allow}
              disabled={busy}
              className="px-4 py-1.5 rounded-full bg-[#D97757] hover:bg-[#C15F3C] text-white text-xs font-medium transition-colors disabled:opacity-50"
            >
              {busy ? 'Allowing…' : need === 'grant' ? copy.grant : 'Open Admin'}
            </button>
            <button
              onClick={dismiss}
              disabled={busy}
              className="px-4 py-1.5 rounded-full bg-transparent hover:bg-[#302E2C] text-[#9C968A] hover:text-aria-text text-xs transition-colors"
            >
              Not now
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
