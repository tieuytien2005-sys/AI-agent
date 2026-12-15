import React, { useEffect, useRef, useState } from 'react'
import { Link, NavLink, useLocation } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { getBusinessDate } from '../api/system'
import Badge from './Badge'
import { fmtBizDate } from './format'
import { useAuthStore } from '../store/authStore'

export const Sidebar: React.FC = () => {
  const { user, logout } = useAuthStore()
  const location = useLocation()
  const queryClient = useQueryClient()
  const [drawerOpen, setDrawerOpen] = useState(false)
  const menuButtonRef = useRef<HTMLButtonElement | null>(null)
  const firstNavRef = useRef<HTMLAnchorElement | null>(null)
  const wasOpenRef = useRef(false)
  const prevBizDateRef = useRef<string | null>(null)

  const { data: bizCtx } = useQuery({
    queryKey: ['business-date'],
    queryFn: getBusinessDate,
    enabled: Boolean(user),
    refetchInterval: (query) => (query.state.data?.is_demo_db ? 15_000 : 5 * 60_000),
  })

  useEffect(() => {
    const current = bizCtx?.business_date
    if (!current) return
    if (prevBizDateRef.current && prevBizDateRef.current !== current) {
      queryClient.invalidateQueries({ queryKey: ['alerts'] })
      queryClient.invalidateQueries({ queryKey: ['dashboard-store-summary'] })
      queryClient.invalidateQueries({ queryKey: ['dashboard-series'] })
      queryClient.invalidateQueries({ queryKey: ['series-state'] })
      queryClient.invalidateQueries({ queryKey: ['forecasts'] })
      queryClient.invalidateQueries({ queryKey: ['ingest-stores'] })
      toast.success(`Ngày nghiệp vụ chuyển sang ${fmtBizDate(current)}, dữ liệu đã cập nhật`)
    }
    prevBizDateRef.current = current
  }, [bizCtx?.business_date, queryClient])

  useEffect(() => {
    setDrawerOpen(false)
  }, [location.pathname])

  useEffect(() => {
    if (drawerOpen) {
      wasOpenRef.current = true
      const prevOverflow = document.body.style.overflow
      document.body.style.overflow = 'hidden'
      const timer = window.setTimeout(() => {
        firstNavRef.current?.focus()
      }, 20)

      const onKeyDown = (e: KeyboardEvent) => {
        if (e.key === 'Escape') {
          setDrawerOpen(false)
        }
      }
      window.addEventListener('keydown', onKeyDown)

      return () => {
        document.body.style.overflow = prevOverflow
        window.clearTimeout(timer)
        window.removeEventListener('keydown', onKeyDown)
      }
    } else if (wasOpenRef.current) {
      wasOpenRef.current = false
      menuButtonRef.current?.focus()
    }
  }, [drawerOpen])

  if (!user) return null

  const initials = (user.full_name || user.email || 'U')
    .split(/\s+/)
    .filter(Boolean)
    .slice(-2)
    .map((part) => part[0]?.toUpperCase())
    .join('')

  const navItemClass = ({ isActive }: { isActive: boolean }) =>
    `flex items-center h-10 pr-4 text-[14px] whitespace-nowrap transition-colors duration-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-soft focus-visible:-outline-offset-2 ${
      isActive
        ? 'bg-card/[0.12] text-card font-semibold border-l-[3px] border-l-brand-soft pl-[17px]'
        : 'pl-5 text-card/80 hover:bg-card/[0.08] hover:text-card font-normal'
    }`

  const renderSidebarBody = (isMobileDrawer: boolean) => (
    <div className="flex flex-col h-full bg-ink text-card select-none">
      {/* 1. Brand block */}
      <div className="px-5 py-4 border-b-4 border-double border-card/15 space-y-2">
        <div className="flex items-start justify-between gap-2">
          <Link
            to="/dashboard"
            className="block focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-soft rounded-sm"
          >
            <span className="font-display text-[18px] font-semibold text-card leading-tight block">
              AI Procurement
            </span>
            <span className="font-mono text-[10px] text-card/60 mt-0.5 block">
              Sổ cái M5 · Phiếu đề xuất
            </span>
          </Link>
          {isMobileDrawer && (
            <button
              type="button"
              onClick={() => setDrawerOpen(false)}
              className="px-2.5 py-1 text-xs font-mono font-semibold text-card border border-card/30 rounded-sm hover:bg-card/[0.08] focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-soft"
            >
              Đóng
            </button>
          )}
        </div>

        {bizCtx?.business_date && (
          <div
            data-testid="sidebar-business-date"
            className="font-mono text-[11px] text-card/85 tabular-nums"
          >
            Ngày nghiệp vụ {fmtBizDate(bizCtx.business_date)}
          </div>
        )}

        {bizCtx?.is_demo_db && (
          <div data-testid="sidebar-demo-badge" className="flex items-center gap-2 flex-wrap pt-0.5">
            <span className="stamp stamp-warn !py-0.5 !px-2 !text-[10px]">
              DB DEMO
            </span>
            <span
              className="font-mono text-[10px] text-med-soft/90 truncate"
              title={bizCtx.database_name}
            >
              {bizCtx.database_name}
            </span>
          </div>
        )}
      </div>

      {/* 2. VẬN HÀNH & 3. QUẢN TRỊ */}
      <nav className="py-3 space-y-4 overflow-y-auto" aria-label="Điều hướng chính">
        <div>
          <div className="px-5 pb-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-card/50">
            VẬN HÀNH
          </div>
          <div className="space-y-0.5">
            <NavLink
              ref={isMobileDrawer ? firstNavRef : undefined}
              to="/dashboard"
              className={navItemClass}
            >
              Sổ cái tồn kho
            </NavLink>
            <NavLink to="/agent" className={navItemClass}>
              Bàn điều phối Agent
            </NavLink>
            <NavLink to="/requests" className={navItemClass}>
              Phiếu đề xuất
            </NavLink>
            <NavLink to="/contracts" className={navItemClass}>
              Hồ sơ hợp đồng
            </NavLink>
            <NavLink to="/suppliers" className={navItemClass}>
              Nhà cung cấp
            </NavLink>
          </div>
        </div>

        {(user.role === 'ADMIN' || user.role === 'MANAGER') && (
          <div>
            <div className="px-5 pb-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-card/50">
              QUẢN TRỊ
            </div>
            <div className="space-y-0.5">
              {user.role === 'ADMIN' && (
                <>
                  <NavLink to="/import" className={navItemClass}>
                    Nạp dữ liệu
                  </NavLink>
                  <NavLink to="/stores" className={navItemClass}>
                    Kết nối cửa hàng
                  </NavLink>
                  <NavLink to="/admin/users" className={navItemClass}>
                    Người dùng
                  </NavLink>
                </>
              )}
              <NavLink to="/settings" className={navItemClass}>
                Cài đặt
              </NavLink>
            </div>
          </div>
        )}
      </nav>

      {/* 4. Spacer */}
      <div className="flex-1" />

      {/* 5. User block & 6. Footer note */}
      <div className="px-5 py-4 border-t border-card/10 space-y-3">
        <div className="space-y-1">
          <div className="text-[13px] font-bold text-card truncate" title={user.full_name}>
            {user.full_name}
          </div>
          <div className="font-mono text-[11px] text-card/60 truncate" title={user.email}>
            {user.email}
          </div>
          <div className="pt-0.5">
            <Badge variant={user.role.toLowerCase()}>{user.role}</Badge>
          </div>
        </div>

        <button
          type="button"
          onClick={logout}
          className="w-full py-2 px-3 text-xs font-semibold text-card border border-card/30 rounded-sm bg-transparent hover:bg-card/[0.08] transition-colors duration-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-soft"
        >
          Đăng xuất
        </button>

        <div className="font-mono text-[10px] text-card/50">
          Agent chỉ tạo phiếu NHÁP
        </div>
      </div>
    </div>
  )

  return (
    <>
      {/* Desktop fixed 248px sidebar (>= 1024px) */}
      <aside
        className="hidden lg:block fixed inset-y-0 left-0 z-30 w-[248px] h-screen border-r border-card/10 bg-ink"
        aria-label="Thanh điều hướng bên trái"
      >
        {renderSidebarBody(false)}
      </aside>

      {/* Mobile & Tablet top bar (< 1024px) */}
      <header className="lg:hidden sticky top-0 z-30 h-14 bg-paper/95 backdrop-blur border-b-4 border-double border-rule px-4 flex items-center justify-between gap-3">
        <button
          ref={menuButtonRef}
          type="button"
          onClick={() => setDrawerOpen(true)}
          aria-expanded={drawerOpen}
          aria-controls="mobile-nav-drawer"
          className="px-3 py-1.5 text-xs font-semibold text-ink bg-card border border-rule rounded-sm hover:bg-sunk"
        >
          Menu
        </button>

        <div className="flex items-center gap-2 min-w-0">
          <Link to="/dashboard" className="font-display text-base font-semibold text-ink truncate">
            AI Procurement
          </Link>
          {bizCtx?.is_demo_db && (
            <span className="stamp stamp-warn !py-0 !px-1.5 !text-[10px] shrink-0">
              DB DEMO
            </span>
          )}
        </div>

        <span
          className="px-2 py-1 rounded-sm bg-sunk border border-rule font-mono text-xs font-semibold text-ink shrink-0"
          title={user.full_name}
        >
          {initials}
        </span>
      </header>

      {/* Mobile & Tablet slide-over drawer (< 1024px) */}
      {drawerOpen && (
        <div className="lg:hidden fixed inset-0 z-50 flex">
          <div
            className="fixed inset-0 bg-ink/40"
            aria-hidden="true"
            onClick={() => setDrawerOpen(false)}
          />
          <aside
            id="mobile-nav-drawer"
            role="dialog"
            aria-modal="true"
            aria-label="Menu điều hướng"
            className="relative z-10 w-[280px] max-w-[85vw] h-full bg-ink text-card border-r border-card/10 shadow-stamp drawer-slide-in"
          >
            {renderSidebarBody(true)}
          </aside>
        </div>
      )}
    </>
  )
}

export default Sidebar
