import { useState, useEffect, useRef } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import { useStore } from '../store'
import { deleteConversation, searchConversations } from '../services/api'
import {
  MessageSquare, Settings, Plus, Search, Pin,
  Trash2, Zap, LayoutDashboard, Wand2, X, Repeat, PanelLeft, Mic, Youtube, Sigma, Brain, Database, GraduationCap,
  Wallet as WalletIcon, UserCog, ShieldCheck, LifeBuoy,
} from 'lucide-react'
import { BrandMark } from './Brand'
import { t, useI18n } from '../i18n'

const NAV = [
  { icon: LayoutDashboard, label: 'Dashboard', path: '/' },
  { icon: MessageSquare, label: 'Chat', path: '/chat' },
  { icon: Mic, label: 'Voice Tutor', path: '/voice' },
  { icon: Wand2, label: 'Create', path: '/create' },
  { icon: Sigma, label: 'Maths Accel', path: '/maths' },
  { icon: Repeat, label: 'Review', path: '/spaced' },
  { icon: GraduationCap, label: 'Syllabus', path: '/syllabus' },
  { icon: Zap, label: 'Cheat Sheets', path: '/cheatsheets' },
  { icon: Youtube, label: 'YouTube', path: '/youtube' },
  { icon: Brain, label: 'Memory', path: '/memory' },
  { icon: Database, label: 'Knowledge Base', path: '/kb' },
]

const BOTTOM_NAV = [
  { icon: Settings, label: 'Settings', path: '/admin' },
]

/** Section 13: bottom nav adapts to the signed-in account. Local mode
 * keeps exactly the old single "Settings" entry; accounts mode gives
 * students Wallet/Account/Help and admins the admin dashboard. */
function bottomNavFor(user) {
  const isLocal = user?.auth_mode !== 'accounts'
  if (isLocal) return BOTTOM_NAV
  const isAdmin = user?.role === 'admin' || user?.role === 'superadmin'
  return [
    ...(isAdmin ? [{ icon: ShieldCheck, label: 'Admin', path: '/admin' }] : []),
    { icon: WalletIcon, label: 'Wallet', path: '/wallet' },
    { icon: UserCog, label: 'Account', path: '/account' },
    { icon: LifeBuoy, label: 'Help', path: '/help' },
  ]
}

