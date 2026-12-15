import { useState, useEffect, useRef } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import { useStore } from '../store'
import { deleteConversation, searchConversations } from '../services/api'
import {
  Plus, Search, Pin,
  Trash2, X, PanelLeft, Pencil, LogOut, ChevronsUpDown, Sun, Moon,
  UserCog, Wallet as WalletIcon, ShieldCheck, LifeBuoy, Bot,
} from 'lucide-react'
import { BrandMark } from './Brand'
import { showToast } from './Toast'
import { logout, clearToken } from '../services/auth'
import { renameConversation } from '../services/api'

const NAV_ITEMS = [
  { to: '/agents', label: 'Agents', icon: Bot },
]

export default function Sidebar({ collapsed: collapsedProp, onToggle, mobileOpen: mobileOpenProp, setMobileOpen: setMobileOpenProp }) {
  const navigate = useNavigate()
  const location = useLocation()
  const { conversations, pinnedChats, newConversation, togglePin, setConversations, authUser, clearAuth, updateConversationTitle } = useStore()
  const [internalCollapsed, setInternalCollapsed] = useState(false)
  const [internalMobileOpen, setInternalMobileOpen] = useState(false)
  const collapsed = collapsedProp !== undefined ? collapsedProp : internalCollapsed
  const mobileOpen = mobileOpenProp !== undefined ? mobileOpenProp : internalMobileOpen
  const setMobileOpen = setMobileOpenProp || setInternalMobileOpen
  const [search, setSearch] = useState('')
  const [searchResults, setSearchResults] = useState(null)
  const [menuOpen, setMenuOpen] = useState(false)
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

  const handleRename = async (id, title) => {
    try {
      const res = await renameConversation(id, title)
      if (res?.title) updateConversationTitle(id, res.title)
    } catch (err) {
      console.warn('Rename conversation failed', err)
      showToast('Could not rename conversation', 'error')
    }
  }

  const handleSignOut = async () => {
    setMenuOpen(false)
    setMobileOpen(false)
    try { await logout() } catch {}
    try { clearToken() } catch {}
    clearAuth()
    navigate('/')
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
        ${mobileOpen ? 'fixed inset-y-0 left-0 z-30 flex md:relative md:inset-auto md:z-auto' : 'hidden md:flex'}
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
                <span className="text-[17px] font-semibold tracking-tight text-aria-text" style={{ fontFamily: "'Copernicus', ui-serif, Georgia, serif" }}>ARIA</span>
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

        {/* Feature nav — one quiet row per destination */}
        <div className="px-2 pb-2">
          {NAV_ITEMS.map(item => {
            const Icon = item.icon
            const active = isActive(item.to)
            return (
              <button
                key={item.to}
                onClick={() => {
                  navigate(item.to)
                  if (window.innerWidth < 768) setMobileOpen(false)
                }}
                aria-current={active ? 'page' : undefined}
                title={collapsed ? item.label : undefined}
                className={`flex items-center gap-3 rounded-xl text-[13px] transition-colors ${
                  collapsed ? 'mx-auto h-10 w-10 justify-center' : 'w-full px-3 py-2'
                } ${
                  active
                    ? 'bg-aria-surface-variant text-aria-text'
                    : 'text-aria-muted hover:bg-aria-surface-variant/70 hover:text-aria-text'
                }`}
              >
                <Icon size={16} className="shrink-0" />
                {!collapsed && <span className="truncate">{item.label}</span>}
              </button>
            )
          })}
        </div>

        {/* Scrollable middle — chats first, studio folded */}
        <div className="flex-1 overflow-y-auto min-h-0">
          {/* Conversations — the core Claude surface */}
          {!collapsed && (
            <div>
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
                    {pinned.map(c => <ConvItem key={c.id} c={c} navigate={navigate} togglePin={togglePin} handleDelete={handleDelete} handleRename={handleRename} pinned />)}
                  </>
                )}
                {recent.length > 0 && (() => {
                  /* Claude groups recents: Today / Yesterday / Last 7 days / Older */
                  const now = new Date(); const t0 = new Date(now); t0.setHours(0, 0, 0, 0)
                  const yst = t0.getTime() - 86400000
                  const d7 = t0.getTime() - 6 * 86400000
                  const d30 = t0.getTime() - 29 * 86400000
                  const groups = { Today: [], Yesterday: [], 'Last 7 days': [], Older: [] }
                  for (const c of recent.slice(0, 30)) {
                    const ts = new Date(c.timestamp || c.last_timestamp || 0).getTime()
                    if (isNaN(ts) || ts < d30) groups.Older.push(c)
                    else if (ts >= t0.getTime()) groups.Today.push(c)
                    else if (ts >= yst) groups.Yesterday.push(c)
                    else if (ts >= d7) groups['Last 7 days'].push(c)
                    else groups.Older.push(c)
                  }
                  return Object.entries(groups).map(([label, items]) => items.length ? (
                    <div key={label}>
                      <p className="text-[11px] font-medium text-aria-muted tracking-wide px-3 mb-1 mt-3">{label}</p>
                      {items.map(c => <ConvItem key={c.id} c={c} navigate={navigate} togglePin={togglePin} handleDelete={handleDelete} handleRename={handleRename} />)}
                    </div>
                  ) : null)
                })()}
                {filtered.length === 0 && conversations.length === 0 && (
                  <p className="text-xs text-aria-muted px-3 py-2">No chats yet</p>
                )}
              </div>
            </div>
          )}

        </div>

        {/* Bottom — Claude hides every account action behind one quiet row */}
        <div className="px-2 py-3 border-t border-aria-border">
          <div className="relative">
            <button
              onClick={() => setMenuOpen(v => !v)}
              aria-expanded={menuOpen}
              aria-label="Account menu"
              className={`flex items-center gap-2.5 w-full px-2 py-2 rounded-xl hover:bg-aria-surface-variant transition-colors ${collapsed ? 'justify-center px-1.5' : ''}`}
              title={collapsed ? 'Account' : undefined}
            >
              <div className="w-7 h-7 rounded-full bg-aria-raised border border-aria-border flex items-center justify-center text-aria-text text-[11px] font-medium shrink-0">
                {(authUser?.display_name || authUser?.username || 'A').charAt(0).toUpperCase()}
              </div>
              {!collapsed && (
                <>
                  <span className="flex-1 min-w-0 text-left">
                    <span className="block text-[13px] text-aria-text truncate leading-tight">{authUser?.username || 'Local user'}</span>
                    <span className="block text-[10px] text-aria-muted leading-tight truncate">{authUser?.role || 'device owner'}</span>
                  </span>
                  <ChevronsUpDown size={13} className="text-aria-muted shrink-0" />
                </>
              )}
            </button>

            {menuOpen && (
              <>
                <div className="fixed inset-0 z-20" onClick={() => setMenuOpen(false)} aria-hidden="true" />
                <div className={`absolute bottom-14 z-30 w-56 rounded-2xl bg-[#262624] border border-[#3B3835] shadow-2xl p-1.5 ${collapsed ? 'left-2' : 'left-0'}`}>
                  {authUser?.auth_mode === 'accounts' && (
                    <ProfileRow icon={<UserCog size={15} />} label="Manage account" onClick={() => { setMenuOpen(false); setMobileOpen(false); navigate('/account') }} />
                  )}
                  {authUser?.auth_mode === 'accounts' && (
                    <ProfileRow icon={<WalletIcon size={15} />} label="Wallet" onClick={() => { setMenuOpen(false); setMobileOpen(false); navigate('/wallet') }} />
                  )}
                  <ProfileRow icon={<LifeBuoy size={15} />} label="Help centre" onClick={() => { setMenuOpen(false); setMobileOpen(false); navigate('/help') }} />
                  {(() => {
                    // The menu re-renders every open — the label/icon are
                    // evaluated fresh, so this cheap DOM read is correct here.
                    const isCream = document.documentElement.dataset.theme === 'cream'
                    return (
                      <ProfileRow
                        icon={isCream ? <Moon size={15} /> : <Sun size={15} />}
                        label={isCream ? 'Dark mode' : 'Cream mode'}
                        onClick={() => {
                          document.documentElement.dataset.theme = !isCream ? 'cream' : ''
                          try {
                            localStorage.setItem('aria_theme', !isCream ? 'cream' : 'dark')
                            const meta = document.querySelector('meta[name="theme-color"]')
                            if (meta) meta.content = !isCream ? '#FAF9F5' : '#1F1E1D'
                          } catch {}
                          setMenuOpen(false); setMobileOpen(false)
                        }}
                      />
                    )
                  })()}
                  {(authUser?.role === 'admin' || authUser?.role === 'superadmin') && (
                    <ProfileRow icon={<ShieldCheck size={15} />} label="Admin console" onClick={() => { setMenuOpen(false); setMobileOpen(false); navigate('/admin') }} />
                  )}
                  {authUser?.auth_mode === 'accounts' && (
                    <>
                      <div className="border-t border-[#3B3835] my-1" />
                      <ProfileRow icon={<LogOut size={15} />} label="Sign out" onClick={handleSignOut} />
                    </>
                  )}
                </div>
              </>
            )}
          </div>
        </div>
      </div>
    </>
  )
}

