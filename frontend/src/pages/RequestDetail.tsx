import React, { useMemo, useRef, useState } from 'react'
import { Link, useParams, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import {
  AlertTriangle,
  ArrowLeft,
  Award,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  RotateCcw,
  Send,
  TrendingUp,
  XCircle,
} from 'lucide-react'
import {
  getRequest,
  selectRequestOption,
  submitRequest,
  approveRequest,
  rejectRequest,
  reviseRequest,
} from '../api/requests'
import * as contractsApi from '../api/contracts'
import { getBusinessDate } from '../api/system'
import Badge from '../components/Badge'
import Modal from '../components/Modal'
import Money from '../components/Money.tsx'
import { formatAmount } from '../components/money.ts'
import Spinner from '../components/Spinner'
import ForecastChart from '../components/ForecastChart'
import {
  fmtAuditTime,
  fmtBizDate,
  fmtBizDateRange,
  fmtCleanPercent,
  fmtNumber,
  fmtPercent,
  fmtQty,
  getComplianceCheckMeta,
  getComplianceStatusMeta,
  getSeriesBadges,
} from '../components/format'
import { useAuthStore } from '../store/authStore'
import type { ComplianceCheck, PurchaseRequestOption, RequestLine } from '../types'

type ActionModalType = 'APPROVE' | 'REJECT' | 'REVISE' | null
type OptionKey = 'FASTEST' | 'BALANCED' | 'CHEAPEST'

const OPTION_ORDER: OptionKey[] = ['FASTEST', 'BALANCED', 'CHEAPEST']

const OPTION_LABELS: Record<
  OptionKey,
  { title: string; shortTitle: string; subtitle: string }
> = {
  FASTEST: {
    title: 'Nhanh nhất',
    shortTitle: 'Nhanh nhất',
    subtitle: 'Ưu tiên rút ngắn thời gian giao hàng (Lead time)',
  },
  BALANCED: {
    title: 'Cân bằng',
    shortTitle: 'Cân bằng',
    subtitle: 'Hài hòa giữa đơn giá, tốc độ giao và độ tin cậy',
  },
  CHEAPEST: {
    title: 'Rẻ nhất',
    shortTitle: 'Rẻ nhất',
    subtitle: 'Tối ưu chi phí đơn vị cho đơn hàng dự trữ',
  },
}

const STAMP_BY_STATUS: Record<string, { text: string; cls: string }> = {
  DRAFT: { text: 'NHÁP · CHƯA NỘP', cls: 'stamp stamp-warn' },
  PENDING_APPROVAL: { text: 'NHÁP · CHỜ DUYỆT', cls: 'stamp' },
  APPROVED: { text: 'ĐÃ PHÊ DUYỆT', cls: 'stamp stamp-approved' },
  REJECTED: { text: 'ĐÃ TỪ CHỐI', cls: 'stamp stamp-danger' },
}

interface DisplayOptionCard {
  key: string
  optionTypes: OptionKey[]
  title: string
  subtitle: string
  primaryLine: RequestLine
  mergedLines: RequestLine[]
  isRecommended: boolean
  isMerged: boolean
  mergedExplanation?: string
}

const DECISION_TIME_PREFIX: Record<string, string> = {
  SUBMIT: 'Nộp lúc',
  APPROVE: 'Duyệt lúc',
  REJECT: 'Từ chối lúc',
  REQUEST_CHANGES: 'Yêu cầu sửa lúc',
}

const RISK_LEVEL_VI: Record<string, string> = {
  HIGH: 'Cao',
  MEDIUM: 'Trung bình',
  LOW: 'Thấp',
  NONE: 'An toàn',
}

const SEVERITY_ORDER: Record<string, number> = {
  HARD: 0,
  SOFT: 1,
  UNCHECKED: 2,
  INFO: 3,
}

function getVisibleOptionChecks(opt: PurchaseRequestOption): ComplianceCheck[] {
  const checks = Array.isArray(opt.compliance_checks) ? opt.compliance_checks : []
  return checks
    .filter((c) => !(c.severity === 'INFO' && !(opt.discount_pct > 0)))
    .slice()
    .sort((a, b) => (SEVERITY_ORDER[a.severity] ?? 9) - (SEVERITY_ORDER[b.severity] ?? 9))
}

const ROLE_LABEL_VI: Record<string, string> = {
  FASTEST: 'Nhanh nhất',
  BALANCED: 'Cân bằng',
  CHEAPEST: 'Rẻ nhất',
  NHANH_NHAT: 'Nhanh nhất',
  CAN_BANG: 'Cân bằng',
  RE_NHAT: 'Rẻ nhất',
}

function formatRoleLabelsVi(labels?: string[]): string {
  if (!labels || labels.length === 0) return ''
  return labels
    .map((l) => l.toUpperCase())
    .filter((k) => k !== 'KHUYEN_NGHI' && k !== 'RECOMMENDED')
    .map((k) => ROLE_LABEL_VI[k] || k)
    .join(' · ')
}

function getConfidenceBarWidth(confidence?: number | null): number {
  if (confidence === null || confidence === undefined || !Number.isFinite(Number(confidence))) {
    return 0
  }
  const num = Number(confidence)
  if (num <= 0) return 0
  return Math.min(100, Math.round(num <= 1 ? num * 100 : num))
}

function calcSignedDaysDiff(aDateStr?: string | null, bDateStr?: string | null): number | null {
  if (!aDateStr || !bDateStr) return null
  const d1 = new Date(`${aDateStr.slice(0, 10)}T00:00:00`)
  const d2 = new Date(`${bDateStr.slice(0, 10)}T00:00:00`)
  if (Number.isNaN(d1.getTime()) || Number.isNaN(d2.getTime())) return null
  return Math.round((d1.getTime() - d2.getTime()) / 86400000)
}

function calcDaysAfter(deliveryDateStr?: string, stockoutDateStr?: string | null): number | null {
  const diff = calcSignedDaysDiff(deliveryDateStr, stockoutDateStr)
  return diff !== null && diff > 0 ? diff : null
}

function formatVsStockout(etaDate?: string | null, stockoutDate?: string | null): string {
  const diff = calcSignedDaysDiff(etaDate, stockoutDate)
  if (diff === null) return '—'
  if (diff > 0) return `trễ ${diff} ngày`
  if (diff < 0) return `sớm ${Math.abs(diff)} ngày`
  return 'đúng ngày hết hàng'
}

export const RequestDetail: React.FC = () => {
  const { id } = useParams<{ id: string }>()
  const requestId = Number(id)
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { user } = useAuthStore()

  const [actionModal, setActionModal] = useState<ActionModalType>(null)
  const [reason, setReason] = useState('')
  const [reasonError, setReasonError] = useState<string | null>(null)
  const [openReasons, setOpenReasons] = useState<Record<string, boolean>>({})

  // F2: Modal đổi phương án
  const [selectModalOpen, setSelectModalOpen] = useState(false)
  const [targetOptionId, setTargetOptionId] = useState<number | null>(null)
  const [selectReason, setSelectReason] = useState('')
  const [selectError, setSelectError] = useState<string | null>(null)
  const optionsSectionRef = useRef<HTMLElement | null>(null)

  const { data: bizCtx } = useQuery({
    queryKey: ['business-date'],
    queryFn: getBusinessDate,
    staleTime: 5 * 60_000,
  })

  const { data: contractsListData } = useQuery({
    queryKey: ['contracts-map'],
    queryFn: () => contractsApi.list({ include_archived: true }),
    staleTime: 5 * 60_000,
  })

  const contractNoMap = useMemo(
    () => contractsApi.buildContractNoMap(contractsListData?.items ?? []),
    [contractsListData]
  )

  const {
    data: request,
    isLoading,
    isError,
  } = useQuery({
    queryKey: ['request', requestId],
    queryFn: async () => {
      const res = await getRequest(requestId)
      return res.data
    },
    enabled: Number.isFinite(requestId) && requestId > 0,
  })

  const refreshDetail = () => {
    queryClient.invalidateQueries({ queryKey: ['request', requestId] })
    queryClient.invalidateQueries({ queryKey: ['requests'] })
    queryClient.invalidateQueries({ queryKey: ['recommendation-acceptance'] })
  }

  const selectOptionMutation = useMutation({
    mutationFn: ({ optionId, reasonText }: { optionId: number; reasonText: string }) =>
      selectRequestOption(requestId, { option_id: optionId, reason: reasonText }),
    onSuccess: (_, vars) => {
      const chosen = (request?.options || []).find((o) => o.id === vars.optionId)
      const supLabel = chosen?.supplier_name || chosen?.supplier_code || 'phương án mới'
      toast.success(`Đã đổi sang ${supLabel}`)
      setSelectModalOpen(false)
      setTargetOptionId(null)
      setSelectReason('')
      setSelectError(null)
      refreshDetail()
      window.setTimeout(() => {
        optionsSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      }, 120)
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail
      setSelectError(
        typeof detail === 'string' && detail.trim()
          ? detail
          : 'Không thể đổi phương án. Vui lòng thử lại.'
      )
    },
  })

  const openSelectOptionModal = () => {
    setTargetOptionId(null)
    setSelectReason('')
    setSelectError(null)
    setSelectModalOpen(true)
  }

  const minReasonChars = request?.min_reason_chars ?? 10

  const handleConfirmSelectOption = (e: React.FormEvent) => {
    e.preventDefault()
    if (!targetOptionId) return
    const trimmed = selectReason.trim()
    if (trimmed.length < minReasonChars) return
    setSelectError(null)
    selectOptionMutation.mutate({ optionId: targetOptionId, reasonText: trimmed })
  }

  const submitMutation = useMutation({
    mutationFn: () => submitRequest(requestId),
    onSuccess: () => {
      toast.success('Đã nộp duyệt phiếu đề xuất (Chờ duyệt)!')
      refreshDetail()
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể nộp duyệt phiếu.'
      toast.error(typeof detail === 'string' ? detail : 'Có lỗi xảy ra!')
    },
  })

  const decisionMutation = useMutation({
    mutationFn: async ({ type, text }: { type: Exclude<ActionModalType, null>; text: string }) => {
      if (type === 'APPROVE') {
        return approveRequest(requestId, text || 'Đồng ý phê duyệt phương án đề xuất.')
      }
      if (type === 'REJECT') {
        return rejectRequest(requestId, text)
      }
      return reviseRequest(requestId, text)
    },
    onSuccess: (_, vars) => {
      const label =
        vars.type === 'APPROVE'
          ? 'Đã phê duyệt phiếu đề xuất!'
          : vars.type === 'REJECT'
            ? 'Đã từ chối phiếu đề xuất!'
            : 'Đã gửi yêu cầu chỉnh sửa (quay về Nháp)!'
      toast.success(label)
      setActionModal(null)
      setReason('')
      setReasonError(null)
      refreshDetail()
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể thực hiện thao tác.'
      toast.error(typeof detail === 'string' ? detail : 'Có lỗi xảy ra!')
    },
  })

  const openDecisionModal = (type: Exclude<ActionModalType, null>) => {
    setActionModal(type)
    setReasonError(null)
    setReason(type === 'APPROVE' ? 'Phê duyệt phương án nhà cung cấp khuyến nghị.' : '')
  }

  const handleConfirmDecision = (e: React.FormEvent) => {
    e.preventDefault()
    if (!actionModal) return
    const trimmed = reason.trim()
    if (!trimmed) {
      setReasonError('Vui lòng nhập lý do cho quyết định này.')
      return
    }
    if ((actionModal === 'REJECT' || actionModal === 'REVISE') && trimmed.length < minReasonChars) {
      setReasonError(`Lý do phải có ít nhất ${minReasonChars} ký tự (hiện có ${trimmed.length} ký tự).`)
      return
    }
    decisionMutation.mutate({ type: actionModal, text: trimmed })
  }

  // Group duplicate options that share the same supplier and unit_price (B2)
  const { displayCards, rawOptionCount, mergedCount, hasScoreMismatchWarning } = useMemo(() => {
    if (!request) {
      return {
        displayCards: [] as DisplayOptionCard[],
        rawOptionCount: 0,
        mergedCount: 0,
        hasScoreMismatchWarning: false,
      }
    }

    const linesByOption = new Map<OptionKey, RequestLine>()
    request.lines.forEach((line) => {
      if (!linesByOption.has(line.option_type)) {
        linesByOption.set(line.option_type, line)
      }
    })

    const orderedLines: RequestLine[] = []
    OPTION_ORDER.forEach((optKey) => {
      const found = linesByOption.get(optKey)
      if (found) orderedLines.push(found)
    })

    const cards: DisplayOptionCard[] = []
    for (const line of orderedLines) {
      const existing = cards.find(
        (c) =>
          c.primaryLine.supplier_code === line.supplier_code &&
          Number(c.primaryLine.unit_price) === Number(line.unit_price)
      )
      if (existing) {
        existing.optionTypes.push(line.option_type)
        existing.mergedLines.push(line)
        existing.title = existing.optionTypes.map((o) => OPTION_LABELS[o].shortTitle).join(' · ')
        existing.isRecommended = existing.isRecommended || Boolean(line.is_recommended)
        existing.isMerged = true
        const supDisplay = line.supplier_name || line.supplier_code
        existing.mergedExplanation = `Hai phương án trùng nhau: ${supDisplay} vừa có điểm tổng hợp cao nhất vừa có đơn giá thấp nhất.`
      } else {
        const meta = OPTION_LABELS[line.option_type]
        cards.push({
          key: line.option_type,
          optionTypes: [line.option_type],
          title: meta.title,
          subtitle: meta.subtitle,
          primaryLine: line,
          mergedLines: [line],
          isRecommended: Boolean(line.is_recommended),
          isMerged: false,
        })
      }
    }

    // Check if recommended card has highest score (B1.4); skip when recommendation_basis === 'URGENCY' (B3)
    const scoredLines = orderedLines.filter(
      (l) => l.score !== null && l.score !== undefined && Number.isFinite(Number(l.score))
    )
    let scoreMismatch = false
    if (request.recommendation_basis !== 'URGENCY' && scoredLines.length > 1) {
      const maxScore = Math.max(...scoredLines.map((l) => Number(l.score)))
      const recCard = cards.find((c) => c.isRecommended)
      const recScore = recCard?.primaryLine.score
      if (recScore !== null && recScore !== undefined && Number(recScore) + 0.01 < maxScore) {
        scoreMismatch = true
      }
    }

    return {
      displayCards: cards,
      rawOptionCount: orderedLines.length,
      mergedCount: orderedLines.length - cards.length,
      hasScoreMismatchWarning: scoreMismatch,
    }
  }, [request])

  if (isLoading) {
    return (
      <div className="p-16 flex flex-col items-center justify-center gap-3 text-ink-2">
        <Spinner size="lg" />
        <span className="text-xs font-mono">Đang mở tờ phiếu đề xuất mua hàng…</span>
      </div>
    )
  }

  if (isError || !request) {
    return (
      <div className="card p-8 text-center space-y-3">
        <p className="font-display text-base text-high font-semibold">
          Không tìm thấy tờ phiếu đề xuất mua hàng #{id}.
        </p>
        <button
          type="button"
          onClick={() => navigate('/requests')}
          className="btn btn-ghost btn-sm"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          <span>Quay lại danh sách phiếu</span>
        </button>
      </div>
    )
  }

  const hasSnapshot = Boolean(request.options_snapshot_available)
  const snapshotOptions = request.options ?? []
  const optionChanges = request.option_changes ?? []
  const selectedSnapshotOption =
    snapshotOptions.find((o) => o.is_selected) ||
    snapshotOptions.find((o) => o.is_recommended) ||
    snapshotOptions[0]
  const agentRec = request.agent_recommendation ?? null
  const curSel = request.current_selection ?? null
  const isSelectionDifferent = Boolean(
    hasSnapshot && agentRec && curSel && curSel.option_id !== agentRec.option_id
  )
  const plannedQty =
    request.order_plan?.recommended_qty !== undefined && request.order_plan?.recommended_qty !== null
      ? Number(request.order_plan.recommended_qty)
      : null

  const recommendedLine =
    request.lines.find((l) => l.is_recommended) || request.lines[0] || undefined
  const summarySku = request.summary
    ?.match(/\b(FOODS|HOBBIES|HOUSEHOLD)_[0-9]+_[0-9]+\b/i)?.[0]
    ?.toUpperCase()
  const lineSku = request.lines[0]?.sku_code?.toUpperCase()
  const hasSkuMismatch = Boolean(summarySku && lineSku && summarySku !== lineSku)

  const skuCode = recommendedLine?.sku_code || summarySku || 'FOODS_3_795'
  const storeCode = recommendedLine?.store_code || 'CA_1'
  const qty = hasSnapshot && selectedSnapshotOption ? selectedSnapshotOption.qty : recommendedLine?.qty ?? 33
  const expectedDeliveryDate =
    hasSnapshot && selectedSnapshotOption?.eta_date
      ? selectedSnapshotOption.eta_date
      : recommendedLine?.expected_delivery_date || recommendedLine?.needed_by_date || null
  const stockoutDateEstimate = request.stockout_date_estimate || null
  const lateDays =
    hasSnapshot && curSel
      ? curSel.days_late_vs_stockout !== null && curSel.days_late_vs_stockout > 0
        ? curSel.days_late_vs_stockout
        : null
      : calcDaysAfter(expectedDeliveryDate || undefined, stockoutDateEstimate)
  const daysLaterThanEarliest =
    hasSnapshot && curSel && !curSel.is_earliest_valid && curSel.earliest_valid?.eta_date
      ? calcSignedDaysDiff(curSel.eta_date, curSel.earliest_valid.eta_date)
      : null
  const isUrgency = request.recommendation_basis === 'URGENCY'
  const showForecastSimNote = bizCtx?.mode === 'SIMULATION'

  const role = user?.role || 'VIEWER'
  const canSubmit =
    request.status === 'DRAFT' && (role === 'PURCHASER' || role === 'MANAGER' || role === 'ADMIN')
  const canDecide =
    request.status === 'PENDING_APPROVAL' && (role === 'MANAGER' || role === 'ADMIN')
  const hasBottomBarActions = canSubmit || canDecide

  const stampMeta = STAMP_BY_STATUS[request.status] || STAMP_BY_STATUS.DRAFT
  const maxUnitPrice = Math.max(...request.lines.map((l) => Number(l.unit_price) || 1), 1)
  const maxLeadTime = Math.max(...request.lines.map((l) => Number(l.lead_time_days) || 1), 14)

  const toggleReason = (cardKey: string) => {
    setOpenReasons((prev) => ({ ...prev, [cardKey]: !prev[cardKey] }))
  }

  const renderActionButtons = (fullWidthMobile = false) => (
    <>
      {canSubmit && (
        <button
          type="button"
          onClick={() => submitMutation.mutate()}
          disabled={submitMutation.isPending}
          className={`btn btn-primary ${fullWidthMobile ? 'w-full' : ''}`}
        >
          {submitMutation.isPending ? (
            <Spinner size="sm" className="border-card/30 border-t-card" />
          ) : (
            <Send className="w-3.5 h-3.5" />
          )}
          <span>Nộp duyệt phiếu</span>
        </button>
      )}

      {canDecide && (
        <>
          <button
            type="button"
            onClick={() => openDecisionModal('APPROVE')}
            className={`btn btn-primary ${fullWidthMobile ? 'flex-1' : ''}`}
          >
            <CheckCircle2 className="w-3.5 h-3.5" />
            <span>Phê duyệt</span>
          </button>
          <button
            type="button"
            onClick={() => openDecisionModal('REVISE')}
            className={`btn btn-warn ${fullWidthMobile ? 'flex-1' : ''}`}
          >
            <RotateCcw className="w-3.5 h-3.5" />
            <span>Yêu cầu sửa</span>
          </button>
          <button
            type="button"
            onClick={() => openDecisionModal('REJECT')}
            className={`btn btn-danger ${fullWidthMobile ? 'flex-1' : ''}`}
          >
            <XCircle className="w-3.5 h-3.5" />
            <span>Từ chối</span>
          </button>
        </>
      )}
    </>
  )

  const renderScoreBlock = (line: RequestLine, alignRight = false) => {
    const hasScore = line.score !== null && line.score !== undefined && Number.isFinite(Number(line.score))
    const breakdown = line.score_breakdown
    return (
      <div className={alignRight ? 'text-right shrink-0' : ''}>
        <span className="font-mono text-[10px] text-ink-3 block uppercase">Điểm tổng hợp</span>
        {hasScore ? (
          <div className="flex items-baseline gap-0.5 justify-end">
            <span className="font-display text-2xl font-bold text-brand tabular-nums">
              {fmtNumber(line.score, 2)}
            </span>
            <span className="font-mono text-xs text-ink-3">/100</span>
          </div>
        ) : (
          <div
            title="Phiếu tạo trước khi hệ thống lưu điểm"
            className="font-display text-2xl font-bold text-ink-3 tabular-nums cursor-help"
          >
            —
          </div>
        )}
        {breakdown && (
          <div className="mt-1.5 space-y-1 font-mono text-[10px] text-ink-2 tabular-nums">
            <div className="flex items-center justify-between gap-2">
              <span>Giá</span>
              <span>{fmtNumber(breakdown.price, 1)}</span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span>Giao hàng</span>
              <span>{fmtNumber(breakdown.lead_time, 1)}</span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span>Đúng hạn</span>
              <span>{fmtNumber(breakdown.reliability, 1)}</span>
            </div>
          </div>
        )}
      </div>
    )
  }

  const renderCardReasonSection = (card: DisplayOptionCard) => {
    const isOpen = Boolean(openReasons[card.key])
    const hasAnyReason = card.mergedLines.some((l) => Boolean(l.reason))
    if (!hasAnyReason) return null

    if (card.isMerged) {
      return (
        <div className="pt-2.5 border-t border-rule space-y-2">
          {card.mergedExplanation && (
            <p className="text-xs text-ink-2 leading-relaxed">{card.mergedExplanation}</p>
          )}
          <button
            type="button"
            onClick={() => toggleReason(card.key)}
            aria-expanded={isOpen}
            className="inline-flex items-center gap-1 font-mono text-xs font-semibold text-brand hover:underline"
          >
            {isOpen ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
            <span>Xem lý do ({card.mergedLines.length} phương án)</span>
          </button>
          {isOpen && (
            <div className="space-y-1.5 pl-3 border-l-2 border-rule text-xs text-ink-2">
              {card.mergedLines.map((ml) => (
                <p key={ml.option_type} className="leading-relaxed">
                  <strong className="font-mono text-ink">
                    {OPTION_LABELS[ml.option_type].shortTitle}:
                  </strong>{' '}
                  {ml.reason}
                </p>
              ))}
            </div>
          )}
        </div>
      )
    }

    return (
      <div className="pt-2.5 border-t border-rule">
        <p className="text-xs text-ink-2 leading-relaxed">{card.primaryLine.reason}</p>
      </div>
    )
  }

  const renderQuoteNote = (line: RequestLine) => {
    if (line.quote_id === null || line.quote_id === undefined) return null
    const validity = fmtBizDateRange(line.quote_valid_from, line.quote_valid_to)
    const isStale = line.quote_is_stale === true
    return (
      <p className={`font-mono text-[11px] tabular-nums ${isStale ? 'text-med' : 'text-ink-3'}`}>
        Báo giá #{line.quote_id} · hiệu lực {validity}
        {isStale ? ' — đã hết hạn, dùng làm tham chiếu gần nhất' : ''}
      </p>
    )
  }

  const renderHorizontalCard = (card: DisplayOptionCard) => {
    const line = card.primaryLine
    const isRec = card.isRecommended
    const lineTotal = Number(line.qty || qty) * Number(line.unit_price || 0)
    const pricePct = Math.max(
      12,
      Math.min(100, Math.round((Number(line.unit_price) / maxUnitPrice) * 100))
    )
    const leadPct = Math.max(
      10,
      Math.min(100, Math.round((Number(line.lead_time_days) / maxLeadTime) * 100))
    )
    const onTimePct = Math.max(10, Math.min(100, Math.round(Number(line.on_time_rate) || 0)))
    const confBarWidth = getConfidenceBarWidth(line.confidence)
    const confLabel =
      line.confidence !== null && line.confidence !== undefined
        ? fmtPercent(line.confidence, 0)
        : '—'
    const deliveryDateFormatted = fmtBizDate(line.expected_delivery_date || line.needed_by_date)

    return (
      <article
        key={card.key}
        title={card.optionTypes.join(' · ')}
        className={`card p-4 sm:p-5 space-y-3 ${isRec ? 'border-2 border-brand bg-brand-soft/25 shadow-stamp' : 'bg-card'
          }`}
      >
        <div className="grid grid-cols-1 md:grid-cols-[1.2fr_1.5fr_auto] gap-4 items-center">
          {/* Left: Option title + Supplier + Score */}
          <div className="min-w-0 space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="font-display text-base sm:text-lg font-semibold text-ink whitespace-nowrap">
                {card.title}
              </h3>
              {isRec && (
                <>
                  <span className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-mono font-bold bg-brand text-card rounded-sm shrink-0">
                    <Award className="w-3 h-3" />
                    Khuyến nghị
                  </span>
                  {request.recommendation_basis === 'URGENCY' && (
                    <span className="inline-flex items-center px-2 py-0.5 text-[11px] font-mono font-bold bg-high text-card rounded-sm shrink-0">
                      Khẩn cấp
                    </span>
                  )}
                  {request.recommendation_basis === 'SCORE' && (
                    <span className="inline-flex items-center px-2 py-0.5 text-[11px] font-mono font-semibold bg-sunk text-ink border border-rule rounded-sm shrink-0">
                      Theo điểm
                    </span>
                  )}
                </>
              )}
            </div>
            <div className="text-xs text-ink-2 break-words">
              <strong className="font-semibold text-ink">
                {line.supplier_name || line.supplier_code}
              </strong>
              {line.supplier_code && line.supplier_code !== line.supplier_name && (
                <>
                  {' '}· <span className="font-mono text-ink-3">{line.supplier_code}</span>
                </>
              )}
            </div>
            <div className="flex flex-wrap items-baseline gap-3 pt-0.5">
              <div className="flex items-baseline gap-1.5">
                <span className="font-mono text-xs text-ink-2">Điểm tổng hợp:</span>
                {line.score !== null && line.score !== undefined ? (
                  <span>
                    <strong className="font-display text-xl text-brand font-bold tabular-nums">
                      {fmtNumber(line.score, 2)}
                    </strong>
                    <span className="font-mono text-xs text-ink-3">/100</span>
                  </span>
                ) : (
                  <strong
                    title="Phiếu tạo trước khi hệ thống lưu điểm"
                    className="font-display text-xl text-ink-3 font-bold cursor-help"
                  >
                    —
                  </strong>
                )}
              </div>
              <span className="font-mono text-xs text-ink-2">
                · Dự kiến giao <strong className="text-ink">{deliveryDateFormatted}</strong>
              </span>
            </div>
          </div>

          {/* Middle: Unit price, Lead time, On-time rate, Forecast Confidence (2x2 grid so labels never collide at 1024px) */}
          <div className="grid grid-cols-2 gap-x-4 gap-y-2.5 text-xs font-mono tabular-nums">
            <div className="space-y-1">
              <span className="text-[11px] text-ink-3 block">Đơn giá</span>
              <Money
                value={line.unit_price}
                currency={request.currency}
                size="sm"
                unit="đv"
                className="font-semibold text-ink"
              />
              <div className="w-full h-1.5 bg-sunk border border-rule rounded-sm overflow-hidden">
                <div className="h-full bg-brand" style={{ width: `${pricePct}%` }} />
              </div>
            </div>

            <div className="space-y-1">
              <span className="text-[11px] text-ink-3 block">Thời gian giao</span>
              <span className="font-semibold text-ink block">{line.lead_time_days} ngày</span>
              <div className="w-full h-1.5 bg-sunk border border-rule rounded-sm overflow-hidden">
                <div className="h-full bg-med" style={{ width: `${leadPct}%` }} />
              </div>
            </div>

            <div className="space-y-1">
              <span className="text-[11px] text-ink-3 block">Đúng hạn</span>
              <span className="font-semibold text-low block">
                {fmtPercent(line.on_time_rate, 1)}
              </span>
              <div className="w-full h-1.5 bg-sunk border border-rule rounded-sm overflow-hidden">
                <div className="h-full bg-low" style={{ width: `${onTimePct}%` }} />
              </div>
            </div>

            <div
              className="space-y-1 cursor-help"
              title="0,5 × độ chính xác phân vị + 0,5 × tỉ lệ giao đúng hạn"
            >
              <span className="text-[11px] text-ink-3 block">Độ tin cậy dự báo</span>
              <span className="font-semibold text-ink block">{confLabel}</span>
              <div className="w-full h-1.5 bg-sunk border border-rule rounded-sm overflow-hidden">
                <div className="h-full bg-ink-2" style={{ width: `${confBarWidth}%` }} />
              </div>
            </div>
          </div>

          {/* Right: Total amount */}
          <div className="md:text-right pt-2 md:pt-0 border-t md:border-t-0 border-rule shrink-0">
            <span className="eyebrow block">Thành tiền ({line.qty || qty} đv)</span>
            <Money
              value={lineTotal}
              currency={request.currency}
              size="lg"
              className="font-bold text-ink mt-0.5"
            />
          </div>
        </div>

        {renderQuoteNote(line)}
        {renderCardReasonSection(card)}
      </article>
    )
  }

  return (
    <div className={`space-y-7 ${hasBottomBarActions ? 'pb-20 md:pb-0' : ''}`}>
      {/* Top breadcrumb & desktop decision bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <button
          type="button"
          onClick={() => navigate('/requests')}
          className="btn btn-ghost btn-sm"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          <span>Quay lại sổ cái phiếu đề xuất</span>
        </button>

        {hasBottomBarActions && (
          <div className="hidden md:flex flex-wrap items-center gap-2">
            {renderActionButtons(false)}
          </div>
        )}
      </div>

      {/* Paper Voucher Slip Header */}
      <section className="slip bg-card border border-rule p-5 sm:p-7 space-y-5">
        <div className="flex flex-wrap items-start justify-between gap-4 pb-4 border-b-2 border-dashed border-rule">
          <div className="space-y-2 min-w-0 flex-1">
            <div className="font-mono text-xs text-ink-2 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 tabular-nums">
              {request.business_date ? (
                <span>
                  Ngày nghiệp vụ{' '}
                  <strong className="text-ink font-bold">{fmtBizDate(request.business_date)}</strong>
                </span>
              ) : (
                <span className="text-ink-3">
                  Ngày nghiệp vụ: không ghi nhận (phiếu tạo trước bản cập nhật)
                </span>
              )}
              <span className="text-ink-3">·</span>
              <span>Lập lúc {fmtAuditTime(request.created_at)}</span>
              {request.settings_version != null && (
                <>
                  <span className="text-ink-3">·</span>
                  <span data-testid="request-settings-version">
                    Cấu hình lúc lập:{' '}
                    <strong className="text-ink font-semibold">
                      phiên bản {request.settings_version}
                    </strong>
                    {request.current_settings_version != null &&
                      request.current_settings_version !== request.settings_version && (
                        <span className="text-med">
                          {' '}
                          (cấu hình hiện tại: {request.current_settings_version})
                        </span>
                      )}
                  </span>
                </>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <h1 className="font-display text-2xl sm:text-3xl font-bold text-ink tracking-tight font-mono">
                {request.code}
              </h1>
            </div>
            {isSelectionDifferent && agentRec && curSel ? (
              (() => {
                const fmtOptPrice = (opt: {
                  base_unit_price: number | null
                  net_unit_price: number
                  discount_pct: number
                }) => {
                  const netStr = `${formatAmount(opt.net_unit_price, request.currency)} ${request.currency}`
                  if (opt.discount_pct > 0 && opt.base_unit_price !== null) {
                    const baseStr = `${formatAmount(opt.base_unit_price, request.currency)} ${request.currency}`
                    return `${baseStr} (CK ${fmtCleanPercent(opt.discount_pct)}: ${netStr})`
                  }
                  return netStr
                }
                return (
                  <div className="space-y-1.5 text-sm max-w-3xl leading-relaxed break-words">
                    <p className="text-ink-2">
                      <strong className="text-ink">Agent đề xuất:</strong>{' '}
                      {agentRec.supplier_name || agentRec.supplier_code} — {agentRec.qty} đv,{' '}
                      {fmtOptPrice(agentRec)}, tổng{' '}
                      {formatAmount(agentRec.total_after_discount, request.currency)}{' '}
                      {request.currency}, về {fmtBizDate(agentRec.eta_date)}.
                    </p>
                    <p className="text-ink">
                      <strong className="text-brand">Đang chọn</strong>
                      {curSel.changed_by && curSel.changed_at ? (
                        <span className="text-ink-2">
                          {' '}
                          ({curSel.changed_by} đổi lúc {fmtAuditTime(curSel.changed_at)})
                        </span>
                      ) : null}
                      : {curSel.supplier_name || curSel.supplier_code} — {curSel.qty} đv,{' '}
                      {fmtOptPrice(curSel)}, tổng{' '}
                      <strong>
                        {formatAmount(curSel.total_after_discount, request.currency)}{' '}
                        {request.currency}
                      </strong>
                      , về {fmtBizDate(curSel.eta_date)}.
                      {curSel.reason ? (
                        <span className="text-ink-2"> Lý do: {curSel.reason}</span>
                      ) : null}
                    </p>
                  </div>
                )
              })()
            ) : request.summary ? (
              <p className="text-sm text-ink-2 max-w-3xl leading-relaxed break-words">
                {request.summary}
              </p>
            ) : null}
            {request.agent_note && (
              <blockquote className="mt-2 border-l-2 border-ink-3 pl-3 py-0.5 space-y-0.5 max-w-3xl">
                <span className="eyebrow block">Ghi chú của Agent (do mô hình viết)</span>
                <p className="italic text-[13px] text-ink-2 leading-relaxed break-words">
                  {request.agent_note}
                </p>
              </blockquote>
            )}
          </div>

          <div className={stampMeta.cls} aria-label={`Con dấu trạng thái: ${stampMeta.text}`}>
            {stampMeta.text}
          </div>
        </div>

        {/* Ledger Info Grid: 2 cols on <xl, 5 or 6 cols on >=xl */}
        <div
          className={`grid grid-cols-2 ${stockoutDateEstimate ? 'xl:grid-cols-6' : 'xl:grid-cols-5'
            } border border-rule rounded-sm bg-sunk/50 divide-y xl:divide-y-0 sm:divide-x divide-rule`}
        >
          <div className="p-3.5 min-w-0">
            <span className="eyebrow block whitespace-nowrap">SKU</span>
            <span className="mt-1 text-base font-mono font-bold text-ink block truncate">
              {skuCode}
            </span>
          </div>
          <div className="p-3.5 min-w-0">
            <span className="eyebrow block whitespace-nowrap">Cửa hàng</span>
            <span className="mt-1 text-base font-mono font-semibold text-ink block truncate">
              {storeCode}
            </span>
          </div>
          <div className="p-3.5 min-w-0">
            <span className="eyebrow block whitespace-nowrap">Số lượng</span>
            <span className="mt-1 text-base font-mono tabular-nums font-semibold text-ink block whitespace-nowrap">
              {qty} <span className="text-xs text-ink-3">đv</span>
            </span>
          </div>
          <div className="p-3.5 min-w-0">
            <span className="eyebrow block whitespace-nowrap">Tổng giá trị</span>
            <div className="mt-1">
              <Money
                value={request.total_value}
                currency={request.currency}
                size="lg"
                className="font-bold text-brand"
              />
            </div>
          </div>
          <div className={`p-3.5 min-w-0 ${stockoutDateEstimate ? '' : 'col-span-2 xl:col-span-1'}`}>
            <span className="eyebrow block whitespace-nowrap">Dự kiến giao</span>
            <span className="mt-1 text-base font-mono font-semibold text-ink block whitespace-nowrap">
              {expectedDeliveryDate ? fmtBizDate(expectedDeliveryDate) : '—'}
            </span>
          </div>
          {stockoutDateEstimate && (
            <div className="p-3.5 min-w-0">
              <span className="eyebrow block whitespace-nowrap text-high">Dự kiến hết hàng</span>
              <span className="mt-1 text-base font-mono font-bold text-high block whitespace-nowrap">
                {fmtBizDate(stockoutDateEstimate)}
              </span>
            </div>
          )}
        </div>

        {request.recommendation_reason && (
          <div
            className={`px-3.5 py-2.5 rounded-sm border text-xs leading-relaxed ${isUrgency
              ? 'border-high/40 bg-high-soft text-ink'
              : 'border-rule bg-sunk/60 text-ink'
              }`}
          >
            <span className={`font-mono font-bold mr-1.5 ${isUrgency ? 'text-high' : 'text-ink-2'}`}>
              {isUrgency
                ? 'Cơ sở khuyến nghị của Agent (Khẩn cấp):'
                : 'Cơ sở khuyến nghị của Agent (Theo điểm):'}
            </span>
            <span>{request.recommendation_reason}</span>
          </div>
        )}

        {lateDays !== null && (
          <div className="px-3.5 py-2 rounded-sm border border-high/40 bg-high-soft/50 text-xs text-high font-medium flex items-center gap-2">
            <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
            <span>
              Hàng về sau thời điểm dự kiến hết hàng <strong>{lateDays} ngày</strong>.{' '}
              {hasSnapshot && curSel ? (
                curSel.is_earliest_valid ? (
                  'Đã chọn phương án về sớm nhất.'
                ) : curSel.earliest_valid ? (
                  <>
                    Phương án đang chọn về muộn hơn phương án hợp lệ sớm nhất (
                    {curSel.earliest_valid.supplier_name},{' '}
                    {fmtBizDate(curSel.earliest_valid.eta_date)})
                    {daysLaterThanEarliest && daysLaterThanEarliest > 0
                      ? ` ${daysLaterThanEarliest} ngày`
                      : ''}
                    .
                  </>
                ) : null
              ) : isUrgency ? (
                'Đã chọn phương án về sớm nhất.'
              ) : (
                'Cân nhắc đối chiếu phương án Nhanh nhất nếu cần bù đắp tồn kho khẩn cấp.'
              )}
            </span>
          </div>
        )}
      </section>

      {/* SKU Mismatch Warning Banner (Q.4) */}
      {hasSkuMismatch && (
        <div
          role="alert"
          className="p-4 rounded-sm border border-med/50 bg-med-soft text-ink flex items-start gap-3 text-xs"
        >
          <AlertTriangle className="w-4 h-4 text-med shrink-0 mt-0.5" />
          <p className="leading-relaxed">
            Dữ liệu phiếu không nhất quán: tóm tắt ghi{' '}
            <strong className="font-mono font-bold text-ink">{summarySku}</strong> nhưng dòng hàng là{' '}
            <strong className="font-mono font-bold text-ink">{lineSku}</strong>. Không nên phê duyệt cho đến khi kiểm tra lại.
          </p>
        </div>
      )}

      {/* Score mismatch warning (B1.4 — only for legacy non-snapshot requests) */}
      {!hasSnapshot && hasScoreMismatchWarning && (
        <div
          role="alert"
          className="p-3.5 rounded-sm border border-med/50 bg-med-soft text-ink flex items-center gap-2.5 text-xs"
        >
          <AlertTriangle className="w-4 h-4 text-med shrink-0" />
          <span>Khuyến nghị không trùng phương án điểm cao nhất</span>
        </div>
      )}

      {/* Supplier Option Comparison: F1 Snapshot Compliance View vs Legacy View */}
      {hasSnapshot ? (
        (() => {
          const blockedCount = snapshotOptions.filter(
            (o) => o.compliance_status === 'BLOCKED'
          ).length
          const warnCount = snapshotOptions.filter(
            (o) => o.compliance_status === 'WARN'
          ).length

          const renderDiscountSubline = (opt: PurchaseRequestOption) => {
            if (!(opt.discount_pct > 0)) return null
            const pctStr = fmtCleanPercent(opt.discount_pct)
            const netStr = `${formatAmount(opt.net_unit_price, request.currency)} ${request.currency}`
            if (opt.discount_source === 'CONTRACT') {
              return (
                <div className="font-mono text-[11px] text-brand mt-0.5 leading-snug break-words">
                  −{pctStr} → {netStr}
                  {opt.discount_clause ? ` · ${opt.discount_clause}` : ''}
                </div>
              )
            }
            if (opt.discount_source === 'QUOTE_BREAK') {
              return (
                <div className="font-mono text-[11px] text-ink-2 mt-0.5 leading-snug break-words">
                  −{pctStr} theo bậc giá báo giá (→ {netStr})
                </div>
              )
            }
            return (
              <div className="font-mono text-[11px] text-ink-2 mt-0.5 leading-snug break-words">
                −{pctStr} → {netStr}
              </div>
            )
          }

          const renderCheckSource = (chk: ComplianceCheck) => {
            const label = [chk.clause_no, chk.contract_no].filter(Boolean).join(' · ')
            if (!label) return null
            const contractId = chk.contract_no ? contractNoMap[chk.contract_no] : undefined
            if (contractId) {
              const targetUrl = chk.source_chunk_id
                ? `/contracts/${contractId}#chunk-${chk.source_chunk_id}`
                : `/contracts/${contractId}`
              return (
                <Link
                  to={targetUrl}
                  className="font-mono text-[11px] font-semibold text-brand underline underline-offset-2 hover:text-brand-hi break-words"
                >
                  {label}
                </Link>
              )
            }
            return <span className="font-mono text-[11px] text-ink-3 break-words">{label}</span>
          }

          const renderChecksList = (opt: PurchaseRequestOption) => {
            const visibleChecks = getVisibleOptionChecks(opt)
            if (visibleChecks.length === 0) return null
            return (
              <ul className="mt-2.5 pt-2.5 border-t border-rule/80 space-y-1.5">
                {visibleChecks.map((chk, idx) => {
                  const meta = getComplianceCheckMeta(chk.code, chk.severity)
                  const isHard = chk.severity === 'HARD'
                  return (
                    <li
                      key={`${opt.id}-chk-${idx}-${chk.code}`}
                      className={`flex flex-wrap items-baseline gap-x-2 gap-y-1 text-xs leading-relaxed ${isHard ? 'text-high font-medium' : 'text-ink-2'
                        }`}
                    >
                      <Badge variant={meta.variant} title={chk.code}>
                        {meta.label}
                      </Badge>
                      <span className="text-ink break-words">{chk.message_vi}</span>
                      {renderCheckSource(chk)}
                    </li>
                  )
                })}
              </ul>
            )
          }

          return (
            <section ref={optionsSectionRef} className="space-y-3 scroll-mt-6">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="min-w-0">
                  <span className="eyebrow block">Đối chiếu điều khoản hợp đồng hiệu lực</span>
                  <h2 className="font-display text-xl font-semibold text-ink">
                    Phương án và kiểm tra hợp đồng
                  </h2>
                  <p className="font-mono text-xs text-ink-2 mt-0.5 tabular-nums">
                    {snapshotOptions.length} phương án · {blockedCount} bị loại · {warnCount} cảnh báo
                  </p>
                </div>

                {request.can_select_option === true && (
                  <button
                    type="button"
                    onClick={openSelectOptionModal}
                    className="btn btn-primary btn-sm"
                  >
                    Đổi phương án
                  </button>
                )}
              </div>

              <div className="card overflow-hidden">
                {/* Desktop column header (>= xl) */}
                <div className="hidden xl:grid xl:grid-cols-[minmax(0,1.75fr)_minmax(0,1.45fr)_84px_98px_118px_64px_96px] gap-3 px-4 py-2.5 border-b-2 border-rule bg-sunk/75 font-mono text-[11px] font-semibold text-ink-2">
                  <div>Nhà cung cấp</div>
                  <div>Đơn giá</div>
                  <div className="text-right">SL</div>
                  <div>Ngày về</div>
                  <div className="text-right">Tổng sau CK</div>
                  <div className="text-right">Điểm</div>
                  <div className="text-right">Trạng thái</div>
                </div>

                <div className="divide-y divide-rule">
                  {snapshotOptions.map((opt) => {
                    const isBlocked = opt.compliance_status === 'BLOCKED'
                    const statusMeta = getComplianceStatusMeta(opt.compliance_status)
                    const basePrice =
                      opt.base_unit_price !== null && opt.base_unit_price !== undefined
                        ? opt.base_unit_price
                        : opt.unit_price
                    const showMoqTag =
                      plannedQty !== null &&
                      opt.moq_used !== null &&
                      opt.moq_used !== undefined &&
                      opt.moq_used > plannedQty
                    const roleText = formatRoleLabelsVi(opt.role_labels)
                    const rowTone = isBlocked
                      ? 'bg-sunk/45 opacity-75'
                      : opt.is_selected
                        ? 'bg-brand-soft/20'
                        : 'bg-card'

                    return (
                      <article
                        key={opt.id}
                        data-option-id={opt.id}
                        data-compliance-status={opt.compliance_status}
                        className={`p-4 ${rowTone}`}
                      >
                        {/* Desktop row (>= xl) */}
                        <div className="hidden xl:grid xl:grid-cols-[minmax(0,1.75fr)_minmax(0,1.45fr)_84px_98px_118px_64px_96px] gap-3 items-start">
                          <div className="min-w-0 space-y-1">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Link
                                to={`/suppliers/${opt.supplier_id}`}
                                className="font-semibold text-sm text-ink hover:text-brand hover:underline break-words"
                              >
                                {opt.supplier_name || opt.supplier_code}
                              </Link>
                              {opt.is_recommended && (
                                <Badge variant="info" title="Agent khuyến nghị">
                                  Agent khuyến nghị
                                </Badge>
                              )}
                              {opt.is_selected && (
                                <Badge variant="ok" title="Phương án đang chọn">
                                  Đang chọn
                                </Badge>
                              )}
                              {opt.no_history && (
                                <Badge variant="unchecked" title="Chưa có lịch sử giao hàng">
                                  Chưa có lịch sử
                                </Badge>
                              )}
                            </div>
                            <div className="font-mono text-[11px] text-ink-3 break-words">
                              {opt.supplier_code}
                              {roleText ? ` · ${roleText}` : ''}
                            </div>
                          </div>

                          <div className="min-w-0">
                            <Money
                              value={basePrice}
                              currency={request.currency}
                              size="sm"
                              className="font-semibold text-ink"
                            />
                            {renderDiscountSubline(opt)}
                          </div>

                          <div className="text-right font-mono text-xs tabular-nums">
                            <div className="font-semibold text-ink">{opt.qty} đv</div>
                            {showMoqTag && (
                              <div className="text-[11px] text-med">MOQ {opt.moq_used}</div>
                            )}
                          </div>

                          <div className="font-mono text-xs tabular-nums">
                            <div className="font-semibold text-ink">
                              {fmtBizDate(opt.eta_date)}
                            </div>
                            {opt.lead_time_used !== null && opt.lead_time_used !== undefined && (
                              <div className="text-[11px] text-ink-3">
                                {opt.lead_time_used} ngày
                              </div>
                            )}
                          </div>

                          <div className="text-right">
                            <Money
                              value={opt.total_after_discount}
                              currency={request.currency}
                              size="sm"
                              className="font-bold text-ink justify-end"
                            />
                          </div>

                          <div className="text-right font-mono text-xs font-semibold tabular-nums text-ink">
                            {isBlocked || opt.score === null || opt.score === undefined
                              ? '—'
                              : fmtNumber(opt.score, 2)}
                          </div>

                          <div className="text-right">
                            <Badge variant={statusMeta.variant} title={opt.compliance_status}>
                              {statusMeta.label}
                            </Badge>
                          </div>
                        </div>

                        {/* Compact card layout (< xl, including 1024px) */}
                        <div className="xl:hidden space-y-3">
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <div className="min-w-0 space-y-1">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <Link
                                  to={`/suppliers/${opt.supplier_id}`}
                                  className="font-semibold text-sm text-ink hover:text-brand hover:underline break-words"
                                >
                                  {opt.supplier_name || opt.supplier_code}
                                </Link>
                                {opt.is_recommended && (
                                  <Badge variant="info">Agent khuyến nghị</Badge>
                                )}
                                {opt.is_selected && <Badge variant="ok">Đang chọn</Badge>}
                                {opt.no_history && (
                                  <Badge variant="unchecked">Chưa có lịch sử</Badge>
                                )}
                              </div>
                              <div className="font-mono text-[11px] text-ink-3">
                                {opt.supplier_code}
                                {roleText ? ` · ${roleText}` : ''}
                              </div>
                            </div>
                            <Badge variant={statusMeta.variant} title={opt.compliance_status}>
                              {statusMeta.label}
                            </Badge>
                          </div>

                          <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-xs font-mono tabular-nums pt-1 border-t border-rule/60">
                            <div className="min-w-0 col-span-2 sm:col-span-2">
                              <span className="text-[10px] text-ink-3 uppercase block">Đơn giá</span>
                              <Money
                                value={basePrice}
                                currency={request.currency}
                                size="sm"
                                className="font-semibold text-ink"
                              />
                              {renderDiscountSubline(opt)}
                            </div>
                            <div className="min-w-0">
                              <span className="text-[10px] text-ink-3 uppercase block">SL</span>
                              <div className="font-semibold text-ink">{opt.qty} đv</div>
                              {showMoqTag && (
                                <div className="text-[11px] text-med">MOQ {opt.moq_used}</div>
                              )}
                            </div>
                            <div className="min-w-0">
                              <span className="text-[10px] text-ink-3 uppercase block">Ngày về</span>
                              <div className="font-semibold text-ink">
                                {fmtBizDate(opt.eta_date)}
                              </div>
                              {opt.lead_time_used !== null && opt.lead_time_used !== undefined && (
                                <div className="text-[11px] text-ink-3">
                                  {opt.lead_time_used} ngày
                                </div>
                              )}
                            </div>
                            <div className="min-w-0">
                              <span className="text-[10px] text-ink-3 uppercase block">
                                Tổng / Điểm
                              </span>
                              <Money
                                value={opt.total_after_discount}
                                currency={request.currency}
                                size="sm"
                                className="font-bold text-ink"
                              />
                              <div className="text-[11px] text-ink-2">
                                Điểm:{' '}
                                {isBlocked || opt.score === null || opt.score === undefined
                                  ? '—'
                                  : fmtNumber(opt.score, 2)}
                              </div>
                            </div>
                          </div>
                        </div>

                        {renderChecksList(opt)}
                      </article>
                    )
                  })}
                </div>
              </div>
            </section>
          )
        })()
      ) : (
        <section ref={optionsSectionRef} className="space-y-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <div>
              <span className="eyebrow">So sánh đa mục tiêu nhà cung cấp</span>
              <div className="flex flex-wrap items-baseline gap-2">
                <h2 className="font-display text-xl font-semibold text-ink">
                  {displayCards.length} phương án nhà cung cấp
                </h2>
                {mergedCount > 0 && (
                  <span className="font-mono text-xs text-ink-2">
                    ({rawOptionCount} phương án đánh giá, {mergedCount} trùng)
                  </span>
                )}
              </div>
              <p className="font-mono text-xs text-ink-3 mt-1">
                Phiếu lập trước khi có ảnh chụp phương án; không có kiểm tra hợp đồng
              </p>
              {rawOptionCount < 3 && (
                <p className="text-xs text-ink-2 mt-0.5">
                  Phiếu này chỉ lưu {rawOptionCount}/3 phương án.
                </p>
              )}
            </div>
            <span className="font-mono text-xs text-ink-3">
              Trọng số: Giá (40%) · Thời gian giao (30%) · Độ tin cậy (30%)
            </span>
          </div>

          {/* Vertical list on <xl (or when only 1 card) */}
          <div className={displayCards.length >= 2 ? 'space-y-3 xl:hidden' : 'space-y-3'}>
            {displayCards.map((card) => renderHorizontalCard(card))}
          </div>

          {/* 2-Column or 3-Column Grid on >=xl */}
          {displayCards.length >= 2 && (
            <div
              className={`hidden xl:grid gap-4 ${displayCards.length === 2 ? 'xl:grid-cols-2' : 'xl:grid-cols-3'
                }`}
            >
              {displayCards.map((card) => {
                const line = card.primaryLine
                const isRec = card.isRecommended
                const lineTotal = Number(line.qty || qty) * Number(line.unit_price || 0)
                const pricePct = Math.max(
                  12,
                  Math.min(100, Math.round((Number(line.unit_price) / maxUnitPrice) * 100))
                )
                const leadPct = Math.max(
                  10,
                  Math.min(100, Math.round((Number(line.lead_time_days) / maxLeadTime) * 100))
                )
                const onTimePct = Math.max(
                  10,
                  Math.min(100, Math.round(Number(line.on_time_rate) || 0))
                )
                const confBarWidth = getConfidenceBarWidth(line.confidence)
                const confLabel =
                  line.confidence !== null && line.confidence !== undefined
                    ? fmtPercent(line.confidence, 0)
                    : '—'
                const deliveryDateFormatted = fmtBizDate(
                  line.expected_delivery_date || line.needed_by_date
                )

                return (
                  <article
                    key={card.key}
                    title={card.optionTypes.join(' · ')}
                    className={`card p-5 flex flex-col justify-between relative transition-all min-w-0 ${isRec
                      ? 'border-2 border-brand bg-brand-soft/25 shadow-stamp'
                      : 'bg-card'
                      }`}
                  >
                    <div className="space-y-4">
                      <div className="flex items-start justify-between gap-2 pb-3 border-b border-rule">
                        <div className="space-y-1 min-w-0">
                          {isRec && (
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-mono font-bold bg-brand text-card rounded-sm">
                                <Award className="w-3 h-3" />
                                Khuyến nghị
                              </span>
                              {request.recommendation_basis === 'URGENCY' && (
                                <span className="inline-flex items-center px-2 py-0.5 text-[11px] font-mono font-bold bg-high text-card rounded-sm">
                                  Khẩn cấp
                                </span>
                              )}
                              {request.recommendation_basis === 'SCORE' && (
                                <span className="inline-flex items-center px-2 py-0.5 text-[11px] font-mono font-semibold bg-sunk text-ink border border-rule rounded-sm">
                                  Theo điểm
                                </span>
                              )}
                            </div>
                          )}
                          <h3
                            className="font-display text-lg font-semibold text-ink whitespace-nowrap"
                            title={card.optionTypes.join(' · ')}
                          >
                            {card.title}
                          </h3>
                          <p className="text-xs text-ink-2">{card.subtitle}</p>
                          <p className="font-mono text-xs text-ink-2 pt-0.5">
                            Dự kiến giao <strong className="text-ink">{deliveryDateFormatted}</strong>
                          </p>
                        </div>
                        {renderScoreBlock(line, true)}
                      </div>

                      {/* Supplier Name & Code */}
                      <div className="p-3 bg-paper/70 border border-rule rounded-sm flex items-center justify-between gap-2">
                        <div className="min-w-0">
                          <span className="eyebrow block">Nhà cung cấp</span>
                          <div className="text-sm break-words">
                            <strong className="font-semibold text-ink">
                              {line.supplier_name || line.supplier_code}
                            </strong>
                            {line.supplier_code && line.supplier_code !== line.supplier_name && (
                              <>
                                {' '}· <span className="font-mono text-xs text-ink-3">{line.supplier_code}</span>
                              </>
                            )}
                          </div>
                        </div>
                        <div className="text-right shrink-0">
                          <span className="eyebrow block">Thành tiền ({line.qty || qty} đv)</span>
                          <Money
                            value={lineTotal}
                            currency={request.currency}
                            size="lg"
                            className="font-bold text-ink"
                          />
                        </div>
                      </div>

                      {/* Visual comparison bars */}
                      <div className="space-y-3 text-xs font-mono tabular-nums">
                        <div>
                          <div className="flex justify-between mb-1">
                            <span className="text-ink-2">Đơn giá</span>
                            <Money
                              value={line.unit_price}
                              currency={request.currency}
                              size="sm"
                              unit="đv"
                              className="font-semibold text-ink"
                            />
                          </div>
                          <div className="w-full h-1.5 bg-sunk border border-rule rounded-sm overflow-hidden">
                            <div className="h-full bg-brand" style={{ width: `${pricePct}%` }} />
                          </div>
                        </div>

                        <div>
                          <div className="flex justify-between mb-1">
                            <span className="text-ink-2">Thời gian giao hàng</span>
                            <span className="font-semibold text-ink">{line.lead_time_days} ngày</span>
                          </div>
                          <div className="w-full h-1.5 bg-sunk border border-rule rounded-sm overflow-hidden">
                            <div className="h-full bg-med" style={{ width: `${leadPct}%` }} />
                          </div>
                        </div>

                        <div>
                          <div className="flex justify-between mb-1">
                            <span className="text-ink-2">Tỉ lệ giao đúng hạn</span>
                            <span className="font-semibold text-low">
                              {fmtPercent(line.on_time_rate, 1)}
                            </span>
                          </div>
                          <div className="w-full h-1.5 bg-sunk border border-rule rounded-sm overflow-hidden">
                            <div className="h-full bg-low" style={{ width: `${onTimePct}%` }} />
                          </div>
                        </div>

                        <div
                          className="cursor-help"
                          title="0,5 × độ chính xác phân vị + 0,5 × tỉ lệ giao đúng hạn"
                        >
                          <div className="flex justify-between mb-1">
                            <span className="text-ink-2">Độ tin cậy dự báo</span>
                            <span className="font-semibold text-ink">{confLabel}</span>
                          </div>
                          <div className="w-full h-1.5 bg-sunk border border-rule rounded-sm overflow-hidden">
                            <div
                              className="h-full bg-ink-2"
                              style={{ width: `${confBarWidth}%` }}
                            />
                          </div>
                        </div>
                      </div>

                      {renderQuoteNote(line)}
                    </div>

                    <div className="mt-4">{renderCardReasonSection(card)}</div>
                  </article>
                )
              })}
            </div>
          )}
        </section>
      )}

      {/* F2: Lịch sử đổi phương án (chỉ hiện khi có dữ liệu) */}
      {optionChanges.length > 0 && (
        <section className="card overflow-hidden">
          <div className="card-head">
            <h2 className="card-title">Lịch sử đổi phương án</h2>
            <span className="font-mono text-xs text-ink-3 tabular-nums">
              {optionChanges.length} lần đổi
            </span>
          </div>
          <div className="divide-y divide-rule">
            {optionChanges.map((chg) => (
              <div key={chg.id} className="p-4 space-y-1.5 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono font-bold text-ink">
                      {chg.changed_by_name || chg.changed_by_email}
                    </span>
                    <span className="text-ink-2">
                      đổi từ <strong className="text-ink">{chg.from_supplier_name}</strong> →{' '}
                      <strong className="text-brand">{chg.to_supplier_name}</strong>
                    </span>
                  </div>
                  <span className="font-mono text-ink-3 tabular-nums">
                    {fmtAuditTime(chg.changed_at)}
                  </span>
                </div>
                <p className="text-ink-2 leading-relaxed break-words">
                  Lý do: <span className="text-ink">{chg.reason}</span>
                </p>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Forecast Chart & Order Plan (stacked <xl, 3:2 side-by-side on >=xl when order_plan exists) */}
      {(() => {
        const fcSum = request.forecast_summary
        const hasMeanSummary =
          fcSum !== null &&
          fcSum !== undefined &&
          fcSum.total_mean !== null &&
          fcSum.total_low !== null &&
          fcSum.total_high !== null
        const p50TotalLegacy =
          fcSum?.total_p50_28d ??
          (request.forecasts || []).reduce((acc, pt) => acc + (Number(pt.p50) || 0), 0)
        const p90TotalLegacy =
          fcSum?.total_p90_28d ??
          (request.forecasts || []).reduce((acc, pt) => acc + (Number(pt.p90) || 0), 0)
        const selectedOptPlan =
          hasSnapshot && selectedSnapshotOption?.order_plan
            ? selectedSnapshotOption.order_plan
            : null
        const orderPlan = selectedOptPlan ?? request.order_plan ?? null
        const riskRecheck = request.order_plan?.risk_recheck ?? orderPlan?.risk_recheck ?? null
        const netInv = orderPlan ? Number(orderPlan.on_hand || 0) + Number(orderPlan.on_order || 0) : 0

        return (
          <div
            className={
              orderPlan
                ? 'grid grid-cols-1 xl:grid-cols-[3fr_2fr] gap-5 items-start'
                : 'space-y-5'
            }
          >
            {/* Left / Full: Forecast Summary + Chart */}
            <section className="card overflow-hidden min-w-0">
              <div className="card-head">
                <div className="flex items-center gap-2">
                  <TrendingUp className="w-4 h-4 text-brand" />
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="card-title">
                        Dự báo nhu cầu 28 ngày — {skuCode}
                      </h2>
                      {getSeriesBadges(fcSum).map((b, bi) => (
                        <Badge key={bi} variant={b.variant} title={b.title}>
                          {b.label}
                        </Badge>
                      ))}
                    </div>
                    <p className="text-xs text-ink-2">
                      {fcSum?.series_note
                        ? fcSum.series_note
                        : hasMeanSummary
                          ? 'Đường dự báo trung bình (xanh đậm), khoảng P10–P90 theo ngày và trung vị P50 nét chấm'
                          : 'Dải phân vị P10–P90, trung vị P50 và đỉnh cầu P90'}
                    </p>
                  </div>
                </div>
                <span className="font-mono text-xs text-ink-3">Chuỗi 28 ngày</span>
              </div>

              <div className="p-5 space-y-4">
                {/* B3.1: Forecast 28d summary box */}
                {hasMeanSummary ? (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 p-3.5 bg-sunk/55 border border-rule rounded-sm text-xs">
                    <div className="flex flex-wrap items-baseline justify-between gap-2">
                      <span className="text-ink-2">Dự báo trung bình 28 ngày:</span>
                      <strong className="font-mono text-sm font-bold text-brand tabular-nums">
                        {fmtQty(fcSum!.total_mean)} đv
                      </strong>
                    </div>
                    <div className="flex flex-wrap items-baseline justify-between gap-2 sm:border-l sm:border-rule sm:pl-3">
                      <span className="text-ink-2">
                        {fcSum?.interval_calibrated === false
                          ? 'Khoảng thấp–cao (chưa hiệu chỉnh):'
                          : 'Khoảng thấp–cao (khoảng 80%):'}
                      </span>
                      <strong className="font-mono text-sm font-bold text-ink tabular-nums">
                        {fmtQty(fcSum!.total_low)}–{fmtQty(fcSum!.total_high)} đv
                      </strong>
                    </div>
                  </div>
                ) : (
                  <div className="p-3.5 bg-sunk/55 border border-rule rounded-sm text-xs flex flex-wrap items-baseline justify-between gap-2">
                    <span className="text-ink-2">
                      Dự báo: P50 / P90 tổng 28 ngày <span className="text-ink-3">(lần chạy cũ)</span>:
                    </span>
                    <strong className="font-mono text-sm font-bold text-ink tabular-nums">
                      {fmtQty(p50TotalLegacy)} / {fmtQty(p90TotalLegacy)} đv
                    </strong>
                  </div>
                )}

                <ForecastChart data={request.forecasts || []} />

                {showForecastSimNote && bizCtx && (
                  <p className="font-mono text-xs text-ink-3">
                    Trục thời gian theo lịch dữ liệu {bizCtx.data_label} · Ngày nghiệp vụ{' '}
                    {fmtBizDate(bizCtx.business_date)}
                  </p>
                )}
              </div>
            </section>

            {/* Right: Order Plan Ledger (F3: theo phương án đang chọn nếu có) */}
            {orderPlan && (
              <section className="card overflow-hidden min-w-0">
                <div className="card-head">
                  <div>
                    <h2 className="card-title">
                      {selectedOptPlan && selectedSnapshotOption
                        ? `Kế hoạch đặt hàng — phương án đang chọn: ${selectedSnapshotOption.supplier_name || selectedSnapshotOption.supplier_code}`
                        : 'Kế hoạch đặt hàng'}
                    </h2>
                    <p className="text-xs text-ink-2">
                      {selectedOptPlan
                        ? `Đối chiếu từ dự báo #${orderPlan.forecast_run_id ?? '—'}`
                        : `Đối chiếu từ dự báo #${orderPlan.forecast_run_id ?? '—'} · theo phương án Agent khuyến nghị lúc lập phiếu`}
                    </p>
                  </div>
                </div>

                <table className="ledger">
                  <tbody>
                    <tr>
                      <td className="py-2.5 px-4 text-xs text-ink-2">Thời gian chờ hàng</td>
                      <td className="py-2.5 px-4 text-right font-mono text-xs text-ink tabular-nums">
                        {orderPlan.lead_time_days} ngày
                      </td>
                    </tr>
                    <tr>
                      <td className="py-2.5 px-4 text-xs text-ink-2">Nhu cầu trong thời gian chờ</td>
                      <td className="py-2.5 px-4 text-right font-mono text-xs text-ink tabular-nums">
                        {fmtQty(orderPlan.mean_total_lead)} đv
                      </td>
                    </tr>
                    <tr>
                      <td className="py-2.5 px-4 text-xs text-ink-2">
                        Tồn an toàn (thời gian chờ)
                      </td>
                      <td className="py-2.5 px-4 text-right font-mono text-xs text-ink tabular-nums">
                        {fmtQty(orderPlan.safety_stock)} đv
                      </td>
                    </tr>
                    <tr className="bg-sunk/45">
                      <td className="py-2.5 px-4 text-xs font-semibold text-ink">
                        <div>Điểm đặt hàng lại</div>
                        <div className="font-mono text-[11px] font-normal text-ink-3">
                          = nhu cầu chờ hàng + tồn an toàn
                        </div>
                      </td>
                      <td className="py-2.5 px-4 text-right font-mono text-xs font-bold text-ink tabular-nums whitespace-nowrap">
                        {fmtQty(orderPlan.reorder_point)} đv
                      </td>
                    </tr>
                    <tr>
                      <td className="py-2.5 px-4 text-xs text-ink-2">
                        <div>Kỳ phủ hàng</div>
                        <div className="font-mono text-[11px] text-ink-3">
                          ({orderPlan.lead_time_days} chờ + {orderPlan.target_cover_days} phủ)
                        </div>
                      </td>
                      <td className="py-2.5 px-4 text-right font-mono text-xs text-ink tabular-nums whitespace-nowrap">
                        {orderPlan.cover_days} ngày
                      </td>
                    </tr>
                    <tr>
                      <td className="py-2.5 px-4 text-xs text-ink-2">Nhu cầu kỳ phủ hàng</td>
                      <td className="py-2.5 px-4 text-right font-mono text-xs text-ink tabular-nums">
                        {fmtQty(orderPlan.mean_total_cover)} đv
                      </td>
                    </tr>
                    <tr>
                      <td className="py-2.5 px-4 text-xs text-ink-2">Tồn an toàn kỳ phủ hàng</td>
                      <td className="py-2.5 px-4 text-right font-mono text-xs text-ink tabular-nums">
                        {fmtQty(orderPlan.safety_stock_cover)} đv
                      </td>
                    </tr>
                    <tr className="bg-sunk/45">
                      <td className="py-2.5 px-4 text-xs font-semibold text-ink">
                        <div>Mức đặt lên tới</div>
                        <div className="font-mono text-[11px] font-normal text-ink-3">
                          = nhu cầu kỳ phủ + tồn an toàn kỳ phủ
                        </div>
                      </td>
                      <td className="py-2.5 px-4 text-right font-mono text-xs font-bold text-ink tabular-nums whitespace-nowrap">
                        {fmtQty(orderPlan.order_up_to)} đv
                      </td>
                    </tr>
                    <tr>
                      <td className="py-2.5 px-4 text-xs text-ink-2">Tồn hiện có + đang về</td>
                      <td className="py-2.5 px-4 text-right font-mono text-xs text-ink tabular-nums whitespace-nowrap">
                        {orderPlan.on_hand} + {orderPlan.on_order} đv
                      </td>
                    </tr>
                    <tr className="bg-brand-soft/35 border-t-2 border-rule">
                      <td className="py-3 px-4 text-xs font-bold text-ink">
                        <div>Số lượng đề xuất</div>
                        <div className="font-mono text-[11px] font-normal text-ink-3">
                          = làm tròn lên ({fmtQty(orderPlan.order_up_to)} − {netInv})
                        </div>
                      </td>
                      <td className="py-3 px-4 text-right font-mono text-sm font-bold text-brand tabular-nums whitespace-nowrap">
                        {orderPlan.recommended_qty} đv
                      </td>
                    </tr>
                    {riskRecheck && (
                      <tr className="bg-sunk/35 border-t border-rule">
                        <td className="py-2.5 px-4 text-xs text-ink-2">
                          Kiểm tra lại trước khi lập (lúc Agent lập phiếu)
                        </td>
                        <td className="py-2.5 px-4 text-right font-mono text-xs text-ink tabular-nums">
                          Cảnh báo:{' '}
                          {RISK_LEVEL_VI[String(riskRecheck.alert_level || '').toUpperCase()] ||
                            riskRecheck.alert_level ||
                            '—'}{' '}
                          · Tính lại theo NCC được chọn:{' '}
                          <strong>
                            {RISK_LEVEL_VI[String(riskRecheck.recheck_level || '').toUpperCase()] ||
                              riskRecheck.recheck_level ||
                              '—'}
                          </strong>
                          {riskRecheck.reorder_point !== undefined &&
                            riskRecheck.reorder_point !== null
                            ? ` (ROP ${fmtQty(riskRecheck.reorder_point)})`
                            : ''}
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </section>
            )}
          </div>
        )
      })()}

      {/* Vertical Audit Timeline (F6: gộp quyết định và lịch sử đổi phương án theo thời gian) */}
      {(() => {
        const auditItems = [
          ...request.decisions.map((d) => ({
            kind: 'decision' as const,
            key: `dec-${d.id}`,
            at: d.created_at,
            decision: d,
          })),
          ...optionChanges.map((c) => ({
            kind: 'option_change' as const,
            key: `chg-${c.id}`,
            at: c.changed_at,
            change: c,
          })),
        ].sort((a, b) => new Date(a.at).getTime() - new Date(b.at).getTime())

        return (
          <section className="card overflow-hidden">
            <div className="card-head">
              <div className="flex items-center gap-2">
                <Clock className="w-4 h-4 text-brand" />
                <h2 className="card-title">Lịch sử phê duyệt &amp; Kiểm toán (Audit Trail)</h2>
              </div>
              <span className="font-mono text-xs text-ink-3 tabular-nums">
                {auditItems.length} bản ghi
              </span>
            </div>

            <div className="p-5">
              {auditItems.length === 0 ? (
                <div className="p-6 text-xs text-ink-2 text-center border border-dashed border-rule rounded-sm bg-sunk/30">
                  Chưa có quyết định nộp duyệt, đổi phương án hoặc phê duyệt nào được ghi nhận cho phiếu này.
                </div>
              ) : (
                <ol className="relative border-l-2 border-rule ml-3 space-y-4">
                  {auditItems.map((item) => {
                    if (item.kind === 'option_change') {
                      const chg = item.change
                      return (
                        <li key={item.key} className="pl-5 relative">
                          <span className="absolute -left-[9px] top-1.5 w-4 h-4 rounded-full bg-card border-2 border-brand" />
                          <div className="p-3.5 bg-paper/60 border border-rule rounded-sm space-y-1.5">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex items-center gap-2">
                                <span className="font-mono text-xs font-bold text-ink">
                                  {chg.changed_by_name || chg.changed_by_email}
                                </span>
                                <Badge variant="revised" title="SELECT_OPTION">
                                  Đổi phương án
                                </Badge>
                              </div>
                              <span className="font-mono text-xs text-ink-3 tabular-nums">
                                Đổi lúc {fmtAuditTime(chg.changed_at)}
                              </span>
                            </div>
                            <p className="text-xs text-ink-2 leading-relaxed break-words">
                              Từ <strong className="text-ink">{chg.from_supplier_name}</strong> →{' '}
                              <strong className="text-brand">{chg.to_supplier_name}</strong>. Lý do:{' '}
                              <span className="text-ink">{chg.reason}</span>
                            </p>
                          </div>
                        </li>
                      )
                    }
                    const d = item.decision
                    const badgeVariant =
                      d.action === 'APPROVE'
                        ? 'approved'
                        : d.action === 'REJECT'
                          ? 'rejected'
                          : d.action === 'SUBMIT'
                            ? 'pending'
                            : 'draft'
                    return (
                      <li key={item.key} className="pl-5 relative">
                        <span className="absolute -left-[9px] top-1.5 w-4 h-4 rounded-full bg-card border-2 border-brand" />
                        <div className="p-3.5 bg-paper/60 border border-rule rounded-sm space-y-1.5">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                              <span className="font-mono text-xs font-bold text-ink">
                                {d.actor_name}
                              </span>
                              <Badge variant={badgeVariant}>{d.action}</Badge>
                            </div>
                            <span className="font-mono text-xs text-ink-3 tabular-nums">
                              {DECISION_TIME_PREFIX[d.action] || 'Ghi nhận lúc'}{' '}
                              {fmtAuditTime(d.created_at)}
                            </span>
                          </div>
                          <p className="text-xs text-ink-2 leading-relaxed">
                            Lý do: <span className="text-ink">{d.reason || 'Không ghi chú thêm'}</span>
                          </p>
                        </div>
                      </li>
                    )
                  })}
                </ol>
              )}
            </div>
          </section>
        )
      })()}

      {/* Mobile sticky bottom action bar (< 768px) */}
      {hasBottomBarActions && (
        <div className="md:hidden fixed bottom-0 inset-x-0 z-20 bg-card/95 backdrop-blur border-t-2 border-rule p-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] flex items-center gap-2">
          {renderActionButtons(true)}
        </div>
      )}

      {/* F2: Modal Đổi phương án */}
      <Modal
        isOpen={selectModalOpen}
        onClose={() => {
          if (!selectOptionMutation.isPending) {
            setSelectModalOpen(false)
            setSelectError(null)
          }
        }}
        title={`Đổi phương án cho phiếu ${request.code}`}
        maxWidthClass="max-w-2xl"
      >
        {(() => {
          const chosenOption =
            snapshotOptions.find((o) => o.id === targetOptionId) || null
          const trimmedReasonLen = selectReason.trim().length
          const canConfirmChange =
            Boolean(chosenOption) &&
            trimmedReasonLen >= minReasonChars &&
            !selectOptionMutation.isPending

          return (
            <form onSubmit={handleConfirmSelectOption} className="space-y-4" noValidate>
              {selectError && (
                <div
                  role="alert"
                  className="p-3 rounded-sm border border-high bg-high-soft text-high text-xs font-medium"
                >
                  {selectError}
                </div>
              )}

              <fieldset className="space-y-2">
                <legend className="label">1. Chọn phương án nhà cung cấp</legend>
                <div className="space-y-2">
                  {snapshotOptions.map((opt) => {
                    const isCurrent = opt.is_selected
                    const isBlocked = opt.compliance_status === 'BLOCKED'
                    const isWarn = opt.compliance_status === 'WARN'
                    const isDisabled = isCurrent || isBlocked
                    const isChecked = targetOptionId === opt.id
                    const statusMeta = getComplianceStatusMeta(opt.compliance_status)
                    const visibleChecks = getVisibleOptionChecks(opt)
                    const hardChecks = visibleChecks.filter((c) => c.severity === 'HARD')
                    const warnChecks = visibleChecks.filter(
                      (c) => c.severity === 'SOFT' || c.severity === 'UNCHECKED'
                    )

                    return (
                      <label
                        key={opt.id}
                        className={`block p-3 rounded-sm border transition-colors ${isDisabled
                          ? 'bg-sunk/55 border-rule opacity-70 cursor-not-allowed'
                          : isChecked
                            ? 'bg-brand-soft/35 border-2 border-brand cursor-pointer'
                            : 'bg-paper/60 border-rule hover:border-ink/40 cursor-pointer'
                          }`}
                      >
                        <div className="flex items-start gap-3">
                          <input
                            type="radio"
                            name="select-option-radio"
                            value={opt.id}
                            checked={isChecked}
                            disabled={isDisabled}
                            onChange={() => {
                              setTargetOptionId(opt.id)
                              setSelectError(null)
                            }}
                            className="mt-1 accent-[rgb(var(--brand))]"
                          />
                          <div className="flex-1 min-w-0 space-y-1">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="font-semibold text-sm text-ink">
                                  {opt.supplier_name || opt.supplier_code}
                                </span>
                                {isCurrent && (
                                  <span className="font-mono text-[11px] text-ink-2 border border-rule bg-card px-1.5 py-0.5 rounded-sm">
                                    đang chọn
                                  </span>
                                )}
                                {opt.is_recommended && (
                                  <Badge variant="info">Agent khuyến nghị</Badge>
                                )}
                              </div>
                              <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
                            </div>

                            <div className="font-mono text-xs text-ink-2 tabular-nums flex flex-wrap gap-x-3 gap-y-0.5">
                              <span>SL: {opt.qty} đv</span>
                              <span>
                                Đơn giá sau CK:{' '}
                                {formatAmount(opt.net_unit_price, request.currency)}{' '}
                                {request.currency}
                              </span>
                              <span>
                                Tổng:{' '}
                                {formatAmount(opt.total_after_discount, request.currency)}{' '}
                                {request.currency}
                              </span>
                              <span>Về: {fmtBizDate(opt.eta_date)}</span>
                            </div>

                            {isBlocked && hardChecks.length > 0 && (
                              <div className="text-xs text-high pt-1 space-y-0.5">
                                {hardChecks.map((hc, i) => (
                                  <div key={i}>
                                    {getComplianceCheckMeta(hc.code).label}: {hc.message_vi}
                                  </div>
                                ))}
                              </div>
                            )}

                            {!isBlocked && isWarn && warnChecks.length > 0 && (
                              <div className="text-xs text-med pt-1 space-y-0.5">
                                {warnChecks.map((wc, i) => (
                                  <div key={i}>
                                    {getComplianceCheckMeta(wc.code).label}: {wc.message_vi}
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        </div>
                      </label>
                    )
                  })}
                </div>
              </fieldset>

              <div>
                <div className="flex items-baseline justify-between gap-2 mb-1.5">
                  <label htmlFor="select-option-reason" className="label mb-0">
                    2. Lý do đổi phương án <span className="text-high">* (bắt buộc)</span>
                  </label>
                  <span
                    className={`font-mono text-[11px] tabular-nums ${trimmedReasonLen >= minReasonChars ? 'text-low' : 'text-ink-3'
                      }`}
                  >
                    {trimmedReasonLen}/{minReasonChars} ký tự tối thiểu
                  </span>
                </div>
                <textarea
                  id="select-option-reason"
                  rows={3}
                  value={selectReason}
                  onChange={(e) => {
                    setSelectReason(e.target.value)
                    if (selectError) setSelectError(null)
                  }}
                  placeholder={`Nhập lý do đổi phương án (tối thiểu ${minReasonChars} ký tự, không tính khoảng trắng đầu/cuối)...`}
                  className="field"
                />
              </div>

              {/* 3. Xem trước trước -> sau (F4: đơn giá sau CK, so với ngày hết hàng, cảnh báo về muộn) */}
              <div className="space-y-1.5">
                <div className="label mb-0">3. Xem trước thay đổi (Trước → Sau)</div>
                {chosenOption && selectedSnapshotOption ? (
                  (() => {
                    const earliestValid = curSel?.earliest_valid ?? null
                    const laterThanEarliestDays =
                      earliestValid?.eta_date
                        ? calcSignedDaysDiff(chosenOption.eta_date, earliestValid.eta_date)
                        : null
                    return (
                      <div className="border border-rule rounded-sm bg-sunk/40 p-3 text-xs space-y-1.5 font-mono tabular-nums">
                        <div className="grid grid-cols-[120px_1fr] gap-2">
                          <span className="text-ink-3">NCC</span>
                          <span className="text-ink">
                            {selectedSnapshotOption.supplier_name} →{' '}
                            <strong className="text-brand">{chosenOption.supplier_name}</strong>
                          </span>
                        </div>
                        <div className="grid grid-cols-[120px_1fr] gap-2">
                          <span className="text-ink-3">Số lượng</span>
                          <span className="text-ink">
                            {selectedSnapshotOption.qty} đv →{' '}
                            <strong className="text-brand">{chosenOption.qty} đv</strong>
                          </span>
                        </div>
                        <div className="grid grid-cols-[120px_1fr] gap-2">
                          <span className="text-ink-3">Đơn giá sau CK</span>
                          <span className="text-ink">
                            {formatAmount(selectedSnapshotOption.net_unit_price, request.currency)}{' '}
                            {request.currency} →{' '}
                            <strong className="text-brand">
                              {formatAmount(chosenOption.net_unit_price, request.currency)}{' '}
                              {request.currency}
                            </strong>
                          </span>
                        </div>
                        <div className="grid grid-cols-[120px_1fr] gap-2">
                          <span className="text-ink-3">Tổng tiền</span>
                          <span className="text-ink">
                            {formatAmount(
                              selectedSnapshotOption.total_after_discount,
                              request.currency
                            )}{' '}
                            {request.currency} →{' '}
                            <strong className="text-brand">
                              {formatAmount(chosenOption.total_after_discount, request.currency)}{' '}
                              {request.currency}
                            </strong>
                          </span>
                        </div>
                        <div className="grid grid-cols-[120px_1fr] gap-2">
                          <span className="text-ink-3">Ngày về</span>
                          <span className="text-ink">
                            {fmtBizDate(selectedSnapshotOption.eta_date)} →{' '}
                            <strong className="text-brand">
                              {fmtBizDate(chosenOption.eta_date)}
                            </strong>
                          </span>
                        </div>
                        {stockoutDateEstimate && (
                          <div className="grid grid-cols-[120px_1fr] gap-2">
                            <span className="text-ink-3">
                              So với ngày hết hàng ({fmtBizDate(stockoutDateEstimate)})
                            </span>
                            <span className="text-ink">
                              {formatVsStockout(
                                selectedSnapshotOption.eta_date,
                                stockoutDateEstimate
                              )}{' '}
                              →{' '}
                              <strong className="text-high">
                                {formatVsStockout(chosenOption.eta_date, stockoutDateEstimate)}
                              </strong>
                            </span>
                          </div>
                        )}
                        {laterThanEarliestDays !== null && laterThanEarliestDays > 0 && (
                          <div className="mt-2 pt-2 border-t border-high/30 text-high font-sans font-medium">
                            Về muộn hơn phương án hợp lệ sớm nhất ({earliestValid?.supplier_name},{' '}
                            {fmtBizDate(earliestValid?.eta_date)}) {laterThanEarliestDays} ngày.
                          </div>
                        )}
                      </div>
                    )
                  })()
                ) : (
                  <div className="border border-dashed border-rule rounded-sm bg-sunk/25 p-3 text-xs text-ink-3">
                    Chọn một phương án hợp lệ ở trên để xem trước thay đổi trước → sau.
                  </div>
                )}
              </div>

              <div className="flex items-center justify-end gap-2 pt-3 border-t border-rule">
                <button
                  type="button"
                  onClick={() => setSelectModalOpen(false)}
                  disabled={selectOptionMutation.isPending}
                  className="btn btn-ghost"
                >
                  Hủy bỏ
                </button>
                <button
                  type="submit"
                  disabled={!canConfirmChange}
                  className="btn btn-primary"
                >
                  {selectOptionMutation.isPending && <Spinner size="sm" />}
                  <span>Xác nhận đổi</span>
                </button>
              </div>
            </form>
          )
        })()}
      </Modal>

      {/* Confirmation Modal for Approve / Reject / Revise */}
      <Modal
        isOpen={Boolean(actionModal)}
        onClose={() => {
          if (!decisionMutation.isPending) {
            setActionModal(null)
            setReasonError(null)
          }
        }}
        title={
          actionModal === 'APPROVE'
            ? `Đóng dấu phê duyệt phiếu ${request.code}`
            : actionModal === 'REJECT'
              ? `Từ chối phiếu đề xuất ${request.code}`
              : `Yêu cầu chỉnh sửa phiếu ${request.code}`
        }
      >
        <form onSubmit={handleConfirmDecision} className="space-y-4" noValidate>
          {reasonError && (
            <div
              role="alert"
              className="p-2.5 rounded-sm border border-high bg-high-soft text-high text-xs font-medium"
            >
              {reasonError}
            </div>
          )}

          <div>
            <div className="flex items-baseline justify-between gap-2 mb-1.5">
              <label htmlFor="decision-reason" className="label mb-0">
                Lý do ghi vào sổ kiểm toán <span className="text-high">* (bắt buộc)</span>
              </label>
              {(actionModal === 'REJECT' || actionModal === 'REVISE') && (
                <span
                  className={`font-mono text-[11px] tabular-nums ${
                    reason.trim().length >= minReasonChars ? 'text-low' : 'text-ink-3'
                  }`}
                >
                  {reason.trim().length}/{minReasonChars} ký tự tối thiểu
                </span>
              )}
            </div>
            <textarea
              id="decision-reason"
              rows={3}
              value={reason}
              onChange={(e) => {
                setReason(e.target.value)
                if (reasonError) setReasonError(null)
              }}
              placeholder={
                actionModal === 'APPROVE'
                  ? 'Nhập ghi chú phê duyệt phương án nhà cung cấp...'
                  : 'Nhập lý do từ chối hoặc yêu cầu điều chỉnh số lượng/nhà cung cấp...'
              }
              className="field"
            />
          </div>

          <div className="flex items-center justify-end gap-2 pt-3 border-t border-rule">
            <button
              type="button"
              onClick={() => setActionModal(null)}
              disabled={decisionMutation.isPending}
              className="btn btn-ghost"
            >
              Hủy bỏ
            </button>
            <button
              type="submit"
              disabled={decisionMutation.isPending}
              className={`btn ${actionModal === 'APPROVE'
                ? 'btn-primary'
                : actionModal === 'REJECT'
                  ? 'btn-danger'
                  : 'btn-warn'
                }`}
            >
              {decisionMutation.isPending && <Spinner size="sm" />}
              <span>
                {actionModal === 'APPROVE'
                  ? 'Xác nhận phê duyệt'
                  : actionModal === 'REJECT'
                    ? 'Xác nhận từ chối'
                    : 'Gửi yêu cầu sửa'}
              </span>
            </button>
          </div>
        </form>
      </Modal>
    </div>
  )
}

export default RequestDetail