export default function Sidebar({ collapsed: collapsedProp, onToggle, mobileOpen: mobileOpenProp, setMobileOpen: setMobileOpenProp }) {
  const { t } = useI18n() // re-renders when the UI language changes (§14B)
  const navigate = useNavigate()
  const location = useLocation()
  const { conversations, pinnedChats, newConversation, togglePin, setConversations, isStreaming, authUser } = useStore()
  const [internalCollapsed, setInternalCollapsed] = useState(false)
  const [internalMobileOpen, setInternalMobileOpen] = useState(false)
  const collapsed = collapsedProp !== undefined ? collapsedProp : internalCollapsed
  const mobileOpen = mobileOpenProp !== undefined ? mobileOpenProp : internalMobileOpen
  const setMobileOpen = setMobileOpenProp || setInternalMobileOpen
  const [search, setSearch] = useState('')
  const [searchResults, setSearchResults] = useState(null)
  const searchTimer = useRef(null)

  useEffect(() => {
    if (searchTimer.current) clearTimeout(searchTimer.current)
    if (!search.trim()) {
      setSearchResults(null)
      return
    }
    searchTimer.current = setTimeout(async () => {
      try {
        const results = await searchConversations(search)
        setSearchResults(results)
      } catch {
        setSearchResults(null)
      }
    }, 300)
    return () => clearTimeout(searchTimer.current)
  }, [search])

  const titleFiltered = conversations.filter(c =>
    (c.title || '').toLowerCase().includes(search.toLowerCase())
  )
  const filtered = searchResults || titleFiltered
  const pinned = filtered.filter(c => pinnedChats.includes(c.id))
  const recent = filtered.filter(c => !pinnedChats.includes(c.id))

  const handleDelete = async (e, id) => {
    e.stopPropagation()
    if (!window.confirm('Delete this conversation? This cannot be undone.')) return
    try {
      await deleteConversation(id)
      setConversations(conversations.filter(c => c.id !== id))
      showToast('Conversation deleted', 'success', 2000)
    } catch (err) {
      console.warn('Delete conversation failed', err)
      showToast('Could not delete conversation', 'error')
    }
  }

  const handleNew = () => {
    newConversation()
    navigate('/chat')
    if (window.innerWidth < 768) setMobileOpen(false)
  }

  const isActive = (path) => location.pathname === path || location.pathname.startsWith(path + '/')

  // Gemini collapsed width 68px, open 280px
  const widthClass = collapsed ? 'w-[68px]' : 'w-[280px]'

  return (
    <>
      {/* Mobile-only scroll backdrop — hamburger button stays keyboard accessible */}
      {mobileOpen && !collapsed && (
        <div onClick={() => setMobileOpen(false)} aria-hidden="true" className="fixed inset-0 bg-black/50 z-20 md:hidden" />
      )}
      {/* Mobile floating hamburger is now in header, keep overlay only */}
      <div className={`flex flex-col bg-aria-surface md:bg-aria-surface border-r border-aria-border transition-all duration-200 shrink-0
        ${mobileOpen ? 'fixed inset-y-0 left-0 z-30 flex' : 'hidden md:flex'}
        ${widthClass} ${!mobileOpen && collapsed ? 'hidden md:flex' : ''}`}>
        {/* Header — brand lockup left, collapse toggle right */}
        <div className="flex items-center justify-between h-[64px] px-3 shrink-0">
          {!collapsed ? (
            <>
              <button onClick={() => setMobileOpen(false)} className="md:hidden p-2 rounded-full hover:bg-aria-surface-variant text-aria-text">
                <X size={20} />
              </button>
              <div className="hidden md:flex items-center gap-2.5">
                <BrandMark size={26} />
                <span className="text-[17px] font-semibold tracking-tight text-aria-text" style={{ fontFamily: "'Google Sans', Inter, sans-serif" }}>ARIA</span>
              </div>
              <button
                onClick={() => (onToggle ? onToggle() : setInternalCollapsed(v => !v))}
                aria-label="Collapse sidebar"
                className="hidden md:flex p-2 rounded-full hover:bg-aria-surface-variant text-aria-muted hover:text-aria-text transition-colors ml-auto"
              >
                <PanelLeft size={18} />
              </button>
            </>
          ) : (
            <button
              onClick={() => (onToggle ? onToggle() : setInternalCollapsed(v => !v))}
              aria-label="Expand sidebar"
              className="hidden md:flex p-2 mx-auto rounded-full hover:bg-aria-surface-variant text-aria-muted hover:text-aria-text transition-colors"
            >
              <PanelLeft size={18} />
            </button>
          )}
        </div>

        {/* New Chat — Gemini pill */}
        <div className={`px-3 pb-3 ${collapsed ? 'flex flex-col items-center gap-2' : ''}`}>
          {collapsed && <BrandMark size={24} />}
          {!collapsed ? (
            <button
              onClick={handleNew}
              className="flex items-center gap-3 px-4 py-3 rounded-full bg-aria-surface-variant hover:bg-aria-border-strong text-aria-text text-sm font-medium transition-colors shadow-sm w-fit"
            >
              <span className="w-6 h-6 rounded-full bg-aria-surface flex items-center justify-center">
                <Plus size={14} />
              </span>
              New chat
            </button>
          ) : (
            <button
              onClick={handleNew}
              className="w-10 h-10 rounded-full bg-aria-surface-variant hover:bg-aria-border-strong flex items-center justify-center text-aria-text shadow-sm"
              title="New chat"
            >
              <Plus size={16} />
            </button>
          )}
        </div>

        {/* Scrollable middle */}
        <div className="flex-1 overflow-y-auto min-h-0">
          {/* Main Nav — rounded-full like Gemini */}
          <nav className={`px-2 py-1 space-y-0.5 ${collapsed ? 'flex flex-col items-center' : ''}`}>
            {NAV.map(({ icon: Icon, label, path }) => (
              <button
                key={path}
                onClick={() => { setMobileOpen(false); navigate(path) }}
                className={`flex items-center gap-3 px-3 py-2 rounded-full text-sm transition-colors relative w-full ${
                  isActive(path)
                    ? 'bg-aria-accent/15 text-aria-accent-light'
                    : 'text-aria-text hover:bg-aria-surface-variant'
                } ${collapsed ? 'justify-center w-10 h-10 p-0 rounded-full' : ''}`}
                title={collapsed ? label : undefined}
              >
                <Icon size={18} className="shrink-0" />
                {!collapsed && <span className="truncate">{t(label)}</span>}
                {isStreaming && path === '/chat' && !isActive(path) && !collapsed && (
                  <span className="ml-auto w-2 h-2 rounded-full bg-aria-accent animate-pulse" title="Working" />
                )}
              </button>
            ))}
          </nav>

          {/* Hint card — Gemini info style */}
          {!collapsed && (
            <div className="mx-3 mt-3 px-3 py-2.5 rounded-xl bg-aria-surface-variant border border-aria-border">
              <p className="text-[11px] leading-relaxed text-aria-muted">
                Ask anything — quiz, flashcards, mind map, essay feedback, worksheet & more. Just chat.
              </p>
            </div>
          )}

          {/* Conversations */}
          {!collapsed && (
            <div className="mt-4">
              <div className="px-3 mb-2">
                <div className="flex items-center gap-2 bg-aria-surface-variant rounded-full px-3 py-2 border border-transparent focus-within:border-aria-border-strong focus-within:bg-aria-raised transition-colors">
                  <Search size={14} className="text-aria-muted shrink-0" />
                  <input
                    type="text"
                    placeholder="Search"
                    value={search}
                    onChange={e => setSearch(e.target.value)}
                    className="bg-transparent text-sm text-aria-text placeholder-aria-muted flex-1 outline-none min-w-0"
                  />
                </div>
              </div>

              <div className="px-2 space-y-0.5 pb-2">
                {pinned.length > 0 && (
                  <>
                    <p className="text-[11px] font-medium text-aria-muted tracking-wide px-3 mb-1 mt-2">Pinned</p>
                    {pinned.map(c => <ConvItem key={c.id} c={c} navigate={navigate} togglePin={togglePin} handleDelete={handleDelete} pinned />)}
                  </>
                )}
                {recent.length > 0 && (
                  <>
                    <p className="text-[11px] font-medium text-aria-muted tracking-wide px-3 mb-1 mt-3">Recent</p>
                    {recent.slice(0, 20).map(c => <ConvItem key={c.id} c={c} navigate={navigate} togglePin={togglePin} handleDelete={handleDelete} />)}
                  </>
                )}
                {filtered.length === 0 && conversations.length === 0 && (
                  <p className="text-xs text-aria-muted px-3 py-2">No chats yet</p>
                )}
              </div>
            </div>
          )}

        </div>

        {/* Bottom nav */}
        <div className={`px-2 py-3 border-t border-aria-border space-y-0.5 ${collapsed ? 'flex flex-col items-center' : ''}`}>
          {bottomNavFor(authUser).map(({ icon: Icon, label, path }) => (
            <button
              key={path}
              onClick={() => { setMobileOpen(false); navigate(path) }}
              className={`flex items-center gap-3 px-3 py-2 rounded-full text-sm transition-colors w-full ${
                isActive(path) ? 'bg-aria-accent/15 text-aria-accent-light' : 'text-aria-muted hover:text-aria-text hover:bg-aria-surface-variant'
              } ${collapsed ? 'justify-center w-10 h-10 p-0' : ''}`}
              title={collapsed ? label : undefined}
            >
              <Icon size={18} />
              {!collapsed && t(label)}
            </button>
          ))}
          {!collapsed && (
            authUser?.auth_mode === 'accounts' && authUser?.username ? (
              <div className="px-3 pt-3 flex items-center gap-2 text-xs text-aria-muted">
                <div className="w-6 h-6 rounded-full bg-aria-raised flex items-center justify-center text-aria-text text-[10px] truncate">
                  {authUser.display_name?.[0] || authUser.username[0]}
                </div>
                <span className="truncate">{authUser.username} · {authUser.role}</span>
              </div>
            ) : (
              <div className="px-3 pt-3 flex items-center gap-2 text-xs text-aria-muted">
                <div className="w-6 h-6 rounded-full bg-aria-raised flex items-center justify-center text-aria-text text-[10px]">◉</div>
                <span className="truncate">Private · on-device</span>
              </div>
            )
          )}
        </div>
      </div>
    </>
  )
}