function ProfileRow({ icon, label, onClick }) {
  return (
    <button
      onClick={onClick}
      className="w-full flex items-center gap-2.5 px-3 py-2.5 rounded-xl hover:bg-[#302E2C] text-[13px] text-aria-text transition-colors text-left"
    >
      <span className="text-aria-muted">{icon}</span>
      {label}
    </button>
  )
}

function ConvItem({ c, navigate, togglePin, handleDelete, handleRename, pinned }) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(c.title)
  const renameInputRef = useRef(null)
  useEffect(() => {
    if (editing) renameInputRef.current?.focus()
  }, [editing])
  const commit = () => {
    setEditing(false)
    const name = draft.trim()
    if (name && name !== c.title) handleRename(c.id, name)
    else setDraft(c.title)
  }
  return (
    <div
      onClick={() => { if (!editing) navigate(`/chat/${c.id}`) }}
      role="button"
      tabIndex={0}
      onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); if (!editing) navigate(`/chat/${c.id}`) } }}
      aria-label={`Open chat ${c.title}`}
      className="group flex items-center gap-2 px-2 py-1.5 rounded-lg hover:bg-aria-surface-variant cursor-pointer focus:outline-none focus:ring-1 focus:ring-aria-accent/50"
    >
      <div className="flex-1 min-w-0">
        {editing ? (
          <input
            ref={renameInputRef}
            aria-label="Chat title"
            value={draft}
            maxLength={60}
            onChange={e => setDraft(e.target.value)}
            onClick={e => e.stopPropagation()}
            onBlur={commit}
            onKeyDown={e => {
              if (e.key === 'Enter') { e.preventDefault(); e.currentTarget.blur() }
              if (e.key === 'Escape') { e.stopPropagation(); setDraft(c.title); setEditing(false) }
            }}
            className="w-full bg-transparent text-[13px] leading-none text-aria-text outline-none border-b border-[#D97757]/60 p-0"
          />
        ) : (
          <span className="text-[13px] leading-none text-aria-text truncate block">{c.title}</span>
        )}
        {c.snippet && !editing && (
          <span className="text-[11px] text-aria-muted truncate block mt-0.5">{c.snippet}</span>
        )}
      </div>
      {editing ? null : (
        <div className="hidden group-hover:flex items-center gap-0.5 shrink-0">
          <button
            onClick={e => { e.stopPropagation(); setDraft(c.title); setEditing(true) }}
            className="p-1.5 rounded-full hover:bg-aria-raised text-aria-muted hover:text-aria-text"
            title="Rename"
            aria-label="Rename chat"
          >
            <Pencil size={12} />
          </button>
          <button
            onClick={e => { e.stopPropagation(); togglePin(c.id) }}
            className={`p-1.5 rounded-full hover:bg-aria-raised ${pinned ? 'text-aria-accent-light' : 'text-aria-muted hover:text-aria-text'}`}
            title={pinned ? 'Unpin' : 'Pin'}
          >
            <Pin size={12} />
          </button>
          <button
            onClick={e => handleDelete(e, c.id)}
            className="p-1.5 rounded-full hover:bg-aria-raised text-aria-muted hover:text-aria-red"
            title="Delete"
          >
            <Trash2 size={12} />
          </button>
        </div>
      )}
    </div>
  )
}
