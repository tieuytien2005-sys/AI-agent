import React, { useState } from 'react'
import toast from 'react-hot-toast'
import { ShieldAlert } from 'lucide-react'
import Modal from './Modal'
import Spinner from './Spinner'
import { register } from '../api/auth'
import { useAuthStore } from '../store/authStore'
import type { User, UserRole } from '../types'

interface RegisterModalProps {
  isOpen: boolean
  onClose: () => void
  onSuccess?: (newUser: User) => void
}

const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

export const RegisterModal: React.FC<RegisterModalProps> = ({ isOpen, onClose, onSuccess }) => {
  const { token, user } = useAuthStore()
  const isAdmin = Boolean(token && user?.role === 'ADMIN')

  const [email, setEmail] = useState('')
  const [fullName, setFullName] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [role, setRole] = useState<UserRole>('VIEWER')
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  const resetForm = () => {
    setEmail('')
    setFullName('')
    setPassword('')
    setConfirmPassword('')
    setRole('VIEWER')
    setErrorMsg(null)
  }

  const handleClose = () => {
    resetForm()
    onClose()
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setErrorMsg(null)

    if (!isAdmin) {
      setErrorMsg(
        'Tính năng tạo tài khoản yêu cầu quyền ADMIN. Vui lòng đăng nhập bằng tài khoản admin@poc.local trước.'
      )
      return
    }

    const trimmedEmail = email.trim()
    const trimmedName = fullName.trim()

    if (!trimmedEmail || !EMAIL_REGEX.test(trimmedEmail)) {
      setErrorMsg('Vui lòng nhập địa chỉ email hợp lệ.')
      return
    }
    if (trimmedName.length < 2) {
      setErrorMsg('Họ và tên phải có ít nhất 2 ký tự.')
      return
    }
    if (password.length < 8) {
      setErrorMsg('Mật khẩu phải có ít nhất 8 ký tự.')
      return
    }
    if (password !== confirmPassword) {
      setErrorMsg('Mật khẩu xác nhận không khớp.')
      return
    }

    setLoading(true)
    try {
      const res = await register({
        email: trimmedEmail,
        full_name: trimmedName,
        password,
        role,
      })
      toast.success('Tạo tài khoản thành công!')
      onSuccess?.({
        ...res.data,
        is_active: res.data.is_active ?? true,
      })
      handleClose()
    } catch (err: any) {
      const detail =
        err?.response?.data?.detail || 'Không thể tạo tài khoản. Vui lòng kiểm tra lại thông tin.'
      setErrorMsg(typeof detail === 'string' ? detail : JSON.stringify(detail))
      toast.error(typeof detail === 'string' ? detail : 'Có lỗi xảy ra khi tạo tài khoản!')
    } finally {
      setLoading(false)
    }
  }

  return (
    <Modal isOpen={isOpen} onClose={handleClose} title="Cấp tài khoản người dùng mới">
      {!isAdmin && (
        <div className="mb-4 p-3.5 rounded-sm border border-med/40 bg-med-soft text-ink text-xs flex items-start gap-2.5">
          <ShieldAlert className="w-4 h-4 text-med shrink-0 mt-0.5" />
          <div>
            <p className="font-semibold text-med">Yêu cầu quyền Quản trị viên (ADMIN)</p>
            <p className="mt-0.5 leading-relaxed text-ink-2">
              Chỉ ADMIN mới có thể cấp tài khoản mới. Vui lòng đăng nhập bằng tài khoản{' '}
              <code className="font-mono font-semibold text-ink">admin@poc.local</code> trước.
            </p>
          </div>
        </div>
      )}

      {errorMsg && (
        <div
          role="alert"
          className="mb-4 p-3 rounded-sm border border-high/50 bg-high-soft text-high text-xs font-medium"
        >
          {errorMsg}
        </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-3.5" noValidate>
        <div>
          <label className="label" htmlFor="reg-email">
            Địa chỉ Email
          </label>
          <input
            id="reg-email"
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="user@poc.local"
            required
            className="field font-mono"
          />
        </div>

        <div>
          <label className="label" htmlFor="reg-fullname">
            Họ và tên nhân sự
          </label>
          <input
            id="reg-fullname"
            type="text"
            value={fullName}
            onChange={(e) => setFullName(e.target.value)}
            placeholder="Nguyễn Văn A"
            required
            className="field"
          />
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <label className="label" htmlFor="reg-password">
              Mật khẩu
            </label>
            <input
              id="reg-password"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Tối thiểu 8 ký tự"
              required
              className="field font-mono"
            />
          </div>
          <div>
            <label className="label" htmlFor="reg-confirm-password">
              Xác nhận mật khẩu
            </label>
            <input
              id="reg-confirm-password"
              type="password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              placeholder="Nhập lại mật khẩu"
              required
              className="field font-mono"
            />
          </div>
        </div>

        <div>
          <label className="label" htmlFor="reg-role">
            Vai trò phân quyền (RBAC)
          </label>
          <select
            id="reg-role"
            value={role}
            onChange={(e) => setRole(e.target.value as UserRole)}
            className="field font-mono"
          >
            <option value="ADMIN">ADMIN — Quản trị hệ thống &amp; nạp dữ liệu</option>
            <option value="MANAGER">MANAGER — Phê duyệt / từ chối phiếu đề xuất</option>
            <option value="PURCHASER">PURCHASER — Chạy Agent &amp; nộp duyệt phiếu</option>
            <option value="VIEWER">VIEWER — Chỉ xem sổ cái &amp; lịch sử</option>
          </select>
        </div>

        <div className="flex items-center justify-end gap-2.5 pt-3 border-t border-rule">
          <button type="button" onClick={handleClose} className="btn btn-ghost">
            Hủy bỏ
          </button>
          <button type="submit" disabled={loading} className="btn btn-primary">
            {loading && <Spinner size="sm" className="border-card/30 border-t-card" />}
            <span>Tạo tài khoản</span>
          </button>
        </div>
      </form>
    </Modal>
  )
}

export default RegisterModal
