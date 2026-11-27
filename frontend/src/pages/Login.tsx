import React, { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import toast from 'react-hot-toast'
import { BookOpenCheck, KeyRound, Mail, ShieldCheck, UserPlus } from 'lucide-react'
import { login, getMe } from '../api/auth'
import { useAuthStore } from '../store/authStore'
import Spinner from '../components/Spinner'
import RegisterModal from '../components/RegisterModal'
import Badge from '../components/Badge'

const DEMO_ACCOUNTS = [
  { email: 'manager@poc.local', pass: 'manager123', role: 'MANAGER', label: 'Quản lý duyệt phiếu' },
  { email: 'purchaser@poc.local', pass: 'purchaser123', role: 'PURCHASER', label: 'Nhân viên mua hàng' },
  { email: 'admin@poc.local', pass: 'admin123', role: 'ADMIN', label: 'Quản trị hệ thống' },
  { email: 'viewer@poc.local', pass: 'viewer123', role: 'VIEWER', label: 'Kiểm toán tồn kho' },
]

const WORKFLOW_STEPS = [
  {
    step: '01',
    title: 'Dự báo nhu cầu',
    desc: 'Ước lượng phân vị nhu cầu LightGBM (P10 / P50 / P90) trong 28 ngày và phát hiện sớm nguy cơ đứt hàng.',
  },
  {
    step: '02',
    title: 'Agent lập phiếu Nháp',
    desc: 'Mô hình Qwen 2.5 7B gọi 5 công cụ truy vấn tồn kho, so sánh 3 nhà cung cấp và lập phiếu đề xuất ở trạng thái Nháp.',
  },
  {
    step: '03',
    title: 'Con người phê duyệt',
    desc: 'Nhân viên mua hàng nộp phiếu, Quản lý đối chiếu biểu đồ dự báo và đóng dấu phê duyệt theo phân quyền RBAC.',
  },
]

const FOOTER_METRICS = [
  { value: '30 SKU', label: 'Walmart M5' },
  { value: '3', label: 'Cửa hàng' },
  { value: '4', label: 'Vai trò RBAC' },
]

export const Login: React.FC = () => {
  const navigate = useNavigate()
  const { setToken, setUser } = useAuthStore()

  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [loading, setLoading] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [registerOpen, setRegisterOpen] = useState(false)

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setErrorMsg(null)

    if (!email.trim() || !password) {
      setErrorMsg('Vui lòng nhập đầy đủ địa chỉ Email và Mật khẩu.')
      return
    }

    setLoading(true)
    try {
      const loginRes = await login(email.trim(), password)
      const accessToken = loginRes.data.access_token
      setToken(accessToken)

      try {
        const meRes = await getMe()
        setUser(meRes.data)
      } catch {
        if (loginRes.data.user) {
          setUser(loginRes.data.user)
        }
      }

      toast.success('Đăng nhập thành công!')
      navigate('/dashboard', { replace: true })
    } catch (err: any) {
      const detail =
        err?.response?.data?.detail || 'Email hoặc mật khẩu không chính xác. Vui lòng thử lại.'
      setErrorMsg(typeof detail === 'string' ? detail : 'Đăng nhập thất bại.')
      toast.error(typeof detail === 'string' ? detail : 'Đăng nhập thất bại!')
    } finally {
      setLoading(false)
    }
  }

  const fillDemoAccount = (accEmail: string, accPass: string) => {
    setEmail(accEmail)
    setPassword(accPass)
    setErrorMsg(null)
  }

  return (
    <div className="min-h-screen bg-paper text-ink flex flex-col lg:flex-row">
      {/* Left dark ink editorial panel — lg:w-[46%] xl:w-1/2 */}
      <aside className="lg:w-[46%] xl:w-1/2 shrink-0 bg-ink text-card px-5 py-4 sm:px-8 sm:py-6 lg:p-10 xl:p-12 flex flex-col justify-between border-b-2 lg:border-b-0 lg:border-r-2 border-rule">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="w-8 h-8 rounded-sm bg-brand text-card border border-card/30 flex items-center justify-center shrink-0">
              <BookOpenCheck className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <span className="font-display font-bold text-sm sm:text-base tracking-tight block truncate">
                AI Procurement Agent
              </span>
              <span className="font-mono text-[10px] text-card/70 uppercase tracking-widest block truncate">
                Sổ cái tồn kho M5 &amp; Phiếu đề xuất
              </span>
            </div>
          </div>
          <span className="font-mono text-[11px] px-2 py-0.5 rounded-sm border border-card/25 text-card/80 whitespace-nowrap shrink-0">
            HUTECH · PoC
          </span>
        </div>

        <div className="my-3 sm:my-5 lg:my-auto space-y-3 sm:space-y-6 max-w-xl">
          <div className="space-y-1.5 sm:space-y-3">
            <div className="font-mono text-[11px] uppercase tracking-widest text-brand-soft/80 hidden sm:block">
              Hệ thống hỗ trợ quyết định mua hàng
            </div>
            <h1 className="font-display text-2xl sm:text-4xl lg:text-5xl font-semibold tracking-tight leading-tight text-card">
              Đặt đúng hàng, đúng lúc.
            </h1>
            <p className="hidden sm:block text-sm text-card/80 leading-relaxed">
              Kết hợp dự báo phân vị LightGBM và tác tử Qwen 2.5 7B để phát hiện sớm rủi ro cạn kho, đối chiếu báo giá và lập phiếu đề xuất minh bạch.
            </p>
          </div>

          {/* Mobile compact 3-step strip */}
          <div className="sm:hidden flex items-center justify-between gap-1 pt-1 border-t border-card/15 font-mono text-[11px] text-card/85">
            <span>01 Dự báo</span>
            <span className="text-card/40">→</span>
            <span>02 Agent lập Nháp</span>
            <span className="text-card/40">→</span>
            <span>03 Con người duyệt</span>
          </div>

          {/* Tablet & Desktop detailed 3-step ledger */}
          <ol className="hidden sm:block space-y-3.5 border-t border-card/15 pt-5">
            {WORKFLOW_STEPS.map((item) => (
              <li key={item.step} className="flex items-start gap-3.5">
                <span className="font-mono text-xs font-bold px-2 py-1 rounded-sm bg-brand text-card border border-card/25 shrink-0 mt-0.5">
                  {item.step}
                </span>
                <div>
                  <div className="font-display text-base font-semibold text-card">{item.title}</div>
                  <p className="text-xs text-card/75 mt-0.5 leading-relaxed">{item.desc}</p>
                </div>
              </li>
            ))}
          </ol>
        </div>

        {/* 3-Column Two-line Metric Strip (Task L) */}
        <div className="hidden lg:grid lg:grid-cols-3 gap-4 pt-6 border-t border-card/15 font-mono">
          {FOOTER_METRICS.map((m) => (
            <div key={m.label} className="space-y-0.5">
              <div className="text-xs font-bold text-card whitespace-nowrap">{m.value}</div>
              <div className="text-[10px] text-card/60 whitespace-nowrap">{m.label}</div>
            </div>
          ))}
        </div>
      </aside>

      {/* Right login form area */}
      <main className="flex-1 flex items-center justify-center p-4 sm:p-8 lg:p-12">
        <div className="w-full max-w-md space-y-5">
          <div className="card p-5 sm:p-7 space-y-5">
            <div className="pb-3.5 border-b-2 border-double border-rule flex items-start justify-between gap-3">
              <div>
                <span className="eyebrow">Xác thực phiên làm việc</span>
                <h2 className="font-display text-2xl font-semibold text-ink mt-0.5">
                  Đăng nhập sổ cái mua hàng
                </h2>
              </div>
              <ShieldCheck className="w-5 h-5 text-brand shrink-0 mt-1" />
            </div>

            <form onSubmit={handleSubmit} className="space-y-4" noValidate>
              <div>
                <label htmlFor="login-email" className="label">
                  Địa chỉ Email công vụ
                </label>
                <div className="relative">
                  <Mail className="w-4 h-4 text-ink-3 absolute left-3 top-2.5 pointer-events-none" />
                  <input
                    id="login-email"
                    type="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="manager@poc.local"
                    autoComplete="username"
                    required
                    className="field pl-9 font-mono"
                  />
                </div>
              </div>

              <div>
                <label htmlFor="login-password" className="label">
                  Mật khẩu
                </label>
                <div className="relative">
                  <KeyRound className="w-4 h-4 text-ink-3 absolute left-3 top-2.5 pointer-events-none" />
                  <input
                    id="login-password"
                    type="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="••••••••"
                    autoComplete="current-password"
                    required
                    className="field pl-9 font-mono"
                  />
                </div>
              </div>

              {errorMsg && (
                <div
                  role="alert"
                  className="p-3 rounded-sm border border-high bg-high-soft text-high text-xs font-medium"
                >
                  {errorMsg}
                </div>
              )}

              <button type="submit" disabled={loading} className="btn btn-primary w-full py-2.5 text-sm">
                {loading && <Spinner size="sm" className="border-card/30 border-t-card" />}
                <span>{loading ? 'Đang kiểm tra thông tin…' : 'Đăng nhập vào sổ cái'}</span>
              </button>
            </form>

            {/* Quick demo account chips */}
            <div className="pt-4 border-t border-rule space-y-2.5">
              <div className="flex items-center justify-between">
                <span className="eyebrow">Tài khoản mẫu phục vụ hội đồng chấm</span>
                <span className="font-mono text-[11px] text-ink-3">Bấm để điền</span>
              </div>
              <div className="grid grid-cols-2 gap-2">
                {DEMO_ACCOUNTS.map((acc) => {
                  const isSelected = email === acc.email
                  return (
                    <button
                      key={acc.email}
                      type="button"
                      onClick={() => fillDemoAccount(acc.email, acc.pass)}
                      className={`text-left p-2 rounded-sm border transition-colors flex flex-col gap-1 ${
                        isSelected
                          ? 'border-brand bg-brand-soft/60'
                          : 'border-rule bg-paper/60 hover:bg-sunk/70 hover:border-ink/40'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-1">
                        <Badge variant={acc.role.toLowerCase()} title={acc.role}>
                          {acc.role}
                        </Badge>
                      </div>
                      <span className="text-[11px] font-semibold text-ink truncate">
                        {acc.label}
                      </span>
                      <span className="text-[11px] font-mono text-ink-2 truncate">{acc.email}</span>
                    </button>
                  )
                })}
              </div>
            </div>

            <div className="pt-3 border-t border-rule flex items-center justify-between text-xs">
              <span className="text-ink-2">Cần cấp quyền nhân sự mới?</span>
              <button
                type="button"
                onClick={() => setRegisterOpen(true)}
                className="inline-flex items-center gap-1.5 font-semibold text-brand hover:underline"
              >
                <UserPlus className="w-3.5 h-3.5" />
                <span>Tạo tài khoản mới</span>
              </button>
            </div>
          </div>
        </div>
      </main>

      <RegisterModal isOpen={registerOpen} onClose={() => setRegisterOpen(false)} />
    </div>
  )
}

export default Login
