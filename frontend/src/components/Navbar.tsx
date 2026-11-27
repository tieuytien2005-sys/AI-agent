import React, { useState } from 'react'
import { NavLink } from 'react-router-dom'
import { BookOpenCheck, LogOut, Menu, X } from 'lucide-react'
import Badge from './Badge'
import { useAuthStore } from '../store/authStore'

export const Navbar: React.FC = () => {
  const { user, logout } = useAuthStore()
  const [menuOpen, setMenuOpen] = useState(false)

  if (!user) return null

  const initials = (user.full_name || user.email || 'U')
    .split(' ')
    .filter(Boolean)
    .slice(-2)
    .map((part) => part[0]?.toUpperCase())
    .join('')

  const navLinkClass = ({ isActive }: { isActive: boolean }) =>
    `px-2.5 py-1.5 text-xs font-medium rounded-sm whitespace-nowrap transition-colors border ${isActive
      ? 'bg-brand text-card border-ink shadow-[1px_1px_0_rgb(var(--ink))] font-semibold'
      : 'text-ink-2 border-transparent hover:text-ink hover:bg-sunk/70 hover:border-rule'
    }`

  const navLinks = (
    <>
      <NavLink to="/dashboard" className={navLinkClass} onClick={() => setMenuOpen(false)}>
        Sổ cái tồn kho
      </NavLink>
      <NavLink to="/agent" className={navLinkClass} onClick={() => setMenuOpen(false)}>
        Bàn điều phối Agent
      </NavLink>
      <NavLink to="/requests" className={navLinkClass} onClick={() => setMenuOpen(false)}>
        Phiếu đề xuất
      </NavLink>
      {user.role === 'ADMIN' && (
        <>
          <NavLink to="/import" className={navLinkClass} onClick={() => setMenuOpen(false)}>
            Nạp dữ liệu
          </NavLink>
          <NavLink to="/admin/users" className={navLinkClass} onClick={() => setMenuOpen(false)}>
            Người dùng
          </NavLink>
        </>
      )}
    </>
  )

  return (
    <header className="sticky top-0 z-30 bg-card/95 backdrop-blur-sm border-b-2 border-rule">
      <div className="max-w-7xl mx-auto px-3 sm:px-6 lg:px-8 py-2.5 flex items-center justify-between gap-3">
        <div className="flex items-center gap-4 min-w-0">
          <NavLink
            to="/dashboard"
            className="flex items-center gap-2 group shrink-0"
            onClick={() => setMenuOpen(false)}
          >
            <div className="w-8 h-8 rounded-sm bg-brand text-card border border-ink shadow-[1px_1px_0_rgb(var(--ink))] flex items-center justify-center shrink-0">
              <BookOpenCheck className="w-4 h-4" />
            </div>
            <div className="leading-tight">
              <span className="font-display font-bold text-sm sm:text-base tracking-tight text-ink block whitespace-nowrap">
                AI Procurement
              </span>
              <span className="hidden sm:block text-[10px] font-mono text-ink-3 whitespace-nowrap tracking-wider uppercase">
                Sổ cái M5 &amp; Phiếu đề xuất
              </span>
            </div>
          </NavLink>

          {/* From 1024px (lg) and up show full menu; below 1024px use hamburger */}
          <nav className="hidden lg:flex items-center gap-1" aria-label="Điều hướng chính">
            {navLinks}
          </nav>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <div className="flex items-center gap-2 pr-2 border-r border-rule">
            <div className="w-7 h-7 rounded-sm bg-sunk border border-rule text-ink text-xs font-mono font-semibold flex items-center justify-center shrink-0">
              {initials}
            </div>
            <div className="hidden xl:block text-right leading-tight">
              <div className="text-xs font-semibold text-ink whitespace-nowrap">
                {user.full_name}
              </div>
              <div className="text-[11px] font-mono text-ink-3 whitespace-nowrap">
                {user.email}
              </div>
            </div>
            <span className="hidden sm:inline-flex">
              <Badge variant={user.role.toLowerCase()}>{user.role}</Badge>
            </span>
          </div>

          <button
            type="button"
            onClick={logout}
            className="btn btn-ghost btn-sm px-2.5 hover:text-high hover:border-high/50"
            title="Đăng xuất khỏi hệ thống"
            aria-label="Đăng xuất"
          >
            <LogOut className="w-3.5 h-3.5 shrink-0" />
            <span className="hidden sm:inline">Đăng xuất</span>
          </button>

          <button
            type="button"
            onClick={() => setMenuOpen((v) => !v)}
            aria-label={menuOpen ? 'Đóng menu điều hướng' : 'Mở menu điều hướng'}
            aria-expanded={menuOpen}
            className="lg:hidden btn btn-ghost btn-sm px-2"
          >
            {menuOpen ? <X className="w-4 h-4" /> : <Menu className="w-4 h-4" />}
          </button>
        </div>
      </div>

      {menuOpen && (
        <div className="lg:hidden border-t border-rule bg-card px-4 py-3 space-y-3">
          <div className="flex items-center justify-between gap-2 pb-2 border-b border-rule sm:hidden">
            <div className="min-w-0">
              <div className="text-xs font-semibold text-ink truncate">{user.full_name}</div>
              <div className="text-[11px] font-mono text-ink-3 truncate">{user.email}</div>
            </div>
            <Badge variant={user.role.toLowerCase()}>{user.role}</Badge>
          </div>
          <nav className="flex flex-wrap gap-1.5" aria-label="Menu di động">
            {navLinks}
          </nav>
        </div>
      )}
    </header>
  )
}

export default Navbar