function ConvItem({ c, navigate, togglePin, handleDelete, pinned }) {
  return (
    <div
      onClick={() => navigate(`/chat/${c.id}`)}
      role="button"
      tabIndex={0}
      onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); navigate(`/chat/${c.id}`) } }}
      aria-label={`Open chat ${c.title}`}
      className="group flex items-center gap-2 px-2 py-1.5 rounded-lg hover:bg-aria-surface-variant cursor-pointer focus:outline-none focus:ring-1 focus:ring-aria-accent/50"
    >
      <div className="flex-1 min-w-0">
        <span className="text-[13px] leading-none text-aria-text truncate block">{c.title}</span>
        {c.snippet && (
          <span className="text-[11px] text-aria-muted truncate block mt-0.5">{c.snippet}</span>
        )}
      </div>
      <div className="hidden group-hover:flex items-center gap-0.5 shrink-0">
        <button
          onClick={e => { e.stopPropagation(); togglePin(c.id) }}
          className={`p-1.5 rounded-full hover:bg-aria-raised ${pinned ? 'text-aria-accent-light' : 'text-aria-muted hover:text-aria-text'}`}
        >
          <Pin size={12} />
        </button>
        <button
          onClick={e => handleDelete(e, c.id)}
          className="p-1.5 rounded-full hover:bg-aria-raised text-aria-muted hover:text-aria-red"
        >
          <Trash2 size={12} />
        </button>
      </div>
    </div>
  )
}
