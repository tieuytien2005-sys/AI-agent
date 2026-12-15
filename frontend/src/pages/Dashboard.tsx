import React, { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { AlertTriangle, Bot, CheckCircle2, FilterX, RefreshCw, Store } from 'lucide-react'
import { scanAlerts } from '../api/alerts'
import { listStoreConnections, resolveStoreDataDate } from '../api/ingest'
import { getDashboardSeries, getStoreSummary, rescanAlerts } from '../api/settings'
import { getBusinessDate } from '../api/system'
import { runAgent } from '../api/agent'
import Badge from '../components/Badge'
import Modal from '../components/Modal'
import PageHeader from '../components/PageHeader'
import RunSlip from '../components/RunSlip'
import Spinner from '../components/Spinner'
import ToolTimeline from '../components/ToolTimeline'
import {
  fmtBizDate,
  fmtNumber,
  fmtQty,
  fmtVnShortTime,
  getSeriesBadges,
  SERIES_LEGEND_TEXT,
} from '../components/format'
import { useAuthStore } from '../store/authStore'
import type { AgentRun, DashboardSeriesItem } from '../types'

const STORAGE_STORE_KEY = 'procurement.dashboard.selected_store'
const STORAGE_SCOPE_KEY = 'procurement.dashboard.scope'

const RISK_LABEL_MAP: Record<string, string> = {
  HIGH: 'Cao',
  MEDIUM: 'Trung bình',
  LOW: 'Thấp',
}

const HIGH_RULE_FULL = 'TỔNG TỒN ≤ ROP HOẶC TỒN TẠI KHO < 2 NGÀY · ĐẶT HÀNG NGAY'

function readStoredString(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function writeStoredString(key: string, val: string): void {
  try {
    window.localStorage.setItem(key, val)
  } catch {
    // Bỏ qua nếu trình duyệt chặn localStorage
  }
}

function buildRopTooltip(item: DashboardSeriesItem): string | undefined {
  if (item.reorder_point === undefined || item.reorder_point === null) return undefined
  const ropTxt = fmtQty(item.reorder_point)
  let base: string
  if (
    item.lead_time_days !== undefined &&
    item.lead_time_days !== null &&
    item.mean_total_lead !== undefined &&
    item.mean_total_lead !== null &&
    item.safety_stock !== undefined &&
    item.safety_stock !== null
  ) {
    base = `ROP ${ropTxt} = nhu cầu ${item.lead_time_days} ngày chờ hàng ${fmtQty(item.mean_total_lead)} + tồn an toàn ${fmtQty(item.safety_stock)}`
  } else if (item.safety_stock !== undefined && item.safety_stock !== null) {
    base = `ROP ${ropTxt} (tồn an toàn ${fmtQty(item.safety_stock)})`
  } else {
    base = `Điểm đặt hàng lại (ROP): ${ropTxt} đv`
  }

  const rec = item.recommended_option
  const ltSrc = item.lead_time_source
  if (rec) {
    const supName = rec.supplier_name || rec.supplier_code
    if (rec.option_type === 'DEFAULT_FALLBACK' || ltSrc?.source === 'POLICY_FALLBACK') {
      const supPart = supName ? ` · thời gian giao theo ${supName}` : ''
      return `${base}${supPart} (theo chính sách tồn kho, NCC mặc định không có báo giá hiệu lực)`
    }
    if (supName) {
      const lt = rec.lead_time_days ?? item.lead_time_days
      const ltPart = lt !== undefined && lt !== null ? `, giao ${lt} ngày` : ''
      const quotePart = rec.quote_id ? `, báo giá #${rec.quote_id}` : ''
      const urgPart = rec.recommendation_basis === 'URGENCY' ? ' (khẩn cấp)' : ''
      let text = `${base} · theo phương án khuyến nghị ${supName}${ltPart}${quotePart}${urgPart}`
      const defSup = item.default_supplier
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

function buildRiskTooltip(
  item: DashboardSeriesItem,
  excessMediumDays: number,
  excessHighDays: number
): string {
  if (item.alert_type === 'NONE') {
    if (!item.has_inventory) return 'Chưa có dòng tồn kho trong hệ thống'
    return 'Mức tồn kho nằm trong vùng an toàn'
  }
  if (item.alert_type === 'EXCESS') {
    const net = item.net_inventory ?? item.on_hand ?? 0
    const thresh = item.risk_level === 'HIGH' ? excessHighDays : excessMediumDays
    if (item.days_of_supply !== undefined && item.days_of_supply !== null) {
      const dosTxt = item.days_of_supply_display || fmtQty(item.days_of_supply)
      const outTxt =
        item.order_up_to !== undefined && item.order_up_to !== null
          ? fmtQty(item.order_up_to)
          : '0'
      return `Dư: tổng tồn ${net} đv đủ bán ${dosTxt} ngày (ngưỡng ${thresh} ngày), vượt mức cần có ${outTxt} đv`
    }
    return item.risk_reason?.text || `Dư: tổng tồn ${net} đv (ngưỡng ${thresh} ngày)`
  }
  return item.risk_reason?.text || item.risk_level
}

function buildActionTitle(item: DashboardSeriesItem): string | undefined {
  if (item.alert_type === 'NONE') return undefined
  if (item.alert_type === 'EXCESS') return item.suggested_action || undefined
  const qty = item.recommended_qty
  if (qty === undefined || qty === null || qty <= 0) return undefined
  const rec = item.recommended_option
  const supName = rec?.supplier_name || rec?.supplier_code || item.lead_time_source?.supplier_name
  const lt = rec?.lead_time_days ?? item.lead_time_days
  if (supName && lt !== undefined && lt !== null) {
    return `Lập phiếu ${qty} đv · ${supName}, giao ${lt} ngày`
  }
  if (supName) {
    return `Lập phiếu ${qty} đv · ${supName}`
  }
  return `Lập phiếu ${qty} đv`
}

function formatOrderPlanCell(item: DashboardSeriesItem): string {
  if (item.alert_type !== 'SHORTAGE') return '—'
  const qty = item.recommended_qty
  if (qty === undefined || qty === null || qty <= 0) return '—'
  const supName =
    item.recommended_option?.supplier_name ||
    item.recommended_option?.supplier_code ||
    item.lead_time_source?.supplier_name
  return supName ? `${qty} đv · ${supName}` : `${qty} đv`
}

export const Dashboard: React.FC = () => {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { user } = useAuthStore()
  const isViewer = user?.role === 'VIEWER'
  const isAdmin = user?.role === 'ADMIN'

  // Đọc ưu tiên từ localStorage (bọc try/catch); nếu chưa có sẽ áp mặc định display.* khi storeSummary tải xong
  const [selectedStore, setSelectedStore] = useState<string | null>(() => {
    const raw = readStoredString(STORAGE_STORE_KEY)
    if (raw === null || raw === '' || raw === '__ALL__') return null
    return raw
  })
  const [hasStoredStorePref] = useState<boolean>(() => readStoredString(STORAGE_STORE_KEY) !== null)

  const [scope, setScope] = useState<'ALERTS' | 'ALL'>(() => {
    const raw = readStoredString(STORAGE_SCOPE_KEY)
    return raw === 'ALL' ? 'ALL' : 'ALERTS'
  })
  const [hasStoredScopePref] = useState<boolean>(() => readStoredString(STORAGE_SCOPE_KEY) !== null)
  const [defaultsApplied, setDefaultsApplied] = useState(false)

  const [riskFilter, setRiskFilter] = useState<'ALL' | 'HIGH' | 'MEDIUM' | 'LOW'>('ALL')
  const [typeFilter, setTypeFilter] = useState<'ALL' | 'SHORTAGE' | 'EXCESS'>('ALL')
  const [selectedAlert, setSelectedAlert] = useState<DashboardSeriesItem | null>(null)
  const [agentPrompt, setAgentPrompt] = useState('')
  const [agentResult, setAgentResult] = useState<AgentRun | null>(null)

  const { data: storeSummary } = useQuery({
    queryKey: ['dashboard-store-summary'],
    queryFn: getStoreSummary,
  })

  const { data: bizCtx } = useQuery({
    queryKey: ['business-date'],
    queryFn: getBusinessDate,
    staleTime: 5 * 60_000,
  })

  const { data: ingestStoresResp } = useQuery({
    queryKey: ['ingest-stores'],
    queryFn: listStoreConnections,
    enabled: isAdmin,
    refetchInterval: (query) => (query.state.data?.enabled === false ? false : 15_000),
    refetchIntervalInBackground: false,
  })

  const ingestSummary = useMemo(() => {
    if (!isAdmin || ingestStoresResp?.enabled !== true) return null
    const items = ingestStoresResp.items ?? []
    let latestPushAt: string | null = null
    let latestDataDate: string | null = null
    for (const s of items) {
      if (s.last_push_at && (!latestPushAt || s.last_push_at > latestPushAt)) {
        latestPushAt = s.last_push_at
      }
      if (s.last_data_date && (!latestDataDate || s.last_data_date > latestDataDate)) {
        latestDataDate = s.last_data_date
      }
    }
    const laggingStores = items.filter((s) => s.status === 'LAGGING')
    return { latestPushAt, latestDataDate, laggingStores }
  }, [isAdmin, ingestStoresResp])

  useEffect(() => {
    if (!storeSummary || defaultsApplied) return
    if (!hasStoredStorePref) {
      const defStore = storeSummary.display_defaults?.dashboard_default_store || null
      setSelectedStore(defStore)
    }
    if (!hasStoredScopePref) {
      const defScope =
        String(storeSummary.display_defaults?.dashboard_default_scope || 'ALERTS').toUpperCase() ===
        'ALL'
          ? 'ALL'
          : 'ALERTS'
      setScope(defScope)
    }
    setDefaultsApplied(true)
  }, [storeSummary, defaultsApplied, hasStoredStorePref, hasStoredScopePref])

  const handleSelectStore = (storeCode: string | null) => {
    setSelectedStore(storeCode)
    writeStoredString(STORAGE_STORE_KEY, storeCode ?? '__ALL__')
  }

  const handleSelectScope = (nextScope: 'ALERTS' | 'ALL') => {
    setScope(nextScope)
    writeStoredString(STORAGE_SCOPE_KEY, nextScope)
    if (nextScope === 'ALL') {
      // Giữ bộ lọc hiện tại hoặc để người dùng thấy toàn bộ
    }
  }

  const {
    data: seriesResp,
    isLoading,
    isError,
  } = useQuery({
    queryKey: ['dashboard-series', selectedStore ?? 'ALL', scope],
    queryFn: () => getDashboardSeries({ location: selectedStore, scope }),
  })

  const seriesItems: DashboardSeriesItem[] = seriesResp?.items ?? []

  const refreshAllDashboard = () => {
    queryClient.invalidateQueries({ queryKey: ['dashboard-store-summary'] })
    queryClient.invalidateQueries({ queryKey: ['dashboard-series'] })
    queryClient.invalidateQueries({ queryKey: ['alerts'] })
    queryClient.invalidateQueries({ queryKey: ['series-state'] })
  }

  const scanMutation = useMutation({
    mutationFn: () => scanAlerts(),
    onSuccess: (res: any) => {
      const scanned = res?.data?.scanned ?? 30
      toast.success(`Đã quét lại toàn bộ ${scanned} SKU tồn kho!`)
      refreshAllDashboard()
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể quét cảnh báo tồn kho.'
      toast.error(typeof detail === 'string' ? detail : 'Có lỗi xảy ra khi quét cảnh báo!')
    },
  })

  const rescanMutation = useMutation({
    mutationFn: () => rescanAlerts(),
    onSuccess: (res: any) => {
      const scanned = res?.scanned ?? 30
      toast.success(`Đã quét lại ${scanned} SKU theo cấu hình phiên bản ${res?.settings_version ?? ''}!`)
      refreshAllDashboard()
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể quét lại cảnh báo.'
      toast.error(typeof detail === 'string' ? detail : 'Có lỗi xảy ra khi quét lại cảnh báo!')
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

  const thresholds = storeSummary?.thresholds ?? {
    excess_medium_days: 56,
    excess_high_days: 90,
    medium_rop_multiplier: 1.3,
    warning_rop_multiplier: 1.5,
  }
  const medRuleFull = `TỔNG TỒN ≤ ${fmtNumber(thresholds.medium_rop_multiplier ?? 1.3, 1)} × ROP HOẶC TỒN TẠI KHO ≤ SỐ NGÀY AN TOÀN · CẦN THEO DÕI`
  const lowRuleFull = `TỔNG TỒN ≤ ${fmtNumber(thresholds.warning_rop_multiplier, 1)} × ROP · SẮP CHẠM NGƯỠNG`
  const excessRuleFull = `đủ bán > ${thresholds.excess_medium_days} ngày (tính cả hàng đang về)`

  const alertsSettingsVersion =
    storeSummary?.alerts_settings_version ?? seriesResp?.alerts_settings_version ?? null
  const currentSettingsVersion =
    storeSummary?.current_settings_version ?? seriesResp?.current_settings_version ?? null
  const isAlertsStale =
    alertsSettingsVersion !== null &&
    currentSettingsVersion !== null &&
    alertsSettingsVersion < currentSettingsVersion

  const activeStoreCounts = useMemo(() => {
    if (storeSummary) {
      if (selectedStore) {
        const found = storeSummary.stores.find((s) => s.store_code === selectedStore)
        if (found) return found
      }
      return storeSummary.totals
    }
    return null
  }, [storeSummary, selectedStore])

  const openAlertItems = useMemo(
    () => seriesItems.filter((it) => it.alert_type === 'SHORTAGE' || it.alert_type === 'EXCESS'),
    [seriesItems]
  )
  const shortageItems = useMemo(
    () => openAlertItems.filter((it) => it.alert_type === 'SHORTAGE'),
    [openAlertItems]
  )
  const highItems = useMemo(
    () => shortageItems.filter((it) => it.risk_level === 'HIGH'),
    [shortageItems]
  )

  const highCount = activeStoreCounts?.high_count ?? highItems.length
  const mediumCount =
    activeStoreCounts?.medium_count ??
    shortageItems.filter((it) => it.risk_level === 'MEDIUM').length
  const lowCount =
    activeStoreCounts?.low_count ??
    shortageItems.filter((it) => it.risk_level === 'LOW').length
  const excessCount =
    activeStoreCounts?.excess_count ??
    openAlertItems.filter((it) => it.alert_type === 'EXCESS').length
  const shortageCount = highCount + mediumCount + lowCount
  const totalSeriesCount = storeSummary?.totals?.total_series || seriesItems.length || 30
  const mostUrgentAlert = highItems[0] || shortageItems[0]

  const toggleShortageRiskCard = (level: 'HIGH' | 'MEDIUM' | 'LOW') => {
    if (riskFilter === level && typeFilter === 'SHORTAGE') {
      setRiskFilter('ALL')
      setTypeFilter('ALL')
    } else {
      setTypeFilter('SHORTAGE')
      setRiskFilter(level)
    }
  }

  const toggleExcessCard = () => {
    if (typeFilter === 'EXCESS' && riskFilter === 'ALL') {
      setTypeFilter('ALL')
    } else {
      setTypeFilter('EXCESS')
      setRiskFilter('ALL')
    }
  }

  const filteredItems = useMemo(() => {
    return seriesItems.filter((item) => {
      if (riskFilter !== 'ALL' && item.risk_level !== riskFilter) return false
      if (typeFilter === 'SHORTAGE' && item.alert_type !== 'SHORTAGE') return false
      if (typeFilter === 'EXCESS' && item.alert_type !== 'EXCESS') return false
      return true
    })
  }, [seriesItems, riskFilter, typeFilter])

  const openAgentModal = (item: DashboardSeriesItem) => {
    setSelectedAlert(item)
    setAgentResult(null)
    setAgentPrompt(
      `Phân tích rủi ro tồn kho cho SKU ${item.sku_code} tại kho ${item.location_code} và tạo đề xuất mua hàng.`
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
        eyebrow={`Sổ cái giám sát rủi ro tồn kho · ${totalSeriesCount} chuỗi SKU`}
        title="Bảng cân đối tồn kho và Cảnh báo tồn kho (thiếu / dư)"
        description="Theo dõi tổng tồn (tại kho + đang về) so với điểm đặt hàng lại (ROP) và số ngày đủ bán dựa trên dự báo nhu cầu 28 ngày."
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
            <span>{scanMutation.isPending ? 'Đang quét tồn kho…' : 'Quét lại tồn kho'}</span>
          </button>
        }
      />

      {/* Dòng trạng thái kết nối cửa hàng & cảnh báo chậm dữ liệu (5B B3, chỉ ADMIN & khi bật 5A) */}
      {ingestSummary && (
        <div className="space-y-2.5">
          <div
            data-testid="dashboard-ingest-status"
            className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2 rounded-sm border border-rule bg-sunk/45 font-mono text-xs text-ink-2"
          >
            <span>
              Dữ liệu cửa hàng cập nhật tự động · lần gửi cuối{' '}
              <strong className="text-ink tabular-nums">
                {ingestSummary.latestPushAt ? fmtVnShortTime(ingestSummary.latestPushAt) : 'chưa có'}
              </strong>{' '}
              · dữ liệu đến ngày{' '}
              <strong className="text-ink tabular-nums">
                {ingestSummary.latestDataDate
                  ? fmtBizDate(ingestSummary.latestDataDate)
                  : bizCtx?.business_date
                    ? fmtBizDate(bizCtx.business_date)
                    : '—'}
              </strong>
            </span>
            <Link
              to="/stores"
              data-testid="dashboard-ingest-link"
              className="text-brand font-semibold hover:underline underline-offset-2 shrink-0"
            >
              Xem kết nối cửa hàng
            </Link>
          </div>

          {ingestSummary.laggingStores.length > 0 && (
            <div
              role="status"
              data-testid="dashboard-lagging-banner"
              className="px-4 py-3 rounded-sm border-2 border-med bg-med-soft/75 text-ink space-y-1.5"
            >
              {ingestSummary.laggingStores.map((st) => {
                const effDate = resolveStoreDataDate(
                  st,
                  ingestSummary.latestDataDate,
                  bizCtx?.business_date
                )
                return (
                  <div
                    key={st.location_id}
                    className="flex items-start gap-2.5 text-xs sm:text-sm font-medium"
                  >
                    <AlertTriangle className="w-4 h-4 text-med shrink-0 mt-0.5" />
                    <span>
                      <strong className="font-mono">{st.store_code}</strong> chậm dữ liệu{' '}
                      <strong className="font-mono tabular-nums">{st.lag_days ?? 0}</strong> ngày
                      (dữ liệu đến{' '}
                      <strong className="font-mono tabular-nums">{fmtBizDate(effDate)}</strong>).
                      Dự báo và cảnh báo của cửa hàng này dựa trên dữ liệu cũ; hệ thống sẽ tự huấn
                      luyện lại khi cửa hàng gửi bù.
                    </span>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      )}

      {/* Stale Alerts Banner (F3) */}
      {isAlertsStale && (
        <div
          role="status"
          data-testid="stale-alerts-banner"
          className="px-4 py-3 rounded-sm border-2 border-med bg-med-soft/75 text-ink flex flex-wrap items-center justify-between gap-3"
        >
          <div className="flex items-center gap-2.5 text-xs sm:text-sm font-medium min-w-0">
            <AlertTriangle className="w-4 h-4 text-med shrink-0" />
            <span>
              Cảnh báo đang tính theo cấu hình phiên bản{' '}
              <strong className="font-mono">{alertsSettingsVersion}</strong>; cấu hình hiện tại là{' '}
              <strong className="font-mono">{currentSettingsVersion}</strong>.
            </span>
          </div>
          {isAdmin && (
            <button
              type="button"
              disabled={rescanMutation.isPending}
              onClick={() => rescanMutation.mutate()}
              className="btn btn-primary btn-sm shrink-0"
            >
              {rescanMutation.isPending ? (
                <Spinner size="sm" className="border-card/30 border-t-card" />
              ) : (
                <RefreshCw className="w-3.5 h-3.5" />
              )}
              <span>Quét lại ngay</span>
            </button>
          )}
        </div>
      )}

      {/* Store Summary Cards Strip (F3) */}
      {storeSummary && storeSummary.stores.length > 0 && (
        <section aria-label="Tổng hợp theo cửa hàng" className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className="eyebrow flex items-center gap-1.5">
              <Store className="w-3.5 h-3.5" />
              <span>Lọc theo cửa hàng</span>
            </span>
            {selectedStore && (
              <span className="font-mono text-[11px] text-brand font-semibold">
                Đang xem cửa hàng {selectedStore}
              </span>
            )}
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
            {/* Tất cả cửa hàng */}
            <button
              type="button"
              data-testid="store-card-ALL"
              aria-pressed={selectedStore === null}
              onClick={() => handleSelectStore(null)}
              className={`text-left card p-3.5 transition-all flex flex-col justify-between gap-2 ${
                selectedStore === null
                  ? 'ring-2 ring-ink bg-brand-soft/45 border-brand shadow-stamp'
                  : 'hover:bg-sunk/55'
              }`}
            >
              <div className="flex items-baseline justify-between gap-2">
                <div className="min-w-0">
                  <div className="font-mono text-xs font-bold text-ink">Tất cả cửa hàng</div>
                  <div className="text-[11px] text-ink-3 truncate">
                    {storeSummary.stores.length} kho hoạt động
                  </div>
                </div>
                <span className="font-mono text-xs font-semibold text-ink tabular-nums shrink-0">
                  {storeSummary.totals.total_series} SKU
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 font-mono text-[11px] tabular-nums">
                <span className="text-high font-semibold">Cao: {storeSummary.totals.high_count}</span>
                <span className="text-med font-semibold">TB: {storeSummary.totals.medium_count}</span>
                <span className="text-brand font-semibold">Dư: {storeSummary.totals.excess_count}</span>
              </div>
              <div className="font-mono text-[10px] text-ink-3 tabular-nums">
                Dự báo ĐG / Chưa tồn: {storeSummary.totals.special_state_count}
              </div>
            </button>

            {storeSummary.stores.map((st) => {
              const active = selectedStore === st.store_code
              return (
                <button
                  key={st.location_id}
                  type="button"
                  data-testid={`store-card-${st.store_code}`}
                  aria-pressed={active}
                  onClick={() => handleSelectStore(st.store_code)}
                  className={`text-left card p-3.5 transition-all flex flex-col justify-between gap-2 ${
                    active
                      ? 'ring-2 ring-ink bg-brand-soft/45 border-brand shadow-stamp'
                      : 'hover:bg-sunk/55'
                  }`}
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <div className="min-w-0">
                      <div className="font-mono text-xs font-bold text-ink">{st.store_code}</div>
                      <div className="text-[11px] text-ink-2 truncate" title={st.store_name}>
                        {st.store_name}
                      </div>
                    </div>
                    <span className="font-mono text-xs font-semibold text-ink tabular-nums shrink-0">
                      {st.total_series} SKU
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 font-mono text-[11px] tabular-nums">
                    <span className="text-high font-semibold">Cao: {st.high_count}</span>
                    <span className="text-med font-semibold">TB: {st.medium_count}</span>
                    <span className="text-brand font-semibold">Dư: {st.excess_count}</span>
                  </div>
                  <div className="font-mono text-[10px] text-ink-3 tabular-nums">
                    Dự báo ĐG / Chưa tồn: {st.special_state_count}
                  </div>
                </button>
              )
            })}
          </div>
        </section>
      )}

      {/* 4 Risk Cards: 3 shortage cards (Cao/Trung bình/Thấp) + 1 excess card (Dư hàng) */}
      <section
        aria-label="Tóm tắt mức độ rủi ro"
        className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4"
      >
        {/* HIGH Risk card */}
        <button
          type="button"
          title={HIGH_RULE_FULL}
          onClick={() => toggleShortageRiskCard('HIGH')}
          aria-pressed={riskFilter === 'HIGH' && typeFilter === 'SHORTAGE'}
          className={`text-left card p-4 sm:p-5 transition-all border-l-4 border-l-high flex flex-col justify-between ${
            riskFilter === 'HIGH' && typeFilter === 'SHORTAGE'
              ? 'ring-2 ring-ink bg-high-soft/45 shadow-stamp'
              : 'hover:bg-high-soft/25'
          }`}
        >
          <div>
            <div className="flex items-start justify-between gap-2">
              <span className="font-mono text-[10px] font-semibold tracking-wide text-high uppercase leading-snug">
                {HIGH_RULE_FULL}
              </span>
              <Badge variant="high" title={HIGH_RULE_FULL} className="shrink-0">
                HIGH
              </Badge>
            </div>
            <h2 className="font-display text-base font-semibold text-ink mt-1.5 whitespace-nowrap">
              Nguy cơ đứt hàng cao
            </h2>
          </div>

          <div className="mt-4 flex items-end justify-between gap-3">
            <span
              data-testid="risk-count-HIGH"
              className="font-display text-3xl sm:text-4xl font-bold text-high tabular-nums leading-none shrink-0"
            >
              {isLoading && !activeStoreCounts ? '—' : highCount}
            </span>
            <div className="text-right space-y-0.5 min-w-0">
              {mostUrgentAlert && mostUrgentAlert.risk_level === 'HIGH' && (
                <div
                  className="font-mono text-[11px] text-ink truncate"
                  title={`${mostUrgentAlert.sku_code} @ ${mostUrgentAlert.location_code} (${fmtQty(mostUrgentAlert.days_of_cover)} ngày)`}
                >
                  <strong className="text-high font-bold">{mostUrgentAlert.sku_code}</strong>{' '}
                  <span>({fmtQty(mostUrgentAlert.days_of_cover)} ngày)</span>
                </div>
              )}
              <div className="font-mono text-[11px] text-ink-3 whitespace-nowrap">
                {riskFilter === 'HIGH' && typeFilter === 'SHORTAGE'
                  ? 'Đang lọc · Bỏ lọc'
                  : 'Đặt hàng ngay'}
              </div>
            </div>
          </div>
        </button>

        {/* MEDIUM Risk card */}
        <button
          type="button"
          title={medRuleFull}
          onClick={() => toggleShortageRiskCard('MEDIUM')}
          aria-pressed={riskFilter === 'MEDIUM' && typeFilter === 'SHORTAGE'}
          className={`text-left card p-4 sm:p-5 transition-all border-l-4 border-l-med flex flex-col justify-between ${
            riskFilter === 'MEDIUM' && typeFilter === 'SHORTAGE'
              ? 'ring-2 ring-ink bg-med-soft/55 shadow-stamp'
              : 'hover:bg-med-soft/30'
          }`}
        >
          <div>
            <div className="flex items-start justify-between gap-2">
              <span className="font-mono text-[10px] font-semibold tracking-wide text-med uppercase leading-snug">
                {medRuleFull}
              </span>
              <Badge variant="medium" title={medRuleFull} className="shrink-0">
                MEDIUM
              </Badge>
            </div>
            <h2 className="font-display text-base font-semibold text-ink mt-1.5 whitespace-nowrap">
              Rủi ro trung bình
            </h2>
          </div>

          <div className="mt-4 flex items-baseline justify-between gap-2">
            <span
              data-testid="risk-count-MEDIUM"
              className="font-display text-3xl sm:text-4xl font-bold text-med tabular-nums leading-none"
            >
              {isLoading && !activeStoreCounts ? '—' : mediumCount}
            </span>
            <span className="font-mono text-[11px] text-ink-3 whitespace-nowrap">
              {riskFilter === 'MEDIUM' && typeFilter === 'SHORTAGE'
                ? 'Đang lọc · Bỏ lọc'
                : 'Cần theo dõi'}
            </span>
          </div>
        </button>

        {/* LOW Risk card */}
        <button
          type="button"
          title={lowRuleFull}
          onClick={() => toggleShortageRiskCard('LOW')}
          aria-pressed={riskFilter === 'LOW' && typeFilter === 'SHORTAGE'}
          className={`text-left card p-4 sm:p-5 transition-all border-l-4 border-l-low flex flex-col justify-between ${
            riskFilter === 'LOW' && typeFilter === 'SHORTAGE'
              ? 'ring-2 ring-ink bg-low-soft/55 shadow-stamp'
              : 'hover:bg-low-soft/30'
          }`}
        >
          <div>
            <div className="flex items-start justify-between gap-2">
              <span className="font-mono text-[10px] font-semibold tracking-wide text-low uppercase leading-snug">
                {lowRuleFull}
              </span>
              <Badge variant="low" title={lowRuleFull} className="shrink-0">
                LOW
              </Badge>
            </div>
            <h2 className="font-display text-base font-semibold text-ink mt-1.5 whitespace-nowrap">
              Rủi ro mức thấp
            </h2>
          </div>

          <div className="mt-4 flex items-baseline justify-between gap-2">
            <span
              data-testid="risk-count-LOW"
              className="font-display text-3xl sm:text-4xl font-bold text-low tabular-nums leading-none"
            >
              {isLoading && !activeStoreCounts ? '—' : lowCount}
            </span>
            <span className="font-mono text-[11px] text-ink-3 whitespace-nowrap">
              {riskFilter === 'LOW' && typeFilter === 'SHORTAGE'
                ? 'Đang lọc · Bỏ lọc'
                : 'Sắp chạm ngưỡng'}
            </span>
          </div>
        </button>

        {/* EXCESS card */}
        <button
          type="button"
          title={excessRuleFull}
          onClick={toggleExcessCard}
          aria-pressed={typeFilter === 'EXCESS'}
          className={`text-left card p-4 sm:p-5 transition-all border-l-4 border-l-brand flex flex-col justify-between ${
            typeFilter === 'EXCESS'
              ? 'ring-2 ring-ink bg-brand-soft/55 shadow-stamp'
              : 'hover:bg-brand-soft/30'
          }`}
        >
          <div>
            <div className="flex items-start justify-between gap-2">
              <span className="font-mono text-[10px] font-semibold tracking-wide text-brand leading-snug">
                {excessRuleFull}
              </span>
              <Badge variant="excess" title={excessRuleFull} className="shrink-0">
                EXCESS
              </Badge>
            </div>
            <h2 className="font-display text-base font-semibold text-ink mt-1.5 whitespace-nowrap">
              Dư hàng
            </h2>
          </div>

          <div className="mt-4 flex items-baseline justify-between gap-2">
            <span
              data-testid="risk-count-EXCESS"
              className="font-display text-3xl sm:text-4xl font-bold text-brand tabular-nums leading-none"
            >
              {isLoading && !activeStoreCounts ? '—' : excessCount}
            </span>
            <span className="font-mono text-[11px] text-ink-3 whitespace-nowrap">
              {typeFilter === 'EXCESS' ? 'Đang lọc · Bỏ lọc' : 'Không đặt thêm'}
            </span>
          </div>
        </button>
      </section>

      {/* Merged Ledger Section (ALERTS or ALL SKUs, no duplicate V16 table) */}
      <section className="card overflow-hidden">
        <div className="card-head">
          <div className="space-y-0.5 min-w-0">
            <div className="flex flex-wrap items-center gap-2.5">
              <h2 className="card-title">
                {scope === 'ALL'
                  ? 'Sổ cái toàn bộ chuỗi SKU'
                  : 'Sổ cái cảnh báo tồn kho đang mở'}
                {selectedStore ? ` · ${selectedStore}` : ''}
              </h2>
              <span
                data-testid="dashboard-series-count"
                className="font-mono text-xs text-ink-3 tabular-nums"
              >
                ({filteredItems.length} / {seriesItems.length} mặt hàng)
              </span>
            </div>
            <p className="text-xs text-ink-2">
              Tổng tồn = tồn tại kho + hàng đang về. Mức rủi ro xếp theo tổng tồn so với điểm đặt hàng lại (ROP).
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {/* Scope Switch: Chỉ SKU có cảnh báo / Tất cả SKU */}
            <div
              role="group"
              aria-label="Phạm vi hiển thị SKU"
              className="inline-flex rounded-sm border border-brand/50 bg-paper overflow-hidden font-mono text-xs"
            >
              <button
                type="button"
                data-testid="scope-btn-ALERTS"
                aria-pressed={scope === 'ALERTS'}
                onClick={() => handleSelectScope('ALERTS')}
                className={`px-2.5 py-1 transition-colors border-r border-brand/40 whitespace-nowrap ${
                  scope === 'ALERTS'
                    ? 'bg-brand text-card font-semibold'
                    : 'text-ink-2 hover:bg-sunk'
                }`}
              >
                Chỉ SKU có cảnh báo
              </button>
              <button
                type="button"
                data-testid="scope-btn-ALL"
                aria-pressed={scope === 'ALL'}
                onClick={() => handleSelectScope('ALL')}
                className={`px-2.5 py-1 transition-colors whitespace-nowrap ${
                  scope === 'ALL'
                    ? 'bg-brand text-card font-semibold'
                    : 'text-ink-2 hover:bg-sunk'
                }`}
              >
                Tất cả SKU
              </button>
            </div>

            {/* Type filter */}
            <div
              role="group"
              aria-label="Lọc theo loại cảnh báo"
              className="inline-flex rounded-sm border border-rule bg-paper overflow-hidden font-mono text-xs"
            >
              {(
                [
                  { key: 'ALL', label: `Tất cả (${seriesItems.length})` },
                  { key: 'SHORTAGE', label: `Thiếu hàng (${shortageCount})` },
                  { key: 'EXCESS', label: `Dư hàng (${excessCount})` },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  aria-pressed={typeFilter === opt.key}
                  onClick={() => {
                    setTypeFilter(opt.key)
                    if (opt.key === 'EXCESS') setRiskFilter('ALL')
                  }}
                  className={`px-2.5 py-1 transition-colors border-r last:border-r-0 border-rule whitespace-nowrap ${
                    typeFilter === opt.key
                      ? 'bg-ink text-card font-semibold'
                      : 'text-ink-2 hover:bg-sunk'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            {(riskFilter !== 'ALL' || typeFilter !== 'ALL') && (
              <button
                type="button"
                onClick={() => {
                  setRiskFilter('ALL')
                  setTypeFilter('ALL')
                }}
                className="btn btn-ghost btn-sm"
              >
                <FilterX className="w-3.5 h-3.5" />
                <span>
                  Bỏ lọc
                  {riskFilter !== 'ALL' ? ` (${RISK_LABEL_MAP[riskFilter] || riskFilter})` : ''}
                </span>
              </button>
            )}
          </div>
        </div>

        {isLoading ? (
          <div className="p-6 space-y-3" aria-live="polite">
            <div className="flex items-center gap-2.5 text-xs font-mono text-ink-2">
              <Spinner size="sm" />
              <span>Đang đọc sổ cái tồn kho từ máy chủ…</span>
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
                Kiểm tra kết nối máy chủ FastAPI hoặc bấm &ldquo;Quét lại tồn kho&rdquo; để đồng bộ lại dữ liệu.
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
        ) : filteredItems.length === 0 ? (
          <div className="p-10 text-center space-y-3">
            <CheckCircle2 className="w-6 h-6 text-low mx-auto" />
            <div className="space-y-1">
              <p className="font-display text-base font-semibold text-ink">
                {riskFilter === 'ALL' && typeFilter === 'ALL'
                  ? 'Không có mặt hàng nào khớp phạm vi đang chọn'
                  : typeFilter === 'EXCESS'
                    ? 'Không có mặt hàng nào đang dư hàng'
                    : typeFilter === 'SHORTAGE'
                      ? 'Không có mặt hàng nào đang thiếu hàng'
                      : `Không có mặt hàng nào ở mức rủi ro ${RISK_LABEL_MAP[riskFilter] || riskFilter}`}
              </p>
              <p className="text-xs text-ink-2 max-w-md mx-auto">
                {riskFilter === 'ALL' && typeFilter === 'ALL'
                  ? 'Thử chuyển sang "Tất cả SKU" hoặc chọn "Tất cả cửa hàng".'
                  : 'Bấm bỏ lọc để xem toàn bộ danh sách đang hiển thị.'}
              </p>
            </div>
            {(riskFilter !== 'ALL' || typeFilter !== 'ALL') && (
              <button
                type="button"
                onClick={() => {
                  setRiskFilter('ALL')
                  setTypeFilter('ALL')
                }}
                className="btn btn-ghost btn-sm"
              >
                <span>Xem tất cả ({seriesItems.length})</span>
              </button>
            )}
          </div>
        ) : (
          <>
            {/* 1. Mobile Card List (< 768px) */}
            <div className="md:hidden divide-y divide-rule">
              {filteredItems.map((item) => {
                const isSafe = item.alert_type === 'NONE'
                const isExcess = item.alert_type === 'EXCESS'
                const isHigh = item.risk_level === 'HIGH'
                const isMed = item.risk_level === 'MEDIUM'
                const coverDays = item.days_of_cover !== null && item.days_of_cover !== undefined ? Number(item.days_of_cover) : null
                const coverPct = coverDays !== null ? Math.max(4, Math.min(100, Math.round((coverDays / 30) * 100))) : 0
                const barColor = isHigh ? 'bg-high' : isMed ? 'bg-med' : 'bg-low'
                const textColor = isSafe
                  ? 'text-low font-semibold'
                  : isExcess
                    ? 'text-brand font-semibold'
                    : isHigh
                      ? 'text-high font-bold'
                      : isMed
                        ? 'text-med font-semibold'
                        : 'text-ink'
                const ropTxt =
                  item.reorder_point !== undefined && item.reorder_point !== null
                    ? fmtQty(item.reorder_point)
                    : '—'
                const netTxt =
                  item.net_inventory !== undefined && item.net_inventory !== null
                    ? String(item.net_inventory)
                    : '—'
                const hasOnOrder =
                  item.on_order !== undefined && item.on_order !== null && item.on_order > 0
                const riskTooltip = buildRiskTooltip(
                  item,
                  thresholds.excess_medium_days,
                  thresholds.excess_high_days
                )
                const ropTooltip = isExcess || isSafe ? riskTooltip : buildRopTooltip(item)
                const dosTxt =
                  item.days_of_supply_display ||
                  (item.days_of_supply !== undefined && item.days_of_supply !== null
                    ? fmtQty(item.days_of_supply)
                    : '—')

                return (
                  <div
                    key={`${item.product_id}-${item.location_id}`}
                    title={isExcess ? riskTooltip : undefined}
                    className={`p-4 space-y-3 ${
                      isHigh && !isExcess && !isSafe ? 'bg-high-soft/30 border-l-4 border-l-high' : ''
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="min-w-0 space-y-1">
                        <div className="flex items-center gap-2 min-w-0">
                          <span className="font-mono font-bold text-sm text-ink truncate">
                            {item.sku_code}
                          </span>
                          <span className="font-mono text-xs text-ink-2">
                            @ {item.location_code}
                          </span>
                        </div>
                        {getSeriesBadges(item).length > 0 && (
                          <div className="flex flex-wrap gap-1">
                            {getSeriesBadges(item).map((b, bi) => (
                              <Badge key={bi} variant={b.variant} title={b.title}>
                                {b.label}
                              </Badge>
                            ))}
                          </div>
                        )}
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        {isSafe ? (
                          <Badge variant={item.has_inventory ? 'ok' : 'unchecked'} title={riskTooltip}>
                            {item.has_inventory ? 'An toàn' : 'Chưa tồn'}
                          </Badge>
                        ) : (
                          <>
                            <Badge variant={isExcess ? 'excess' : 'shortage'} title={riskTooltip}>
                              {isExcess ? 'EXCESS' : 'SHORTAGE'}
                            </Badge>
                            <Badge variant={item.risk_level.toLowerCase()} title={riskTooltip}>
                              {item.risk_level}
                            </Badge>
                          </>
                        )}
                      </div>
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
                            {item.on_hand} tại kho + {item.on_order} đang về
                          </span>
                        )}
                      </div>
                      <div>
                        <span className="text-[10px] text-ink-3 block uppercase">
                          {isExcess ? 'Đủ bán' : 'Đủ hàng (tồn tại chỗ)'}
                        </span>
                        <span className={textColor}>
                          {isExcess
                            ? `${dosTxt} ngày`
                            : coverDays !== null
                              ? `${fmtQty(coverDays)} ngày`
                              : '—'}
                        </span>
                      </div>
                    </div>

                    {!isExcess && !isSafe && coverDays !== null && (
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
                    )}

                    {isSafe ? null : isExcess ? (
                      <div className="text-xs text-ink-2" title={riskTooltip}>
                        <span className="font-mono text-ink-3">— </span>
                        <span>{item.suggested_action || 'không đặt thêm'}</span>
                      </div>
                    ) : isViewer ? (
                      <div className="text-right">
                        <span
                          className="font-mono text-xs text-ink-3 cursor-help"
                          title="Tài khoản Quan sát chỉ được xem"
                        >
                          —
                        </span>
                      </div>
                    ) : (isHigh || isMed) && item.recommended_qty === 0 ? (
                      <p
                        className="text-xs text-ink-3 cursor-help"
                        title={item.qty_note || 'Không cần đặt · kiểm tra hàng đang về'}
                      >
                        Không cần đặt · kiểm tra hàng đang về
                      </p>
                    ) : isHigh || isMed ? (
                      <button
                        type="button"
                        onClick={() => openAgentModal(item)}
                        title={buildActionTitle(item)}
                        className={`btn w-full ${
                          isHigh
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

            {/* 2. Compact Table for md to <xl (1024px fits cleanly without clipping) */}
            <div className="hidden md:block xl:hidden">
              <table className="ledger [&_th]:px-2 [&_td]:px-2">
                <thead>
                  <tr>
                    <th>SKU</th>
                    <th className="text-center">Loại</th>
                    <th className="text-right">Tổng tồn / ROP (đv)</th>
                    <th className="w-28" title="Đủ hàng tại chỗ (Thiếu) hoặc đủ bán tổng tồn (Dư)">
                      Đủ hàng / Đủ bán
                    </th>
                    <th className="text-center">Mức</th>
                    <th className="text-right">Hành động</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredItems.map((item) => {
                    const isSafe = item.alert_type === 'NONE'
                    const isExcess = item.alert_type === 'EXCESS'
                    const isHigh = item.risk_level === 'HIGH'
                    const isMed = item.risk_level === 'MEDIUM'
                    const coverDays = item.days_of_cover !== null && item.days_of_cover !== undefined ? Number(item.days_of_cover) : null
                    const coverPct = coverDays !== null ? Math.max(4, Math.min(100, Math.round((coverDays / 30) * 100))) : 0
                    const barColor = isHigh ? 'bg-high' : isMed ? 'bg-med' : 'bg-low'
                    const textColor = isSafe
                      ? 'text-low font-semibold'
                      : isExcess
                        ? 'text-brand font-semibold'
                        : isHigh
                          ? 'text-high font-bold'
                          : isMed
                            ? 'text-med font-semibold'
                            : 'text-ink'
                    const ropTxt =
                      item.reorder_point !== undefined && item.reorder_point !== null
                        ? fmtQty(item.reorder_point)
                        : '—'
                    const netTxt =
                      item.net_inventory !== undefined && item.net_inventory !== null
                        ? String(item.net_inventory)
                        : '—'
                    const hasOnOrder =
                      item.on_order !== undefined && item.on_order !== null && item.on_order > 0
                    const riskTooltip = buildRiskTooltip(
                      item,
                      thresholds.excess_medium_days,
                      thresholds.excess_high_days
                    )
                    const ropTooltip = isExcess || isSafe ? riskTooltip : buildRopTooltip(item)
                    const dosTxt =
                      item.days_of_supply_display ||
                      (item.days_of_supply !== undefined && item.days_of_supply !== null
                        ? fmtQty(item.days_of_supply)
                        : '—')

                    return (
                      <tr
                        key={`${item.product_id}-${item.location_id}`}
                        title={isExcess ? riskTooltip : undefined}
                        className={
                          isHigh && !isExcess && !isSafe
                            ? 'bg-high-soft/35 hover:bg-high-soft/55 border-l-4 border-l-high'
                            : ''
                        }
                      >
                        <td className="py-2.5">
                          <div className="font-mono text-xs font-semibold text-ink whitespace-nowrap">
                            {item.sku_code}
                          </div>
                          <div className="font-mono text-[11px] text-ink-3 whitespace-nowrap">
                            {item.location_code}
                          </div>
                          {getSeriesBadges(item).length > 0 && (
                            <div className="flex flex-wrap gap-1 mt-1">
                              {getSeriesBadges(item).map((b, bi) => (
                                <Badge key={bi} variant={b.variant} title={b.title}>
                                  {b.label}
                                </Badge>
                              ))}
                            </div>
                          )}
                        </td>
                        <td className="py-2.5 text-center whitespace-nowrap" title={riskTooltip}>
                          {isSafe ? (
                            <Badge variant={item.has_inventory ? 'ok' : 'unchecked'} title={riskTooltip}>
                              {item.has_inventory ? 'An toàn' : 'Chưa tồn'}
                            </Badge>
                          ) : (
                            <Badge variant={isExcess ? 'excess' : 'shortage'} title={riskTooltip}>
                              {isExcess ? 'EXCESS' : 'SHORTAGE'}
                            </Badge>
                          )}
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
                              {item.on_hand} tại kho + {item.on_order} đang về
                            </div>
                          )}
                        </td>
                        <td className="py-2.5" title={isExcess ? riskTooltip : undefined}>
                          {isExcess ? (
                            <div className="space-y-0.5">
                              <div className={`font-mono text-xs tabular-nums ${textColor}`}>
                                {dosTxt} ngày
                              </div>
                              {hasOnOrder && (
                                <div className="font-mono text-[10px] text-ink-3">tính cả đang về</div>
                              )}
                            </div>
                          ) : isSafe ? (
                            <div className={`font-mono text-xs tabular-nums ${textColor}`}>
                              {coverDays !== null ? `${fmtQty(coverDays)} ngày` : '—'}
                            </div>
                          ) : (
                            <div className="space-y-1">
                              <div className={`font-mono text-xs tabular-nums ${textColor}`}>
                                {coverDays !== null ? `${fmtQty(coverDays)} ngày` : '—'}
                              </div>
                              {coverDays !== null && (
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
                              )}
                            </div>
                          )}
                        </td>
                        <td
                          className="py-2.5 text-center whitespace-nowrap cursor-help"
                          title={riskTooltip}
                        >
                          {isSafe ? (
                            <span className="font-mono text-xs text-ink-3">—</span>
                          ) : (
                            <Badge variant={item.risk_level.toLowerCase()} title={riskTooltip}>
                              {item.risk_level}
                            </Badge>
                          )}
                        </td>
                        <td className="py-2.5 text-right whitespace-nowrap">
                          {isSafe ? (
                            <span className="font-mono text-ink-3">—</span>
                          ) : isExcess ? (
                            <span
                              className="inline-block max-w-[165px] whitespace-normal text-right text-[11px] leading-snug text-ink-2 cursor-help"
                              title={riskTooltip}
                            >
                              <span className="font-mono text-ink-3">— </span>
                              {item.suggested_action || 'không đặt thêm'}
                            </span>
                          ) : isViewer ? (
                            <span
                              className="font-mono text-ink-3 cursor-help"
                              title="Tài khoản Quan sát chỉ được xem"
                            >
                              —
                            </span>
                          ) : (isHigh || isMed) && item.recommended_qty === 0 ? (
                            <span
                              className="inline-block max-w-[140px] whitespace-normal text-right text-[11px] leading-snug text-ink-3 cursor-help"
                              title={item.qty_note || 'Không cần đặt · kiểm tra hàng đang về'}
                            >
                              Không cần đặt · kiểm tra hàng đang về
                            </span>
                          ) : isHigh ? (
                            <button
                              type="button"
                              onClick={() => openAgentModal(item)}
                              title={buildActionTitle(item)}
                              className="btn btn-primary px-2.5 py-1 text-xs"
                            >
                              <span>Lập đề xuất</span>
                            </button>
                          ) : isMed ? (
                            <button
                              type="button"
                              onClick={() => openAgentModal(item)}
                              title={buildActionTitle(item)}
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

            {/* 3. Full Desktop Table (>= 1280px xl) */}
            <div className="hidden xl:block">
              <table className="ledger [&_th]:px-1.5 [&_td]:px-1.5">
                <thead>
                  <tr>
                    <th>Mã SKU</th>
                    <th>Cửa hàng</th>
                    <th className="text-center">Loại</th>
                    <th className="text-right">Tồn kho</th>
                    <th className="text-right">Đang về</th>
                    <th className="text-right">Tổng tồn</th>
                    <th className="text-right !whitespace-normal leading-tight max-w-[92px]">
                      Điểm đặt hàng (ROP)
                    </th>
                    <th className="w-32 !whitespace-normal leading-tight">
                      Đủ hàng / Đủ bán
                    </th>
                    <th className="text-center">Mức rủi ro</th>
                    <th className="max-w-[148px]">Đặt theo</th>
                    <th className="text-right">Hành động</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredItems.map((item) => {
                    const isSafe = item.alert_type === 'NONE'
                    const isExcess = item.alert_type === 'EXCESS'
                    const isHigh = item.risk_level === 'HIGH'
                    const isMed = item.risk_level === 'MEDIUM'
                    const coverDays = item.days_of_cover !== null && item.days_of_cover !== undefined ? Number(item.days_of_cover) : null
                    const coverPct = coverDays !== null ? Math.max(4, Math.min(100, Math.round((coverDays / 30) * 100))) : 0
                    const barColor = isHigh ? 'bg-high' : isMed ? 'bg-med' : 'bg-low'
                    const textColor = isSafe
                      ? 'text-low font-semibold'
                      : isExcess
                        ? 'text-brand font-semibold'
                        : isHigh
                          ? 'text-high font-bold'
                          : isMed
                            ? 'text-med font-semibold'
                            : 'text-ink'
                    const onHandTxt =
                      item.on_hand !== undefined && item.on_hand !== null
                        ? String(item.on_hand)
                        : '—'
                    const onOrderTxt =
                      item.on_order !== undefined && item.on_order !== null
                        ? String(item.on_order)
                        : '—'
                    const hasOnOrder =
                      item.on_order !== undefined && item.on_order !== null && item.on_order > 0
                    const netTxt =
                      item.net_inventory !== undefined && item.net_inventory !== null
                        ? String(item.net_inventory)
                        : '—'
                    const ropTxt =
                      item.reorder_point !== undefined && item.reorder_point !== null
                        ? fmtQty(item.reorder_point)
                        : '—'
                    const riskTooltip = buildRiskTooltip(
                      item,
                      thresholds.excess_medium_days,
                      thresholds.excess_high_days
                    )
                    const ropTooltip = isExcess || isSafe ? riskTooltip : buildRopTooltip(item)
                    const dosTxt =
                      item.days_of_supply_display ||
                      (item.days_of_supply !== undefined && item.days_of_supply !== null
                        ? fmtQty(item.days_of_supply)
                        : '—')

                    return (
                      <tr
                        key={`${item.product_id}-${item.location_id}`}
                        title={isExcess ? riskTooltip : undefined}
                        className={
                          isHigh && !isExcess && !isSafe
                            ? 'bg-high-soft/35 hover:bg-high-soft/55 border-l-4 border-l-high'
                            : ''
                        }
                      >
                        <td className="font-mono text-xs font-semibold text-ink">
                          <div className="whitespace-nowrap">{item.sku_code}</div>
                          {getSeriesBadges(item).length > 0 && (
                            <div className="flex flex-wrap gap-1 mt-1 font-sans">
                              {getSeriesBadges(item).map((b, bi) => (
                                <Badge key={bi} variant={b.variant} title={b.title}>
                                  {b.label}
                                </Badge>
                              ))}
                            </div>
                          )}
                        </td>
                        <td className="font-mono text-xs text-ink-2 whitespace-nowrap">
                          {item.location_code}
                        </td>
                        <td className="text-center whitespace-nowrap" title={riskTooltip}>
                          {isSafe ? (
                            <Badge variant={item.has_inventory ? 'ok' : 'unchecked'} title={riskTooltip}>
                              {item.has_inventory ? 'An toàn' : 'Chưa tồn'}
                            </Badge>
                          ) : (
                            <Badge variant={isExcess ? 'excess' : 'shortage'} title={riskTooltip}>
                              {isExcess ? 'EXCESS' : 'SHORTAGE'}
                            </Badge>
                          )}
                        </td>
                        <td className="text-right font-mono text-xs tabular-nums font-semibold text-ink whitespace-nowrap">
                          {onHandTxt}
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
                        <td title={isExcess ? riskTooltip : undefined}>
                          {isExcess ? (
                            <div className="space-y-0.5 min-w-[110px]">
                              <div className={`font-mono text-xs tabular-nums ${textColor}`}>
                                {dosTxt} ngày
                              </div>
                              {hasOnOrder && (
                                <div className="font-mono text-[10px] text-ink-3">tính cả đang về</div>
                              )}
                            </div>
                          ) : isSafe ? (
                            <div className={`font-mono text-xs tabular-nums ${textColor}`}>
                              {coverDays !== null ? `${fmtQty(coverDays)} ngày` : '—'}
                            </div>
                          ) : (
                            <div className="space-y-1 min-w-[110px]">
                              <div className="flex items-baseline justify-between font-mono text-xs tabular-nums">
                                <span className={textColor}>
                                  {coverDays !== null ? `${fmtQty(coverDays)} ngày` : '—'}
                                </span>
                                {coverDays !== null && (
                                  <span className="text-[10px] text-ink-3">/ 30 ngày</span>
                                )}
                              </div>
                              {coverDays !== null && (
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
                              )}
                            </div>
                          )}
                        </td>
                        <td
                          className="text-center whitespace-nowrap cursor-help"
                          title={riskTooltip}
                        >
                          {isSafe ? (
                            <span className="font-mono text-xs text-ink-3">—</span>
                          ) : (
                            <Badge variant={item.risk_level.toLowerCase()} title={riskTooltip}>
                              {item.risk_level}
                            </Badge>
                          )}
                        </td>
                        <td
                          className="font-mono text-xs text-ink-2 max-w-[148px] whitespace-normal leading-snug"
                          title={buildActionTitle(item)}
                        >
                          {formatOrderPlanCell(item)}
                        </td>
                        <td className="text-right whitespace-nowrap">
                          {isSafe ? (
                            <span className="font-mono text-ink-3">—</span>
                          ) : isExcess ? (
                            <span
                              className="inline-block max-w-[185px] whitespace-normal text-right text-[11px] leading-snug text-ink-2 cursor-help"
                              title={riskTooltip}
                            >
                              {item.suggested_action || 'không đặt thêm'}
                            </span>
                          ) : isViewer ? (
                            <span
                              className="font-mono text-ink-3 cursor-help"
                              title="Tài khoản Quan sát chỉ được xem"
                            >
                              —
                            </span>
                          ) : (isHigh || isMed) && item.recommended_qty === 0 ? (
                            <span
                              className="inline-block max-w-[165px] whitespace-normal text-right text-[11px] leading-snug text-ink-3 cursor-help"
                              title={item.qty_note || 'Không cần đặt · kiểm tra hàng đang về'}
                            >
                              Không cần đặt · kiểm tra hàng đang về
                            </span>
                          ) : isHigh ? (
                            <button
                              type="button"
                              onClick={() => openAgentModal(item)}
                              title={buildActionTitle(item)}
                              className="btn btn-primary px-2.5 py-1 text-xs"
                            >
                              <span>Lập đề xuất</span>
                            </button>
                          ) : isMed ? (
                            <button
                              type="button"
                              onClick={() => openAgentModal(item)}
                              title={buildActionTitle(item)}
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
            <div className="px-4 py-2.5 border-t border-rule bg-sunk/40 text-[11px] text-ink-2 leading-relaxed">
              {SERIES_LEGEND_TEXT}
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
                    {selectedAlert.net_inventory ?? selectedAlert.on_hand ?? '—'} đv (
                    {fmtQty(selectedAlert.days_of_cover)} ngày)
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
