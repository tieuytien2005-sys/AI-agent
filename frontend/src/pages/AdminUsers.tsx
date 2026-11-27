import React, { useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Shield, UserPlus, Users } from 'lucide-react'
import { getUsers } from '../api/auth'
import Badge from '../components/Badge'
import PageHeader from '../components/PageHeader'
import RegisterModal from '../components/RegisterModal'
import Spinner from '../components/Spinner'
import type { User } from '../types'

const STATIC_SEED_USERS: User[] = [
  {
    id: 1,
    email: 'admin@poc.local',
    full_name: 'System Administrator',
    role: 'ADMIN',
    is_active: true,
  },
  {
    id: 2,
    email: 'manager@poc.local',
    full_name: 'Procurement Manager',
    role: 'MANAGER',
    is_active: true,
  },
  {
    id: 3,
    email: 'purchaser@poc.local',
    full_name: 'Senior Purchaser',
    role: 'PURCHASER',
    is_active: true,
  },
  {
    id: 4,
    email: 'viewer@poc.local',
    full_name: 'Inventory Auditor',
    role: 'VIEWER',
    is_active: true,
  },
]

const ROLE_DESCRIPTIONS = [
  {
    role: 'ADMIN',
    title: 'Quản trị hệ thống',
    desc: 'Toàn quyền nạp dữ liệu CSV, cấp tài khoản người dùng mới và phê duyệt phiếu đề xuất.',
  },
  {
    role: 'MANAGER',
    title: 'Quản lý mua hàng',
    desc: 'Xem cảnh báo, chạy Agent, nộp phiếu và đóng dấu Phê duyệt / Từ chối / Yêu cầu sửa.',
  },
  {
    role: 'PURCHASER',
    title: 'Chuyên viên mua hàng',
    desc: 'Quét rủi ro tồn kho, chạy AI Agent tạo phiếu đề xuất nháp và nộp phiếu lên Quản lý.',
  },
  {
    role: 'VIEWER',
    title: 'Kiểm toán & Quan sát',
    desc: 'Chỉ tra cứu sổ cái tồn kho, xem chi tiết phiếu đề xuất và lịch sử kiểm toán (không sửa đổi).',
  },
]

function getInitials(name?: string, email?: string): string {
  const src = (name || email || 'U').trim()
  const parts = src.split(/\s+/).filter(Boolean)
  if (parts.length >= 2) {
    return `${parts[0][0] || ''}${parts[parts.length - 1][0] || ''}`.toUpperCase()
  }
  return src.slice(0, 2).toUpperCase()
}

export const AdminUsers: React.FC = () => {
  const queryClient = useQueryClient()
  const [registerOpen, setRegisterOpen] = useState(false)

  const { data: users = STATIC_SEED_USERS, isLoading } = useQuery({
    queryKey: ['users'],
    queryFn: async () => {
      const res = await getUsers()
      return Array.isArray(res.data) && res.data.length > 0 ? res.data : STATIC_SEED_USERS
    },
  })

  // Sort display only: inactive accounts at the bottom
  const displayUsers = useMemo(
    () => [...users].sort((a, b) => Number(b.is_active !== false) - Number(a.is_active !== false)),
    [users]
  )

  const handleUserCreated = () => {
    queryClient.invalidateQueries({ queryKey: ['users'] })
  }

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Phân quyền truy cập hệ thống (RBAC) · Chỉ ADMIN"
        title="Danh bạ người dùng và Phân quyền"
        description="Quản lý tài khoản nhân sự tham gia quy trình dự báo tồn kho, điều phối AI Agent và phê duyệt phiếu đề xuất mua hàng."
        actions={
          <button
            type="button"
            onClick={() => setRegisterOpen(true)}
            className="btn btn-primary"
          >
            <UserPlus className="w-3.5 h-3.5" />
            <span>Tạo tài khoản mới</span>
          </button>
        }
      />

      {/* 4 RBAC Role descriptions: 2x2 at sm/md/lg (1024px), 4 cols at xl (1280px+) */}
      <section
        aria-label="Mô tả 4 vai trò RBAC"
        className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3.5"
      >
        {ROLE_DESCRIPTIONS.map((r) => (
          <div key={r.role} className="card p-4 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <Badge variant={r.role.toLowerCase()} title={r.role}>
                {r.role}
              </Badge>
              <Shield className="w-3.5 h-3.5 text-ink-3" />
            </div>
            <h2 className="font-display text-sm font-semibold text-ink">{r.title}</h2>
            <p className="text-xs text-ink-2 leading-relaxed">{r.desc}</p>
          </div>
        ))}
      </section>

      {/* Users Ledger Table (no horizontal scroll at 1024px: email stacks under name on <xl) */}
      <section className="card overflow-hidden">
        <div className="card-head">
          <div className="flex items-center gap-2">
            <Users className="w-4 h-4 text-brand" />
            <h2 className="card-title">Sổ đăng ký tài khoản nhân sự</h2>
          </div>
          <span className="font-mono text-xs text-ink-3 tabular-nums">
            {displayUsers.length} tài khoản
          </span>
        </div>

        {isLoading ? (
          <div className="p-10 flex items-center justify-center gap-2.5 text-xs font-mono text-ink-2">
            <Spinner size="sm" />
            <span>Đang tải danh sách người dùng…</span>
          </div>
        ) : (
          <div>
            <table className="ledger">
              <thead>
                <tr>
                  <th className="w-14">Mã số</th>
                  <th>Nhân sự</th>
                  <th className="hidden xl:table-cell">Địa chỉ Email</th>
                  <th>Vai trò RBAC</th>
                  <th>Trạng thái hoạt động</th>
                </tr>
              </thead>
              <tbody>
                {displayUsers.map((u, idx) => {
                  const initials = getInitials(u.full_name, u.email)
                  const active = u.is_active !== false
                  return (
                    <tr
                      key={u.id || u.email || idx}
                      className={active ? '' : 'opacity-70'}
                    >
                      <td className="font-mono text-xs text-ink-3 tabular-nums">
                        #{u.id || idx + 1}
                      </td>
                      <td>
                        <div className="flex items-center gap-2.5">
                          <span className="w-7 h-7 rounded-sm bg-sunk border border-rule text-ink font-mono text-xs font-bold flex items-center justify-center shrink-0">
                            {initials}
                          </span>
                          <div className="min-w-0">
                            <div className="font-semibold text-ink truncate">{u.full_name}</div>
                            <div className="xl:hidden font-mono text-[11px] text-ink-2 truncate">
                              {u.email}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td className="hidden xl:table-cell font-mono text-xs font-semibold text-ink-2">
                        {u.email}
                      </td>
                      <td>
                        <Badge variant={u.role.toLowerCase()} title={u.role}>
                          {u.role}
                        </Badge>
                      </td>
                      <td className="whitespace-nowrap">
                        <span
                          className={`inline-flex items-center gap-1.5 text-xs font-medium ${
                            active ? 'text-low' : 'text-ink-3'
                          }`}
                        >
                          <span
                            className={`w-2 h-2 rounded-full ${
                              active ? 'bg-low' : 'bg-ink-3'
                            }`}
                          />
                          {active ? 'Đang hoạt động' : 'Đã khóa'}
                        </span>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <RegisterModal
        isOpen={registerOpen}
        onClose={() => setRegisterOpen(false)}
        onSuccess={handleUserCreated}
      />
    </div>
  )
}

export default AdminUsers
