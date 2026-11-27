import React, { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { AlertTriangle, Bot, CheckCircle2, FilterX, RefreshCw } from 'lucide-react'
import { getAlerts, scanAlerts } from '../api/alerts'
import { runAgent } from '../api/agent'
import Badge from '../components/Badge'
import Modal from '../components/Modal'
import PageHeader from '../components/PageHeader'
import RunSlip from '../components/RunSlip'
import Spinner from '../components/Spinner'
import ToolTimeline from '../components/ToolTimeline'
import { fmtQty } from '../components/format'
import { useAuthStore } from '../store/authStore'
import type { Alert, AgentRun } from '../types'

const RISK_LABEL_MAP: Record<string, string> = {
  HIGH: 'Cao',
  MEDIUM: 'Trung bình',
  LOW: 'Thấp',
}

const HIGH_RULE_FULL = 'TỔNG TỒN ≤ ROP HOẶC TỒN TẠI KHO < 2 NGÀY · ĐẶT HÀNG NGAY'
const MED_RULE_FULL = 'TỔNG TỒN ≤ 1,3 × ROP HOẶC TỒN TẠI KHO ≤ SỐ NGÀY AN TOÀN · CẦN THEO DÕI'
const LOW_RULE_FULL = 'TỔNG TỒN ≤ 1,5 × ROP · SẮP CHẠM NGƯỠNG'

function buildRopTooltip(alert: Alert): string | undefined {
  if (alert.reorder_point === undefined || alert.reorder_point === null) return undefined
  const ropTxt = fmtQty(alert.reorder_point)
  let base: string
  if (
    alert.lead_time_days !== undefined &&
    alert.mean_total_lead !== undefined &&
    alert.mean_total_lead !== null &&
    alert.safety_stock !== undefined
  ) {
    base = `ROP ${ropTxt} = nhu cầu ${alert.lead_time_days} ngày chờ hàng ${fmtQty(alert.mean_total_lead)} + tồn an toàn ${fmtQty(alert.safety_stock)}`
  } else if (alert.safety_stock !== undefined) {
    base = `ROP ${ropTxt} (tồn an toàn ${fmtQty(alert.safety_stock)})`
  } else {
    base = `Điểm đặt hàng lại (ROP): ${ropTxt} đv`
  }

  const rec = alert.recommended_option
  const ltSrc = alert.lead_time_source
  if (rec) {
    const supName = rec.supplier_name || rec.supplier_code
    if (rec.option_type === 'DEFAULT_FALLBACK' || ltSrc?.source === 'POLICY_FALLBACK') {
      const supPart = supName ? ` · thời gian giao theo ${supName}` : ''
      return `${base}${supPart} (theo chính sách tồn kho, NCC mặc định không có báo giá hiệu lực)`
    }
    if (supName) {
      const lt = rec.lead_time_days ?? alert.lead_time_days
      const ltPart = lt !== undefined ? `, giao ${lt} ngày` : ''
      const quotePart = rec.quote_id ? `, báo giá #${rec.quote_id}` : ''
      const urgPart = rec.recommendation_basis === 'URGENCY' ? ' (khẩn cấp)' : ''
      let text = `${base} · theo phương án khuyến nghị ${supName}${ltPart}${quotePart}${urgPart}`
      const defSup = alert.default_supplier
      const defName = defSup?.supplier_name || defSup?.supplier_code
      const isDiffSup =
        defSup &&
        ((defSup.supplier_code && rec.supplier_code && defSup.supplier_code !== rec.supplier_code) ||
          (!defSup.supplier_code && defName && defName !== supName))
      if (isDiffSup && defName) {
        const defLtPart =
          defSup.lead_time_days !== undefined && defSup.lead_time_days !== null
            ? ` (${defSup.lead_time_days} ngày)`
            : ''
        text += `\nNCC mặc định: ${defName}${defLtPart}`
      }
      return text
    }
  }

  if (!ltSrc) return base

  const supName = ltSrc.supplier_name || ltSrc.supplier_code
  if (ltSrc.source === 'POLICY_FALLBACK') {
    const supPart = supName ? ` · thời gian giao theo ${supName}` : ''
    return `${base}${supPart} (theo chính sách tồn kho, NCC mặc định không có báo giá hiệu lực)`
  }
  if (supName) {
    const quotePart = ltSrc.quote_id ? `, báo giá #${ltSrc.quote_id}` : ''
    return `${base} · thời gian giao theo ${supName}${quotePart}`
  }
  return base
}

function buildActionTitle(alert: Alert): string | undefined {
  const qty = alert.recommended_qty
  if (qty === undefined || qty === null || qty <= 0) return undefined
  const rec = alert.recommended_option
  const supName = rec?.supplier_name || rec?.supplier_code || alert.lead_time_source?.supplier_name
  const lt = rec?.lead_time_days ?? alert.lead_time_days
  if (supName && lt !== undefined) {
    return `Lập phiếu ${qty} đv · ${supName}, giao ${lt} ngày`
  }
  if (supName) {
    return `Lập phiếu ${qty} đv · ${supName}`
  }
  return `Lập phiếu ${qty} đv`
}

function formatOrderPlanCell(alert: Alert): string {
  const qty = alert.recommended_qty
  if (qty === undefined || qty === null || qty <= 0) return '—'
  const supName =
    alert.recommended_option?.supplier_name ||
    alert.recommended_option?.supplier_code ||
    alert.lead_time_source?.supplier_name
  return supName ? `${qty} đv · ${supName}` : `${qty} đv`
}

export const Dashboard: React.FC = () => {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { user } = useAuthStore()
  const isViewer = user?.role === 'VIEWER'

  const [riskFilter, setRiskFilter] = useState<'ALL' | 'HIGH' | 'MEDIUM' | 'LOW'>('ALL')
  const [selectedAlert, setSelectedAlert] = useState<Alert | null>(null)
  const [agentPrompt, setAgentPrompt] = useState('')
  const [agentResult, setAgentResult] = useState<AgentRun | null>(null)

  const {
    data: alerts = [],
    isLoading,
    isError,
  } = useQuery({
    queryKey: ['alerts', 'OPEN'],
    queryFn: async () => {
      const res = await getAlerts('OPEN')
      return res.data
    },
  })

  const scanMutation = useMutation({
    mutationFn: () => scanAlerts(),
    onSuccess: (res: any) => {
      const scanned = res?.data?.scanned ?? 30
      toast.success(`Đã quét lại toàn bộ ${scanned} SKU tồn kho!`)
      queryClient.invalidateQueries({ queryKey: ['alerts'] })
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể quét cảnh báo tồn kho.'
      toast.error(typeof detail === 'string' ? detail : 'Có lỗi xảy ra khi quét cảnh báo!')
    },
  })

  const agentMutation = useMutation({
    mutationFn: (promptText: string) => runAgent(promptText),
    onSuccess: (res) => {
      setAgentResult(res.data)
      toast.success(
        res.data.purchase_request_code
          ? `Đã lập phiếu nháp ${res.data.purchase_request_code}!`
          : 'Agent đã hoàn tất phân tích!'
      )
      queryClient.invalidateQueries({ queryKey: ['requests'] })
      queryClient.invalidateQueries({ queryKey: ['agent-runs'] })
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Lỗi khi chạy AI Procurement Agent.'
      toast.error(typeof detail === 'string' ? detail : 'Có lỗi xảy ra khi chạy Agent!')
    },
  })

  const highAlerts = alerts.filter((a) => a.risk_level === 'HIGH')
  const mediumAlerts = alerts.filter((a) => a.risk_level === 'MEDIUM')
  const lowAlerts = alerts.filter((a) => a.risk_level === 'LOW')

  const highCount = highAlerts.length
  const mediumCount = mediumAlerts.length
  const lowCount = lowAlerts.length
  const mostUrgentAlert = highAlerts[0] || alerts[0]

  const filteredAlerts =
    riskFilter === 'ALL' ? alerts : alerts.filter((a) => a.risk_level === riskFilter)

  const openAgentModal = (alert: Alert) => {
    setSelectedAlert(alert)
    setAgentResult(null)
    setAgentPrompt(
      `Phân tích rủi ro tồn kho cho SKU ${alert.sku_code} tại kho ${alert.location_code} và tạo đề xuất mua hàng.`
    )
  }

  const closeAgentModal = () => {
    if (agentMutation.isPending) return
    setSelectedAlert(null)
    setAgentResult(null)
  }

  const handleRunAgent = (e: React.FormEvent) => {
    e.preventDefault()
    if (!agentPrompt.trim()) {
      toast.error('Vui lòng nhập nội dung yêu cầu cho Agent.')
      return
    }
    setAgentResult(null)
    agentMutation.mutate(agentPrompt.trim())
  }

  const handleOpenRequestFromSlip = (run: AgentRun) => {
    if (run.request_id) {
      navigate(`/requests/${run.request_id}`)
    } else {
      navigate('/requests')
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Sổ cái giám sát rủi ro tồn kho · 30 SKU Walmart M5"
        title="Bảng cân đối tồn kho và Cảnh báo đứt hàng"
        description="Theo dõi tổng tồn (tại kho + đang về) so với điểm đặt hàng lại (ROP) và số ngày đủ hàng dựa trên dự báo LightGBM 28 ngày."
        actions={
          <button
            type="button"
            onClick={() => scanMutation.mutate()}
            disabled={scanMutation.isPending}
            className="btn btn-ghost"
          >
            {scanMutation.isPending ? (
              <Spinner size="sm" />
            ) : (
              <RefreshCw className="w-3.5 h-3.5" />
            )}
            <span>{scanMutation.isPending ? 'Đang quét 30 SKU…' : 'Quét lại 30 SKU'}</span>
          </button>
        }
      />

      {/* Asymmetric Risk Strip: <xl HIGH spans full row and MED/LOW share second row; >=xl uses [1.5fr_1fr_1fr] */}
      <section
        aria-label="Tóm tắt mức độ rủi ro"
        className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-[1.5fr_1fr_1fr] gap-4"
      >
        {/* HIGH Risk card */}
        <button
          type="button"
          title={HIGH_RULE_FULL}
          onClick={() => setRiskFilter(riskFilter === 'HIGH' ? 'ALL' : 'HIGH')}
          aria-pressed={riskFilter === 'HIGH'}
          className={`sm:col-span-2 xl:col-span-1 text-left card p-5 transition-all border-l-4 border-l-high ${riskFilter === 'HIGH'
            ? 'ring-2 ring-ink bg-high-soft/45 shadow-stamp'
            : 'hover:bg-high-soft/25'
            }`}
        >
          <div className="flex items-start justify-between gap-2">
            <span className="font-mono text-[10px] font-semibold tracking-wide text-high uppercase leading-snug">
              {HIGH_RULE_FULL}
            </span>
            <Badge variant="high" title={HIGH_RULE_FULL} className="shrink-0">
              HIGH
            </Badge>
          </div>
          <h2 className="font-display text-lg font-semibold text-ink mt-1.5 whitespace-nowrap">
            Nguy cơ đứt hàng cao
          </h2>

          <div className="mt-4 flex items-center justify-between gap-4">
            <span className="font-display text-5xl sm:text-6xl font-bold text-high tabular-nums leading-none shrink-0">
              {isLoading ? '—' : highCount}
            </span>
            <div className="text-right space-y-1 min-w-0">
              {mostUrgentAlert && mostUrgentAlert.risk_level === 'HIGH' ? (
                <div className="font-mono text-xs text-ink">
                  Khẩn nhất:{' '}
                  <strong className="text-high font-bold whitespace-nowrap">
                    {mostUrgentAlert.sku_code} @ {mostUrgentAlert.location_code}
                  </strong>{' '}
                  <span className="whitespace-nowrap">
                    ({fmtQty(mostUrgentAlert.days_of_cover)} ngày)
                  </span>
                </div>
              ) : (
                <div className="text-xs text-ink-2">Tổng tồn ≤ ROP hoặc tồn tại kho &lt; 2 ngày</div>
              )}
              <div className="font-mono text-[11px] text-ink-3">
                {riskFilter === 'HIGH'
                  ? 'Đang lọc bảng · Bấm để xem tất cả'
                  : 'Bấm để lọc riêng nhóm Cao'}
              </div>
            </div>
          </div>
        </button>

        {/* MEDIUM Risk card */}
        <button
          type="button"
          title={MED_RULE_FULL}
          onClick={() => setRiskFilter(riskFilter === 'MEDIUM' ? 'ALL' : 'MEDIUM')}
          aria-pressed={riskFilter === 'MEDIUM'}
          className={`text-left card p-4 sm:p-5 transition-all border-l-4 border-l-med flex flex-col justify-between ${riskFilter === 'MEDIUM'
            ? 'ring-2 ring-ink bg-med-soft/55 shadow-stamp'
            : 'hover:bg-med-soft/30'
            }`}
        >
          <div>
            <div className="flex items-start justify-between gap-2">
              <span className="font-mono text-[10px] font-semibold tracking-wide text-med uppercase leading-snug">
                {MED_RULE_FULL}
              </span>
              <Badge variant="medium" title={MED_RULE_FULL} className="shrink-0">
                MEDIUM
              </Badge>
            </div>
            <h2 className="font-display text-base font-semibold text-ink mt-1.5 whitespace-nowrap">
              Rủi ro trung bình
            </h2>
          </div>

          <div className="mt-4 flex items-baseline justify-between gap-2">
            <span className="font-display text-3xl sm:text-4xl font-bold text-med tabular-nums leading-none">
              {isLoading ? '—' : mediumCount}
            </span>
            <span className="font-mono text-[11px] text-ink-3 whitespace-nowrap">
              {riskFilter === 'MEDIUM' ? 'Đang lọc · Bỏ lọc' : 'Cần theo dõi'}
            </span>
          </div>
        </button>

        {/* LOW Risk card */}
        <button
          type="button"
          title={LOW_RULE_FULL}
          onClick={() => setRiskFilter(riskFilter === 'LOW' ? 'ALL' : 'LOW')}
          aria-pressed={riskFilter === 'LOW'}
          className={`text-left card p-4 sm:p-5 transition-all border-l-4 border-l-low flex flex-col justify-between ${riskFilter === 'LOW'
            ? 'ring-2 ring-ink bg-low-soft/55 shadow-stamp'
            : 'hover:bg-low-soft/30'
            }`}
        >
          <div>
            <div className="flex items-start justify-between gap-2">
              <span className="font-mono text-[10px] font-semibold tracking-wide text-low uppercase leading-snug">
                {LOW_RULE_FULL}
              </span>
              <Badge variant="low" title={LOW_RULE_FULL} className="shrink-0">
                LOW
              </Badge>
            </div>
            <h2 className="font-display text-base font-semibold text-ink mt-1.5 whitespace-nowrap">
              Rủi ro mức thấp
            </h2>
          </div>

          <div className="mt-4 flex items-baseline justify-between gap-2">
            <span className="font-display text-3xl sm:text-4xl font-bold text-low tabular-nums leading-none">
              {isLoading ? '—' : lowCount}
            </span>
            <span className="font-mono text-[11px] text-ink-3 whitespace-nowrap">
              {riskFilter === 'LOW' ? 'Đang lọc · Bỏ lọc' : 'Sắp chạm ngưỡng'}
            </span>
          </div>
        </button>
      </section>

      {/* Ledger Section: Card List on <md, Compact 5-col table on md..<xl, Full 9-col table on >=xl */}
      <section className="card overflow-hidden">
        <div className="card-head">
          <div className="space-y-0.5 min-w-0">
            <div className="flex flex-wrap items-center gap-2.5">
              <h2 className="card-title">Sổ cái cảnh báo tồn kho đang mở</h2>
              <span className="font-mono text-xs text-ink-3 tabular-nums">
                ({filteredAlerts.length} / {alerts.length} mặt hàng)
              </span>
            </div>
            <p className="text-xs text-ink-2">
              Tổng tồn = tồn tại kho + hàng đang về. Mức rủi ro xếp theo tổng tồn so với điểm đặt hàng lại (ROP).
            </p>
          </div>

          {riskFilter !== 'ALL' && (
            <button
              type="button"
              onClick={() => setRiskFilter('ALL')}
              className="btn btn-ghost btn-sm"
            >
              <FilterX className="w-3.5 h-3.5" />
              <span>Bỏ bộ lọc ({RISK_LABEL_MAP[riskFilter] || riskFilter})</span>
            </button>
          )}
        </div>

        {isLoading ? (
          <div className="p-6 space-y-3" aria-live="polite">
            <div className="flex items-center gap-2.5 text-xs font-mono text-ink-2">
              <Spinner size="sm" />
              <span>Đang đọc sổ cái cảnh báo tồn kho từ máy chủ…</span>
            </div>
            {[1, 2, 3, 4].map((n) => (
              <div key={n} className="h-10 rounded-sm shimmer border border-rule/60" />
            ))}
          </div>
        ) : isError ? (
          <div className="p-8 text-center space-y-3 bg-high-soft/30">
            <AlertTriangle className="w-6 h-6 text-high mx-auto" />
            <div className="space-y-1">
              <p className="text-sm font-semibold text-high">
                Không thể tải sổ cái cảnh báo tồn kho
              </p>
              <p className="text-xs text-ink-2">
                Kiểm tra kết nối máy chủ FastAPI hoặc bấm &ldquo;Quét lại 30 SKU&rdquo; để đồng bộ lại dữ liệu.
              </p>
            </div>
            <button
              type="button"
              onClick={() => scanMutation.mutate()}
              className="btn btn-ghost btn-sm"
            >
              <RefreshCw className="w-3.5 h-3.5" />
              <span>Thử quét lại ngay</span>
            </button>
          </div>
        ) : filteredAlerts.length === 0 ? (
          <div className="p-10 text-center space-y-3">
            <CheckCircle2 className="w-6 h-6 text-low mx-auto" />
            <div className="space-y-1">
              <p className="font-display text-base font-semibold text-ink">
                {riskFilter === 'ALL'
                  ? 'Chưa có cảnh báo tồn kho nào đang mở'
                  : `Không có mặt hàng nào ở mức rủi ro ${RISK_LABEL_MAP[riskFilter] || riskFilter}`}
              </p>
              <p className="text-xs text-ink-2 max-w-md mx-auto">
                {riskFilter === 'ALL'
                  ? 'Bấm "Quét lại 30 SKU" ở góc trên để tính toán lại điểm đặt hàng lại và số ngày đủ hàng.'
                  : 'Bấm bỏ lọc để xem toàn bộ danh sách cảnh báo tồn kho ở các mức độ khác.'}
              </p>
            </div>
            {riskFilter !== 'ALL' && (
              <button
                type="button"
                onClick={() => setRiskFilter('ALL')}
                className="btn btn-ghost btn-sm"
              >
                <span>Xem tất cả cảnh báo ({alerts.length})</span>
              </button>
            )}
          </div>
        ) : (
          <>
            {/* 1. Mobile Card List (< 768px) */}
            <div className="md:hidden divide-y divide-rule">
              {filteredAlerts.map((alert) => {
                const isHigh = alert.risk_level === 'HIGH'
                const isMed = alert.risk_level === 'MEDIUM'
                const coverDays = Number(alert.days_of_cover) || 0
                const coverPct = Math.max(4, Math.min(100, Math.round((coverDays / 30) * 100)))
                const barColor = isHigh ? 'bg-high' : isMed ? 'bg-med' : 'bg-low'
                const textColor = isHigh
                  ? 'text-high font-bold'
                  : isMed
                    ? 'text-med font-semibold'
                    : 'text-ink'
                const ropTxt =
                  alert.reorder_point !== undefined && alert.reorder_point !== null
                    ? fmtQty(alert.reorder_point)
                    : '—'
                const netTxt =
                  alert.net_inventory !== undefined && alert.net_inventory !== null
                    ? String(alert.net_inventory)
                    : '—'
                const hasOnOrder =
                  alert.on_order !== undefined && alert.on_order !== null && alert.on_order > 0
                const riskTooltip = alert.risk_reason?.text || alert.risk_level
                const ropTooltip = buildRopTooltip(alert)

                return (
                  <div
                    key={alert.id}
                    className={`p-4 space-y-3 ${isHigh ? 'bg-high-soft/30 border-l-4 border-l-high' : ''
                      }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="font-mono font-bold text-sm text-ink truncate">
                          {alert.sku_code}
                        </span>
                        <span className="font-mono text-xs text-ink-2">
                          @ {alert.location_code}
                        </span>
                      </div>
                      <span title={riskTooltip}>
                        <Badge variant={alert.risk_level.toLowerCase()} title={riskTooltip}>
                          {alert.risk_level}
                        </Badge>
                      </span>
                    </div>

                    <div className="grid grid-cols-2 gap-2 p-2.5 bg-paper/70 border border-rule rounded-sm font-mono text-xs tabular-nums">
                      <div title={ropTooltip}>
                        <span className="text-[10px] text-ink-3 block uppercase">
                          Tổng tồn / ROP (đv)
                        </span>
                        <span className="font-semibold text-ink">
                          {netTxt} / {ropTxt}
                        </span>
                        {hasOnOrder && (
                          <span className="text-[10px] text-ink-3 block">
                            {alert.on_hand} tại kho + {alert.on_order} đang về
                          </span>
                        )}
                      </div>
                      <div>
                        <span className="text-[10px] text-ink-3 block uppercase">
                          Đủ hàng (tồn tại chỗ)
                        </span>
                        <span className={textColor}>{fmtQty(coverDays)} ngày</span>
                      </div>
                    </div>

                    <div className="space-y-1">
                      <div className="flex items-center justify-between font-mono text-[11px] text-ink-3 tabular-nums">
                        <span>Đủ hàng (tồn tại chỗ, trần 30 ngày)</span>
                        <span>{fmtQty(coverDays)} / 30 ngày</span>
                      </div>
                      <div
                        className="w-full h-2 bg-sunk border border-rule rounded-sm overflow-hidden"
                        role="progressbar"
                        aria-valuenow={Math.min(30, Math.round(coverDays))}
                        aria-valuemin={0}
                        aria-valuemax={30}
                      >
                        <div className={`h-full ${barColor}`} style={{ width: `${coverPct}%` }} />
                      </div>
                    </div>

                    {isViewer ? (
                      <div className="text-right">
                        <span
                          className="font-mono text-xs text-ink-3 cursor-help"
                          title="Tài khoản Quan sát chỉ được xem"
                        >
                          —
                        </span>
                      </div>
                    ) : (isHigh || isMed) && alert.recommended_qty === 0 ? (
                      <p
                        className="text-xs text-ink-3 cursor-help"
                        title={alert.qty_note || 'Không cần đặt · kiểm tra hàng đang về'}
                      >
                        Không cần đặt · kiểm tra hàng đang về
                      </p>
                    ) : (isHigh || isMed) ? (
                      <button
                        type="button"
                        onClick={() => openAgentModal(alert)}
                        title={buildActionTitle(alert)}
                        className={`btn w-full ${isHigh
                          ? 'btn-primary'
                          : 'btn-ghost border-brand text-brand hover:bg-brand-soft/45'
                          }`}
                      >
                        <Bot className="w-3.5 h-3.5" />
                        <span>Lập đề xuất</span>
                      </button>
                    ) : null}
                  </div>
                )
              })}
            </div>

            {/* 2. Compact Table for md to <xl (768px - 1279px, fits 712px content width at 1024px with zero clipping) */}
            <div className="hidden md:block xl:hidden">
              <table className="ledger [&_th]:px-2.5 [&_td]:px-2.5">
                <thead>
                  <tr>
                    <th>SKU</th>
                    <th className="text-right">Tổng tồn / ROP (đv)</th>
                    <th className="w-32" title="Đủ hàng (tồn tại chỗ, trần 30 ngày)">
                      Đủ hàng (tồn tại chỗ)
                    </th>
                    <th className="text-center">Mức rủi ro</th>
                    <th className="text-right">Hành động</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredAlerts.map((alert) => {
                    const isHigh = alert.risk_level === 'HIGH'
                    const isMed = alert.risk_level === 'MEDIUM'
                    const coverDays = Number(alert.days_of_cover) || 0
                    const coverPct = Math.max(4, Math.min(100, Math.round((coverDays / 30) * 100)))
                    const barColor = isHigh ? 'bg-high' : isMed ? 'bg-med' : 'bg-low'
                    const textColor = isHigh
                      ? 'text-high font-bold'
                      : isMed
                        ? 'text-med font-semibold'
                        : 'text-ink'
                    const ropTxt =
                      alert.reorder_point !== undefined && alert.reorder_point !== null
                        ? fmtQty(alert.reorder_point)
                        : '—'
                    const netTxt =
                      alert.net_inventory !== undefined && alert.net_inventory !== null
                        ? String(alert.net_inventory)
                        : '—'
                    const hasOnOrder =
                      alert.on_order !== undefined && alert.on_order !== null && alert.on_order > 0
                    const ropTooltip = buildRopTooltip(alert)
                    const riskTooltip = alert.risk_reason?.text || alert.risk_level

                    return (
                      <tr
                        key={alert.id}
                        className={
                          isHigh
                            ? 'bg-high-soft/35 hover:bg-high-soft/55 border-l-4 border-l-high'
                            : ''
                        }
                      >
                        <td className="py-2.5">
                          <div className="font-mono text-xs font-semibold text-ink whitespace-nowrap">
                            {alert.sku_code}
                          </div>
                          <div className="font-mono text-[11px] text-ink-3 whitespace-nowrap">
                            {alert.location_code}
                          </div>
                        </td>
                        <td
                          className="py-2.5 text-right font-mono text-xs tabular-nums whitespace-nowrap cursor-help"
                          title={ropTooltip}
                        >
                          <div>
                            <span className="font-semibold text-ink">{netTxt}</span>
                            <span className="text-ink-3"> / {ropTxt}</span>
                          </div>
                          {hasOnOrder && (
                            <div className="text-[10px] text-ink-3">
                              {alert.on_hand} tại kho + {alert.on_order} đang về
                            </div>
                          )}
                        </td>
                        <td className="py-2.5">
                          <div className="space-y-1">
                            <div className={`font-mono text-xs tabular-nums ${textColor}`}>
                              {fmtQty(coverDays)} ngày
                            </div>
                            <div
                              className="w-full h-1.5 bg-sunk border border-rule rounded-sm overflow-hidden"
                              role="progressbar"
                              aria-valuenow={Math.min(30, Math.round(coverDays))}
                              aria-valuemin={0}
                              aria-valuemax={30}
                            >
                              <div
                                className={`h-full ${barColor}`}
                                style={{ width: `${coverPct}%` }}
                              />
                            </div>
                          </div>
                        </td>
                        <td
                          className="py-2.5 text-center whitespace-nowrap cursor-help"
                          title={riskTooltip}
                        >
                          <Badge variant={alert.risk_level.toLowerCase()} title={riskTooltip}>
                            {alert.risk_level}
                          </Badge>
                        </td>
                        <td className="py-2.5 text-right whitespace-nowrap">
                          {isViewer ? (
                            <span
                              className="font-mono text-ink-3 cursor-help"
                              title="Tài khoản Quan sát chỉ được xem"
                            >
                              —
                            </span>
                          ) : (isHigh || isMed) && alert.recommended_qty === 0 ? (
                            <span
                              className="inline-block max-w-[140px] whitespace-normal text-right text-[11px] leading-snug text-ink-3 cursor-help"
                              title={alert.qty_note || 'Không cần đặt · kiểm tra hàng đang về'}
                            >
                              Không cần đặt · kiểm tra hàng đang về
                            </span>
                          ) : isHigh ? (
                            <button
                              type="button"
                              onClick={() => openAgentModal(alert)}
                              title={buildActionTitle(alert)}
                              className="btn btn-primary px-2.5 py-1 text-xs"
                            >
                              <span>Lập đề xuất</span>
                            </button>
                          ) : isMed ? (
                            <button
                              type="button"
                              onClick={() => openAgentModal(alert)}
                              title={buildActionTitle(alert)}
                              className="btn btn-ghost px-2.5 py-1 text-xs"
                            >
                              <span>Lập đề xuất</span>
                            </button>
                          ) : (
                            <span className="font-mono text-ink-3">—</span>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>

            {/* 3. Full 10-Column Desktop Table (>= 1280px xl, fits >= 968px content width without clipping) */}
            <div className="hidden xl:block">
              <table className="ledger [&_th]:px-1.5 [&_td]:px-1.5">
                <thead>
                  <tr>
                    <th>Mã SKU</th>
                    <th>Cửa hàng</th>
                    <th className="text-right">Tồn kho</th>
                    <th className="text-right">Đang về</th>
                    <th className="text-right">Tổng tồn</th>
                    <th className="text-right !whitespace-normal leading-tight max-w-[96px]">
                      Điểm đặt hàng (ROP)
                    </th>
                    <th className="w-36 !whitespace-normal leading-tight">
                      Đủ hàng (tồn tại chỗ, trần 30 ngày)
                    </th>
                    <th className="text-center">Mức rủi ro</th>
                    <th className="max-w-[160px]">Đặt theo</th>
                    <th className="text-right">Hành động</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredAlerts.map((alert) => {
                    const isHigh = alert.risk_level === 'HIGH'
                    const isMed = alert.risk_level === 'MEDIUM'
                    const coverDays = Number(alert.days_of_cover) || 0
                    const coverPct = Math.max(4, Math.min(100, Math.round((coverDays / 30) * 100)))
                    const barColor = isHigh ? 'bg-high' : isMed ? 'bg-med' : 'bg-low'
                    const textColor = isHigh
                      ? 'text-high font-bold'
                      : isMed
                        ? 'text-med font-semibold'
                        : 'text-ink'
                    const onOrderTxt =
                      alert.on_order !== undefined && alert.on_order !== null
                        ? String(alert.on_order)
                        : '—'
                    const netTxt =
                      alert.net_inventory !== undefined && alert.net_inventory !== null
                        ? String(alert.net_inventory)
                        : '—'
                    const ropTxt =
                      alert.reorder_point !== undefined && alert.reorder_point !== null
                        ? fmtQty(alert.reorder_point)
                        : '—'
                    const ropTooltip = buildRopTooltip(alert)
                    const riskTooltip = alert.risk_reason?.text || alert.risk_level

                    return (
                      <tr
                        key={alert.id}
                        className={
                          isHigh
                            ? 'bg-high-soft/35 hover:bg-high-soft/55 border-l-4 border-l-high'
                            : ''
                        }
                      >
                        <td className="font-mono text-xs font-semibold text-ink whitespace-nowrap">
                          {alert.sku_code}
                        </td>
                        <td className="font-mono text-xs text-ink-2 whitespace-nowrap">
                          {alert.location_code}
                        </td>
                        <td className="text-right font-mono text-xs tabular-nums font-semibold text-ink whitespace-nowrap">
                          {alert.on_hand}
                        </td>
                        <td className="text-right font-mono text-xs tabular-nums text-ink-2 whitespace-nowrap">
                          {onOrderTxt}
                        </td>
                        <td className="text-right font-mono text-xs tabular-nums font-bold text-ink whitespace-nowrap">
                          {netTxt}
                        </td>
                        <td
                          className="text-right font-mono text-xs tabular-nums text-ink-2 whitespace-nowrap cursor-help"
                          title={ropTooltip}
                        >
                          {ropTxt}
                        </td>
                        <td>
                          <div className="space-y-1 min-w-[120px]">
                            <div className="flex items-baseline justify-between font-mono text-xs tabular-nums">
                              <span className={textColor}>{fmtQty(coverDays)} ngày</span>
                              <span className="text-[10px] text-ink-3">/ 30 ngày</span>
                            </div>
                            <div
                              className="w-full h-2 bg-sunk border border-rule rounded-sm overflow-hidden"
                              role="progressbar"
                              aria-valuenow={Math.min(30, Math.round(coverDays))}
                              aria-valuemin={0}
                              aria-valuemax={30}
                              aria-label={`Đủ hàng tồn tại chỗ ${fmtQty(coverDays)} trên 30 ngày`}
                            >
                              <div
                                className={`h-full ${barColor}`}
                                style={{ width: `${coverPct}%` }}
                              />
                            </div>
                          </div>
                        </td>
                        <td
                          className="text-center whitespace-nowrap cursor-help"
                          title={riskTooltip}
                        >
                          <Badge variant={alert.risk_level.toLowerCase()} title={riskTooltip}>
                            {alert.risk_level}
                          </Badge>
                        </td>
                        <td
                          className="font-mono text-xs text-ink-2 max-w-[165px] whitespace-normal leading-snug"
                          title={buildActionTitle(alert)}
                        >
                          {formatOrderPlanCell(alert)}
                        </td>
                        <td className="text-right whitespace-nowrap">
                          {isViewer ? (
                            <span
                              className="font-mono text-ink-3 cursor-help"
                              title="Tài khoản Quan sát chỉ được xem"
                            >
                              —
                            </span>
                          ) : (isHigh || isMed) && alert.recommended_qty === 0 ? (
                            <span
                              className="inline-block max-w-[165px] whitespace-normal text-right text-[11px] leading-snug text-ink-3 cursor-help"
                              title={alert.qty_note || 'Không cần đặt · kiểm tra hàng đang về'}
                            >
                              Không cần đặt · kiểm tra hàng đang về
                            </span>
                          ) : isHigh ? (
                            <button
                              type="button"
                              onClick={() => openAgentModal(alert)}
                              title={buildActionTitle(alert)}
                              className="btn btn-primary px-2.5 py-1 text-xs"
                            >
                              <span>Lập đề xuất</span>
                            </button>
                          ) : isMed ? (
                            <button
                              type="button"
                              onClick={() => openAgentModal(alert)}
                              title={buildActionTitle(alert)}
                              className="btn btn-ghost px-2.5 py-1 text-xs"
                            >
                              <span>Lập đề xuất</span>
                            </button>
                          ) : (
                            <span className="font-mono text-ink-3">—</span>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>

      {/* Agent Run Modal from Dashboard */}
      <Modal
        isOpen={Boolean(selectedAlert)}
        onClose={closeAgentModal}
        title="Bàn điều phối Agent — Phân tích & In phiếu đề xuất nháp"
        maxWidthClass="max-w-3xl"
      >
        {selectedAlert && (
          <div className="space-y-4">
            <div className="p-3.5 rounded-sm bg-sunk/70 border border-rule flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-4">
                <div>
                  <span className="eyebrow block">Mã mặt hàng (SKU)</span>
                  <span className="text-sm font-mono font-bold text-ink">
                    {selectedAlert.sku_code}
                  </span>
                </div>
                <div className="pl-4 border-l border-rule">
                  <span className="eyebrow block">Cửa hàng</span>
                  <span className="text-sm font-mono font-semibold text-ink">
                    {selectedAlert.location_code}
                  </span>
                </div>
                <div className="pl-4 border-l border-rule">
                  <span className="eyebrow block">Tổng tồn / Đủ bán tại chỗ</span>
                  <span className="text-sm font-mono font-semibold text-high tabular-nums">
                    {selectedAlert.net_inventory ?? selectedAlert.on_hand} đv ({fmtQty(selectedAlert.days_of_cover)} ngày)
                  </span>
                </div>
              </div>
              <Badge
                variant={selectedAlert.risk_level.toLowerCase()}
                title={selectedAlert.risk_reason?.text || selectedAlert.risk_level}
              >
                {selectedAlert.risk_level}
              </Badge>
            </div>

            <form onSubmit={handleRunAgent} className="space-y-3">
              <div>
                <label htmlFor="agent-modal-prompt" className="label">
                  Lệnh giao cho AI Procurement Agent
                </label>
                <textarea
                  id="agent-modal-prompt"
                  rows={2}
                  value={agentPrompt}
                  onChange={(e) => setAgentPrompt(e.target.value)}
                  disabled={agentMutation.isPending}
                  className="field font-sans"
                />
              </div>

              <div className="flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={closeAgentModal}
                  disabled={agentMutation.isPending}
                  className="btn btn-ghost"
                >
                  Đóng
                </button>
                <button
                  type="submit"
                  disabled={agentMutation.isPending}
                  className="btn btn-primary"
                >
                  {agentMutation.isPending ? (
                    <Spinner size="sm" className="border-card/30 border-t-card" />
                  ) : (
                    <Bot className="w-4 h-4" />
                  )}
                  <span>{agentMutation.isPending ? 'Đang chạy Agent…' : 'Chạy Agent'}</span>
                </button>
              </div>
            </form>

            {agentMutation.isPending && <ToolTimeline mode="pending" compact />}

            {agentResult && (
              <div className="space-y-4 pt-2 border-t border-rule">
                <RunSlip
                  run={agentResult}
                  compact
                  onOpenRequest={handleOpenRequestFromSlip}
                  onRetry={() => agentMutation.mutate(agentPrompt.trim())}
                />
                <ToolTimeline
                  mode="done"
                  compact
                  status={agentResult.status}
                  toolCalls={agentResult.tool_calls}
                />
              </div>
            )}
          </div>
        )}
      </Modal>
    </div>
  )
}

export default Dashboard
