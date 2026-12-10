import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { ArrowUpRight, AlertTriangle, ChevronDown, ChevronRight, RotateCcw, SendHorizontal } from 'lucide-react'
import {
  runAgent,
  getAgentRuns,
  getAgentRunDetail,
  hideAgentRun,
  hideAllAgentRuns,
  restoreAgentRun,
} from '../api/agent'
import { getRequest, getRequests, lookupRequestIdsByCodes } from '../api/requests'
import { formatAmount } from '../components/money.ts'
import Modal from '../components/Modal'
import Money from '../components/Money.tsx'
import { renderCitedText } from '../components/RunSlip'
import Spinner from '../components/Spinner'
import ToolTimeline, {
  TOOL_STEPS,
  classifyToolCalls,
  formatForecastSummaryLine,
  getToolLabel,
} from '../components/ToolTimeline'
import { fmtNumber, fmtQty } from '../components/format'
import { useAuthStore } from '../store/authStore'
import type { AgentRun, AgentToolCall } from '../types'

const PAGE_SIZE = 20

const SAMPLE_PROMPTS = [
  {
    tag: 'FOODS_3_625 @ CA_1 · Kiểm tra & lập đề xuất',
    prompt:
      'Kiểm tra SKU FOODS_3_625 tại CA_1, nếu có nguy cơ hết hàng thì so sánh nhà cung cấp và tạo đề xuất mua.',
  },
  {
    tag: 'FOODS_3_795 @ CA_1 · Rủi ro đứt hàng cao',
    prompt:
      'Phân tích rủi ro tồn kho SKU FOODS_3_795 tại cửa hàng CA_1, so sánh nhà cung cấp và tạo đề xuất mua hàng.',
  },
  {
    tag: 'FOODS_2_074 @ CA_1 · Đối chiếu 3 nhà cung cấp',
    prompt:
      'Đánh giá báo giá và xếp hạng 3 phương án nhà cung cấp cho SKU FOODS_2_074 tại cửa hàng CA_1, nếu cần thì tạo đề xuất mua.',
  },
]

const VIEWER_SAMPLE_PROMPTS = [
  {
    tag: 'FOODS_3_795 @ CA_1 · Dự báo tuần sau',
    prompt: 'Tuần sau SKU FOODS_3_795 tại cửa hàng CA_1 dự báo bán khoảng bao nhiêu đơn vị?',
  },
  {
    tag: 'FOODS_3_625 @ CA_1 · Kiểm tra tồn kho',
    prompt: 'Kiểm tra tình trạng tồn kho và số ngày đủ hàng hiện tại của SKU FOODS_3_625 tại CA_1.',
  },
  {
    tag: 'FOODS_2_074 @ CA_1 · Dự báo 28 ngày & tồn kho',
    prompt: 'Xem dự báo nhu cầu 28 ngày tới và mức tồn kho hiện có của SKU FOODS_2_074 tại cửa hàng CA_1.',
  },
]

const AUDIT_SUGGESTION_PROMPTS = [
  'Phiếu nào đã duyệt mà phương án được chọn có cảnh báo hợp đồng?',
  'Những phiếu nào quản lý đổi phương án so với Agent? Lý do là gì?',
  'Phiếu PR-20261205-0001 có tuân thủ hợp đồng không, căn cứ khoản nào?',
  'NCC nào đang lệch dữ liệu với hợp đồng (MOQ, thời gian giao, giá vượt trần)?',
  'Tổng giá trị phiếu đã duyệt với NCC giao chậm (FOODS) là bao nhiêu?',
]

const STATUS_LABELS: Record<string, string> = {
  SUCCEEDED: 'Thành công',
  FAILED: 'Thất bại',
  RUNNING: 'Đang chạy',
}

const RISK_LABELS: Record<string, string> = {
  HIGH: 'Cao',
  MEDIUM: 'Trung bình',
  LOW: 'Thấp',
  NONE: 'An toàn',
}

const OPTION_VI_LABELS: Record<string, string> = {
  FASTEST: 'Nhanh nhất',
  BALANCED: 'Cân bằng',
  CHEAPEST: 'Rẻ nhất',
}

const VN_DATE_FMT = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Ho_Chi_Minh',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})

function getVnDateParts(d: Date): { yyyy: string; mm: string; dd: string; dayIndex: number } | null {
  if (Number.isNaN(d.getTime())) return null
  const ymd = VN_DATE_FMT.format(d)
  const m = ymd.match(/^(\d{4})-(\d{2})-(\d{2})$/)
  if (!m) return null
  const yyyy = m[1]
  const mm = m[2]
  const dd = m[3]
  const dayIndex = Math.round(Date.UTC(Number(yyyy), Number(mm) - 1, Number(dd)) / 86400000)
  return { yyyy, mm, dd, dayIndex }
}

function formatHHmm(iso?: string): string {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    if (Number.isNaN(d.getTime())) return '—'
    return d.toLocaleTimeString('vi-VN', {
      timeZone: 'Asia/Ho_Chi_Minh',
      hour: '2-digit',
      minute: '2-digit',
    })
  } catch {
    return '—'
  }
}

function getVnDateGroupLabel(iso?: string): string {
  if (!iso) return '—'
  const itemParts = getVnDateParts(new Date(iso))
  const nowParts = getVnDateParts(new Date())
  if (!itemParts || !nowParts) return '—'

  const diffDays = nowParts.dayIndex - itemParts.dayIndex
  if (diffDays <= 0) return 'Hôm nay'
  if (diffDays === 1) return 'Hôm qua'
  return `${itemParts.dd}/${itemParts.mm}/${itemParts.yyyy}`
}

function formatElapsedMmSs(seconds: number): string {
  const m = Math.floor(seconds / 60)
  const s = seconds % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

function extractSkuPair(text?: string): string | null {
  if (!text) return null
  const skuMatch = text.match(/(FOODS|HOBBIES|HOUSEHOLD)_\d+_\d+/)
  const storeMatch = text.match(/\b(CA|TX|WI)_\d\b/)
  if (skuMatch && storeMatch) return `${skuMatch[0]} @ ${storeMatch[0]}`
  if (skuMatch) return skuMatch[0]
  return null
}

function getHistoryTitle(run: AgentRun, clientPrompt?: string): string {
  const p = (clientPrompt || run.prompt || '').trim()
  if (p) {
    return p.length > 42 ? `${p.slice(0, 42)}…` : p
  }
  const pair = extractSkuPair(run.output_text)
  if (pair) return pair
  return `Phiên #${run.id}`
}

interface ToolSummaryRow {
  label: string
  value: string
}

function extractToolDataSummary(toolCalls?: AgentToolCall[]): ToolSummaryRow[] {
  if (!Array.isArray(toolCalls) || toolCalls.length === 0) return []
  const rows: ToolSummaryRow[] = []

  // 1. get_stock_risk
  const stockTc = toolCalls.find((t) => t.tool_name === 'get_stock_risk') as any
  const stockRes = stockTc?.result
  if (stockRes && typeof stockRes === 'object' && !stockRes.error) {
    const isExcess = String(stockRes.risk_type || '').toUpperCase() === 'EXCESS'
    const parts: string[] = []
    if (isExcess) {
      const dosTxt =
        stockRes.days_of_supply_display ||
        (typeof stockRes.days_of_supply === 'number' ? fmtQty(stockRes.days_of_supply) : '∞')
      parts.push(`Dư hàng · đủ bán ${dosTxt} ngày`)
      if (typeof stockRes.risk_level === 'string') {
        parts.push(`Mức ${RISK_LABELS[stockRes.risk_level] || stockRes.risk_level}`)
      }
      if (typeof stockRes.net_inventory === 'number') {
        parts.push(`Tổng tồn ${stockRes.net_inventory} đv`)
      }
      if (stockRes.suggested_action) {
        parts.push(String(stockRes.suggested_action))
      }
    } else {
      if (typeof stockRes.risk_level === 'string') {
        parts.push(`Mức ${RISK_LABELS[stockRes.risk_level] || stockRes.risk_level}`)
      }
      if (typeof stockRes.on_hand === 'number') {
        parts.push(`Tồn ${stockRes.on_hand} đv`)
      }
      if (typeof stockRes.days_of_cover === 'number') {
        parts.push(`Đủ hàng ${fmtQty(stockRes.days_of_cover)} ngày`)
      }
    }
    if (parts.length > 0) {
      rows.push({ label: 'Rủi ro tồn kho', value: parts.join(' · ') })
    }
  }

  // 2. get_forecasts_summary
  const fcTc = toolCalls.find((t) => t.tool_name === 'get_forecasts_summary') as any
  const fcProd = fcTc?.result?.products?.[0]
  const fcLine = formatForecastSummaryLine(fcProd)
  if (fcLine) {
    rows.push({ label: 'Dự báo nhu cầu', value: fcLine })
  } else if (typeof stockRes?.forecast_28d_total === 'number') {
    rows.push({
      label: 'Dự báo nhu cầu',
      value: `${stockRes.forecast_28d_total_display || fmtQty(stockRes.forecast_28d_total)} đv`,
    })
  }

  // 3. evaluate_supplier_options
  const evalTc = toolCalls.find((t) => t.tool_name === 'evaluate_supplier_options') as any
  const evalRes = evalTc?.result
  if (evalRes && typeof evalRes === 'object' && evalRes.options) {
    const recKey = String(evalRes.recommended_option || 'BALANCED').toUpperCase()
    const recOpt = evalRes.options[recKey] || Object.values(evalRes.options)[0]
    if (recOpt && typeof recOpt === 'object') {
      const optParts: string[] = []
      const optType = String((recOpt as any).option_type || recKey)
      optParts.push(OPTION_VI_LABELS[optType] || optType)
      const supName = (recOpt as any).supplier_name || (recOpt as any).supplier_code
      if (supName) optParts.push(String(supName))
      if (typeof (recOpt as any).unit_price === 'number') {
        optParts.push(`${formatAmount((recOpt as any).unit_price, 'USD')} USD / đv`)
      }
      if (typeof (recOpt as any).lead_time_days === 'number') {
        optParts.push(`Giao ${(recOpt as any).lead_time_days} ngày`)
      }
      if (optParts.length > 0) {
        rows.push({ label: 'Phương án khuyến nghị', value: optParts.join(' · ') })
      }
    }
  }

  return rows
}

export const AgentChat: React.FC = () => {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { user } = useAuthStore()
  const isViewer = user?.role === 'VIEWER'
  const showAuditSuggestions =
    user?.role === 'VIEWER' || user?.role === 'MANAGER' || user?.role === 'ADMIN'
  const activeSamplePrompts = isViewer ? VIEWER_SAMPLE_PROMPTS : SAMPLE_PROMPTS

  const [prompt, setPrompt] = useState('')
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null)
  const [freshRun, setFreshRun] = useState<AgentRun | null>(null)
  const [justStampedId, setJustStampedId] = useState<number | null>(null)
  const [pendingPrompt, setPendingPrompt] = useState<string | null>(null)
  const [pendingStartedIso, setPendingStartedIso] = useState<string | null>(null)
  const [lastErrorDetail, setLastErrorDetail] = useState<string | null>(null)
  const [clientPrompts, setClientPrompts] = useState<Record<number, string>>({})
  const [toolsExpanded, setToolsExpanded] = useState(false)
  const [historyDrawerOpen, setHistoryDrawerOpen] = useState(false)
  const [auditPopoverOpen, setAuditPopoverOpen] = useState(false)
  const [elapsedSec, setElapsedSec] = useState(0)

  const [extraRuns, setExtraRuns] = useState<AgentRun[]>([])
  const [loadingMore, setLoadingMore] = useState(false)
  const [hiddenIds, setHiddenIds] = useState<Set<number>>(() => new Set())
  const [clearAllModalOpen, setClearAllModalOpen] = useState(false)

  const composerRef = useRef<HTMLTextAreaElement | null>(null)
  const auditPopoverRef = useRef<HTMLDivElement | null>(null)
  const scrollEndRef = useRef<HTMLDivElement | null>(null)
  const inFlightHidesRef = useRef<Map<number, Promise<any>>>(new Map())

  useEffect(() => {
    setExtraRuns([])
    setHiddenIds(new Set())
    setSelectedRunId(null)
    setFreshRun(null)
    setAuditPopoverOpen(false)
  }, [user?.id])

  useEffect(() => {
    if (!auditPopoverOpen) return
    const handleMouseDown = (e: MouseEvent) => {
      if (auditPopoverRef.current && !auditPopoverRef.current.contains(e.target as Node)) {
        setAuditPopoverOpen(false)
      }
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setAuditPopoverOpen(false)
        composerRef.current?.focus()
      }
    }
    document.addEventListener('mousedown', handleMouseDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handleMouseDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [auditPopoverOpen])

  const { data: firstPage, isLoading: loadingRuns } = useQuery({
    queryKey: ['agent-runs', user?.id],
    queryFn: async () => {
      const res = await getAgentRuns({ limit: PAGE_SIZE, offset: 0 })
      return res.data
    },
  })

  const rawCombinedRuns = useMemo(() => {
    const first = firstPage?.items ?? []
    const map = new Map<number, AgentRun>()
    first.forEach((r) => map.set(r.id, r))
    extraRuns.forEach((r) => {
      if (!map.has(r.id)) map.set(r.id, r)
    })
    return Array.from(map.values())
  }, [firstPage, extraRuns])

  const visibleRuns = useMemo(() => {
    return rawCombinedRuns
      .filter((r) => !hiddenIds.has(r.id))
      .sort((a, b) => {
        const ta = new Date(a.started_at).getTime() || 0
        const tb = new Date(b.started_at).getTime() || 0
        return tb - ta || b.id - a.id
      })
  }, [rawCombinedRuns, hiddenIds])

  const hiddenInLoadedCount = useMemo(() => {
    let cnt = 0
    rawCombinedRuns.forEach((r) => {
      if (hiddenIds.has(r.id)) cnt += 1
    })
    return cnt
  }, [rawCombinedRuns, hiddenIds])

  const effectiveTotal = Math.max(
    visibleRuns.length,
    (firstPage?.total ?? 0) - hiddenInLoadedCount
  )
  const remainingRunsCount = Math.max(0, effectiveTotal - visibleRuns.length)

  const handleLoadMore = async () => {
    if (loadingMore || remainingRunsCount <= 0) return
    setLoadingMore(true)
    try {
      const offset = visibleRuns.length
      const res = await getAgentRuns({ limit: PAGE_SIZE, offset })
      const fetched = res.data.items || []
      if (fetched.length > 0) {
        setExtraRuns((prev) => {
          const seen = new Set(prev.map((x) => x.id))
          const next = [...prev]
          fetched.forEach((it) => {
            if (!seen.has(it.id)) {
              seen.add(it.id)
              next.push(it)
            }
          })
          return next
        })
      }
    } catch (err: any) {
      const detail = err?.response?.data?.detail || 'Không thể tải thêm lịch sử phiên.'
      toast.error(typeof detail === 'string' ? detail : 'Không thể tải thêm lịch sử phiên.')
    } finally {
      setLoadingMore(false)
    }
  }

  const { data: selectedRunDetail, isLoading: loadingDetail } = useQuery({
    queryKey: ['agent-run', selectedRunId],
    queryFn: async () => {
      const res = await getAgentRunDetail(selectedRunId!)
      return res.data
    },
    enabled: Boolean(selectedRunId) && !hiddenIds.has(selectedRunId!),
    retry: false,
  })

  const runMutation = useMutation({
    mutationFn: (p: string) => runAgent(p),
    onMutate: (p: string) => {
      setPendingPrompt(p)
      setPendingStartedIso(new Date().toISOString())
      setLastErrorDetail(null)
      setFreshRun(null)
      setSelectedRunId(null)
      setToolsExpanded(false)
      setElapsedSec(0)
    },
    onSuccess: (res, sentPrompt) => {
      const data = res.data
      if (data.id) {
        setClientPrompts((prev) => ({ ...prev, [data.id]: sentPrompt }))
        setSelectedRunId(data.id)
        setJustStampedId(data.id)
      }
      setFreshRun({ ...data, prompt: sentPrompt })
      setPendingPrompt(null)
      if (data.status === 'FAILED' || data.status === 'ERROR') {
        toast.error(data.error_message || data.output_text || 'Phiên chạy Agent không thành công.')
      } else {
        toast.success(
          data.purchase_request_code
            ? `Đã lập phiếu nháp ${data.purchase_request_code}!`
            : 'Agent đã hoàn tất phân tích!'
        )
      }
      queryClient.invalidateQueries({ queryKey: ['agent-runs'] })
      queryClient.invalidateQueries({ queryKey: ['requests'] })
    },
    onError: (err: any) => {
      const detail =
        err?.response?.data?.detail ||
        err?.message ||
        'Không thể kết nối tới máy chủ hoặc mô hình Qwen 2.5 7B (Ollama).'
      const msg = typeof detail === 'string' ? detail : JSON.stringify(detail)
      setLastErrorDetail(msg)
      toast.error(msg)
    },
  })

  const clearAllMutation = useMutation({
    mutationFn: () => hideAllAgentRuns(),
    onSuccess: (res) => {
      const count = res.data?.hidden ?? effectiveTotal
      setClearAllModalOpen(false)
      setSelectedRunId(null)
      setFreshRun(null)
      setPendingPrompt(null)
      setLastErrorDetail(null)
      setExtraRuns([])
      setHiddenIds(new Set())
      queryClient.invalidateQueries({ queryKey: ['agent-runs'] })
      toast.success(`Đã ẩn ${count} phiên`)
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể ẩn toàn bộ lịch sử lúc này.'
      toast.error(typeof detail === 'string' ? detail : 'Có lỗi xảy ra!')
    },
  })

  // Live timer while mutation isPending
  useEffect(() => {
    if (!runMutation.isPending) return
    const t0 = Date.now()
    const timer = window.setInterval(() => {
      setElapsedSec(Math.floor((Date.now() - t0) / 1000))
    }, 500)
    return () => window.clearInterval(timer)
  }, [runMutation.isPending])

  // Auto-resize composer textarea (1–6 lines)
  useEffect(() => {
    const el = composerRef.current
    if (!el) return
    el.style.overflowY = 'hidden'
    el.style.height = '0px'
    const computed = window.getComputedStyle(el)
    const borderV =
      (parseFloat(computed.borderTopWidth) || 1) + (parseFloat(computed.borderBottomWidth) || 1)
    const targetHeight = el.scrollHeight + borderV
    const maxHeight = 148
    const nextHeight = Math.min(maxHeight, Math.max(38, Math.ceil(targetHeight)))
    el.style.height = `${nextHeight}px`
    el.style.overflowY = targetHeight > maxHeight ? 'auto' : 'hidden'
  }, [prompt])

  const activeRun: AgentRun | null = useMemo(() => {
    if (runMutation.isPending) return null
    if (selectedRunId && !hiddenIds.has(selectedRunId)) {
      const fromQuery = selectedRunDetail
      const fromFresh = freshRun?.id === selectedRunId ? freshRun : null
      const fromList = visibleRuns.find((r) => r.id === selectedRunId) || null
      return fromQuery || fromFresh || fromList
    }
    if (freshRun && !hiddenIds.has(freshRun.id)) return freshRun
    return null
  }, [runMutation.isPending, selectedRunId, hiddenIds, selectedRunDetail, freshRun, visibleRuns])

  const { data: requestsList = [] } = useQuery({
    queryKey: ['requests', 'ALL'],
    queryFn: async () => {
      const res = await getRequests()
      return res.data
    },
    enabled: Boolean(activeRun?.purchase_request_code && !activeRun?.request_id),
  })

  const resolvedRequestId = useMemo(() => {
    if (activeRun?.request_id) return activeRun.request_id
    if (activeRun?.purchase_request_code) {
      const matched = requestsList.find((r) => r.code === activeRun.purchase_request_code)
      return matched?.id
    }
    return undefined
  }, [activeRun, requestsList])

  const { data: linkedRequest, isLoading: loadingLinkedRequest } = useQuery({
    queryKey: ['request', resolvedRequestId],
    queryFn: async () => {
      const res = await getRequest(resolvedRequestId!)
      return res.data
    },
    enabled: Boolean(resolvedRequestId),
  })

  useEffect(() => {
    if (!runMutation.isPending && !lastErrorDetail && !activeRun && !selectedRunId) return
    scrollEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [runMutation.isPending, activeRun?.id, selectedRunId, lastErrorDetail, toolsExpanded])

  const groupedRuns = useMemo(() => {
    const groups: Array<{ label: string; items: AgentRun[] }> = []
    const byLabel = new Map<string, AgentRun[]>()
    visibleRuns.forEach((run) => {
      const label = getVnDateGroupLabel(run.started_at)
      let bucket = byLabel.get(label)
      if (!bucket) {
        bucket = []
        byLabel.set(label, bucket)
        groups.push({ label, items: bucket })
      }
      bucket.push(run)
    })
    return groups
  }, [visibleRuns])

  const handleNewSession = () => {
    if (runMutation.isPending) return
    setSelectedRunId(null)
    setFreshRun(null)
    setPendingPrompt(null)
    setLastErrorDetail(null)
    setToolsExpanded(false)
    setHistoryDrawerOpen(false)
    setAuditPopoverOpen(false)
    window.setTimeout(() => composerRef.current?.focus(), 20)
  }

  const handleSelectRun = (run: AgentRun) => {
    if (runMutation.isPending) return
    setSelectedRunId(run.id)
    setFreshRun(null)
    setPendingPrompt(null)
    setLastErrorDetail(null)
    setToolsExpanded(false)
    setHistoryDrawerOpen(false)
    setAuditPopoverOpen(false)
  }

  const handleUndoHide = async (runId: number, toastId: string) => {
    toast.dismiss(toastId)
    const pendingHide = inFlightHidesRef.current.get(runId)
    if (pendingHide) {
      try {
        await pendingHide
      } catch {
        return
      }
    }
    setHiddenIds((prev) => {
      const next = new Set(prev)
      next.delete(runId)
      return next
    })
    try {
      await restoreAgentRun(runId)
      queryClient.invalidateQueries({ queryKey: ['agent-runs'] })
    } catch (err: any) {
      setHiddenIds((prev) => new Set(prev).add(runId))
      const detail = err?.response?.data?.detail || 'Không thể hoàn tác phiên đã ẩn.'
      toast.error(typeof detail === 'string' ? detail : 'Không thể hoàn tác phiên đã ẩn.')
    }
  }

  const handleHideRun = (e: React.MouseEvent, run: AgentRun) => {
    e.stopPropagation()
    e.preventDefault()
    if (run.status === 'RUNNING') return

    const runId = run.id
    setHiddenIds((prev) => new Set(prev).add(runId))

    if (selectedRunId === runId || freshRun?.id === runId) {
      setSelectedRunId(null)
      setFreshRun(null)
      setPendingPrompt(null)
      setLastErrorDetail(null)
      setToolsExpanded(false)
    }

    const toastId = toast.custom(
      (t) => (
        <div
          role="status"
          className="px-3.5 py-2.5 bg-card border-2 border-ink rounded-sm shadow-stamp flex items-center gap-3 text-xs text-ink"
        >
          <span>Đã ẩn phiên khỏi lịch sử của bạn</span>
          <button
            type="button"
            onClick={() => handleUndoHide(runId, t.id)}
            className="font-mono font-semibold text-brand hover:underline shrink-0"
          >
            Hoàn tác
          </button>
        </div>
      ),
      { duration: 5000 }
    )

    const p = hideAgentRun(runId)
      .then(() => {
        queryClient.invalidateQueries({ queryKey: ['agent-runs'] })
      })
      .catch((err: any) => {
        toast.dismiss(toastId)
        setHiddenIds((prev) => {
          const next = new Set(prev)
          next.delete(runId)
          return next
        })
        const detail = err?.response?.data?.detail || 'Không thể ẩn phiên này.'
        toast.error(typeof detail === 'string' ? detail : 'Không thể ẩn phiên này.')
      })
      .finally(() => {
        inFlightHidesRef.current.delete(runId)
      })

    inFlightHidesRef.current.set(runId, p)
  }

  const submitPrompt = (textToRun?: string) => {
    if (runMutation.isPending) return
    const target = (textToRun ?? prompt).trim()
    if (!target) return
    setAuditPopoverOpen(false)
    if (textToRun === undefined) {
      setPrompt('')
    }
    runMutation.mutate(target)
  }

  const handleComposerKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      submitPrompt()
    }
  }

  const toolCalls: AgentToolCall[] = activeRun?.tool_calls || []
  const toolClass = useMemo(() => classifyToolCalls(toolCalls), [toolCalls])

  const toolSummaryRows = useMemo(() => {
    if (activeRun?.final_answer) {
      return extractToolDataSummary(toolCalls)
    }
    const textLen = (activeRun?.output_text || '').trim().length
    if (textLen >= 200) return []
    return extractToolDataSummary(toolCalls)
  }, [activeRun?.final_answer, activeRun?.output_text, toolCalls])

  const answerPrCodes = useMemo(() => {
    const txt = activeRun?.final_answer || activeRun?.output_text || ''
    const matches = txt.match(/\bPR-\d{8}-\d{4}\b/gi) || []
    return Array.from(new Set(matches.map((c) => c.toUpperCase()))).sort()
  }, [activeRun?.final_answer, activeRun?.output_text])

  const { data: prIdByCode } = useQuery({
    queryKey: ['pr-code-lookup', answerPrCodes.join(',')],
    queryFn: () => lookupRequestIdsByCodes(answerPrCodes),
    enabled: answerPrCodes.length > 0,
    staleTime: 60_000,
  })

  const toolTotalMs = toolCalls.reduce((sum, tc) => sum + (Number(tc.duration_ms) || 0), 0)
  const toolTotalSec = toolTotalMs / 1000
  const toolLogTitle = useMemo(() => {
    const durSuffix = toolTotalMs > 0 ? ` · ${fmtNumber(toolTotalSec, 2)} s` : ''
    if (toolClass.kind === 'pr_flow') {
      const extra =
        toolClass.lookupCalls.length > 0 ? ` · +${toolClass.lookupCalls.length} tra cứu` : ''
      return `Nhật ký công cụ: ${toolClass.prStepCount}/${TOOL_STEPS.length} bước${extra}${durSuffix}`
    }
    if (toolClass.kind === 'lookup') {
      return `Nhật ký công cụ: ${toolClass.lookupCalls.length} công cụ tra cứu${durSuffix}`
    }
    if (
      activeRun?.tool_calls === undefined &&
      typeof activeRun?.tool_calls_count === 'number' &&
      activeRun.tool_calls_count > 0
    ) {
      return `Nhật ký công cụ: ${activeRun.tool_calls_count} công cụ`
    }
    return 'Nhật ký công cụ: không gọi công cụ'
  }, [toolClass, toolTotalMs, toolTotalSec, activeRun?.tool_calls, activeRun?.tool_calls_count])
  const runTotalSec = useMemo(() => {
    if (activeRun?.duration_ms && activeRun.duration_ms > 0) {
      return activeRun.duration_ms / 1000
    }
    if (!activeRun?.started_at || !activeRun?.finished_at) return 0
    const diff =
      new Date(activeRun.finished_at).getTime() - new Date(activeRun.started_at).getTime()
    return Number.isFinite(diff) && diff > 0 ? diff / 1000 : 0
  }, [activeRun?.duration_ms, activeRun?.started_at, activeRun?.finished_at])
  const modelSec = Math.max(0, runTotalSec - toolTotalSec)

  const isErrorState =
    Boolean(lastErrorDetail) ||
    (activeRun && (activeRun.status === 'FAILED' || activeRun.status === 'ERROR'))

  const sessionLabel = runMutation.isPending
    ? 'Phiên mới'
    : activeRun?.id
      ? `Phiên #${activeRun.id}`
      : 'Phiên mới'

  const userMessageText = runMutation.isPending
    ? pendingPrompt
    : lastErrorDetail && pendingPrompt
      ? pendingPrompt
      : activeRun
        ? clientPrompts[activeRun.id] || activeRun.prompt || null
        : null

  const renderHistoryColumn = () => (
    <div className="flex flex-col h-full bg-sunk/50">
      <div className="p-3 border-b border-rule">
        <button
          type="button"
          onClick={handleNewSession}
          disabled={runMutation.isPending}
          className="btn btn-ghost w-full justify-center"
        >
          + Phiên mới
        </button>
      </div>

      <div className="flex-1 overflow-y-auto py-2">
        {loadingRuns ? (
          <div className="px-3 space-y-2.5 pt-2" aria-label="Đang tải lịch sử phiên">
            {[1, 2, 3, 4, 5].map((n) => (
              <div key={n} className="h-12 rounded-sm shimmer border border-rule/60" />
            ))}
          </div>
        ) : groupedRuns.length === 0 ? (
          <div className="p-5 text-xs text-ink-3 leading-relaxed">
            Chưa có phiên nào. Lịch sử chỉ hiện các phiên do bạn tạo.
          </div>
        ) : (
          <div className="space-y-3">
            {groupedRuns.map((group) => (
              <div key={group.label}>
                <div className="px-3.5 pb-1 font-mono text-[10px] font-semibold uppercase tracking-wider text-ink-3">
                  {group.label}
                </div>
                <div className="space-y-0.5">
                  {group.items.map((run) => {
                    const isSelected = !runMutation.isPending && activeRun?.id === run.id
                    const title = getHistoryTitle(run, clientPrompts[run.id])
                    const failed = run.status === 'FAILED' || run.status === 'ERROR'
                    const isRunning = run.status === 'RUNNING'
                    const prCode = run.purchase_request_code

                    return (
                      <div
                        key={run.id}
                        className={`group relative flex items-stretch transition-colors duration-100 border-l-[3px] ${isSelected
                          ? 'bg-card border-l-brand shadow-sm'
                          : 'border-l-transparent hover:bg-card/60'
                          }`}
                      >
                        <button
                          type="button"
                          onClick={() => handleSelectRun(run)}
                          aria-current={isSelected ? 'true' : undefined}
                          className="flex-1 min-w-0 text-left pl-3.5 pr-12 py-2.5"
                        >
                          <div className="flex items-baseline justify-between gap-2">
                            <span className="text-xs font-semibold text-ink truncate">{title}</span>
                            <span className="font-mono text-[11px] text-ink-3 tabular-nums shrink-0">
                              {formatHHmm(run.started_at)}
                            </span>
                          </div>
                          <div className="mt-0.5 text-[11px] truncate">
                            {failed ? (
                              <span className="text-high font-semibold">Lỗi</span>
                            ) : prCode ? (
                              <span className="text-ink-2">
                                Đã lập <strong className="font-mono text-brand">{prCode}</strong>
                              </span>
                            ) : run.final_answer_preview ? (
                              <span className="text-ink-2 line-clamp-1">{run.final_answer_preview}</span>
                            ) : (
                              <span className="text-ink-3">Không lập phiếu</span>
                            )}
                          </div>
                          {!failed && prCode && run.final_answer_preview && (
                            <div className="mt-0.5 text-[11px] text-ink-3 line-clamp-1">
                              {run.final_answer_preview}
                            </div>
                          )}
                        </button>

                        {!isRunning && (
                          <button
                            type="button"
                            onClick={(e) => handleHideRun(e, run)}
                            aria-label={`Ẩn phiên #${run.id}`}
                            className="absolute right-2 bottom-2 px-1.5 py-0.5 text-[11px] font-mono text-ink-3 hover:text-high rounded-sm bg-card/90 border border-transparent hover:border-rule opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 focus:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity"
                          >
                            Ẩn
                          </button>
                        )}
                      </div>
                    )
                  })}
                </div>
              </div>
            ))}

            {remainingRunsCount > 0 && (
              <div className="px-3 pt-1">
                <button
                  type="button"
                  onClick={handleLoadMore}
                  disabled={loadingMore}
                  className="btn btn-ghost btn-sm w-full justify-center text-ink-2"
                >
                  {loadingMore
                    ? 'Đang tải…'
                    : `Xem thêm (còn ${remainingRunsCount} phiên)`}
                </button>
              </div>
            )}
          </div>
        )}
      </div>

      {effectiveTotal > 0 && (
        <div className="p-3 border-t border-rule">
          <button
            type="button"
            onClick={() => setClearAllModalOpen(true)}
            disabled={runMutation.isPending || clearAllMutation.isPending}
            className="btn btn-ghost btn-sm w-full justify-center text-high hover:text-high"
          >
            Xóa toàn bộ lịch sử
          </button>
        </div>
      )}
    </div>
  )

  const isIdleEmpty =
    !runMutation.isPending && !lastErrorDetail && !activeRun && !selectedRunId

  return (
    <div className="xl:grid xl:grid-cols-[260px_1fr] h-[calc(100dvh-56px)] lg:h-[100dvh] overflow-hidden bg-paper">
      {/* Desktop History Column (>= 1280px) */}
      <aside
        className="hidden xl:block w-[260px] h-full border-r border-rule overflow-hidden"
        aria-label="Lịch sử phiên Agent"
      >
        {renderHistoryColumn()}
      </aside>

      {/* History Drawer (< 1280px) */}
      {historyDrawerOpen && (
        <div className="xl:hidden fixed inset-0 z-50 flex">
          <div
            className="fixed inset-0 bg-ink/40"
            aria-hidden="true"
            onClick={() => setHistoryDrawerOpen(false)}
          />
          <aside
            role="dialog"
            aria-modal="true"
            aria-label="Lịch sử phiên Agent"
            className="relative z-10 w-[280px] max-w-[85vw] h-full bg-paper border-r border-rule shadow-stamp flex flex-col drawer-slide-in"
          >
            <div className="px-3.5 py-2.5 border-b border-rule bg-card flex items-center justify-between">
              <span className="font-display text-sm font-semibold text-ink">Lịch sử phiên</span>
              <button
                type="button"
                onClick={() => setHistoryDrawerOpen(false)}
                className="btn btn-ghost btn-sm"
              >
                Đóng
              </button>
            </div>
            <div className="flex-1 overflow-hidden">{renderHistoryColumn()}</div>
          </aside>
        </div>
      )}

      {/* Main Workspace Column */}
      <section className="flex flex-col h-full min-w-0 overflow-hidden">
        {/* 1. Workspace Header (56px, double bottom rule) */}
        <header className="h-14 shrink-0 border-b-4 border-double border-rule bg-card/85 px-4 sm:px-6 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <button
              type="button"
              onClick={() => setHistoryDrawerOpen(true)}
              className="xl:hidden btn btn-ghost btn-sm"
            >
              Lịch sử
            </button>
            <h1 className="font-display text-[18px] font-semibold text-ink truncate">
              AI Procurement Agent
            </h1>
            <span className="text-ink-3">·</span>
            <span className="font-mono text-xs font-semibold text-ink-2 whitespace-nowrap">
              {sessionLabel}
            </span>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <span className="hidden sm:inline-block font-mono text-xs text-ink-2 px-2 py-0.5 bg-sunk border border-rule rounded-sm">
              Qwen 2.5 7B
            </span>

            {runMutation.isPending ? (
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-sm border border-med/40 bg-med-soft font-mono text-xs font-semibold text-med tabular-nums">
                <span className="w-2 h-2 rounded-full bg-med animate-pulse" />
                <span>Đang chạy · {formatElapsedMmSs(elapsedSec)}</span>
              </span>
            ) : isErrorState ? (
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-sm border border-high/40 bg-high-soft font-mono text-xs font-semibold text-high">
                <span className="w-2 h-2 rounded-full bg-high" />
                <span>Lỗi</span>
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-sm border border-low/40 bg-low-soft font-mono text-xs font-semibold text-low">
                <span className="w-2 h-2 rounded-full bg-low" />
                <span>Sẵn sàng</span>
              </span>
            )}
          </div>
        </header>

        {/* 2. Conversation Area */}
        <div className="flex-1 overflow-y-auto px-4 sm:px-6 py-6">
          <div className="max-w-[760px] mx-auto w-full min-h-full flex flex-col">
            {isIdleEmpty ? (
              <div className="my-auto py-2 space-y-5">
                <div className="space-y-1.5 text-center sm:text-left">
                  <span className="eyebrow">Quy trình 5 công cụ tự động · Human-in-the-loop</span>
                  <h2 className="font-display text-2xl sm:text-3xl font-semibold text-ink">
                    Giao nhiệm vụ cho Agent
                  </h2>
                  <p className="text-sm text-ink-2">
                    Agent truy vấn tồn kho thực tế, đọc dự báo nhu cầu LightGBM, đối chiếu 3 nhà cung cấp và lập phiếu đề xuất ở trạng thái Nháp.
                  </p>
                </div>

                <ToolTimeline mode="idle" />

                <div className="space-y-3">
                  <span className="eyebrow block">Lệnh mẫu (bấm để điền vào ô soạn lệnh)</span>
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                    {activeSamplePrompts.map((sp) => (
                      <button
                        key={sp.tag}
                        type="button"
                        onClick={() => {
                          setPrompt(sp.prompt)
                          composerRef.current?.focus()
                        }}
                        className="text-left p-3 rounded-sm border border-rule bg-card hover:bg-sunk/60 hover:border-ink/40 transition-colors flex flex-col justify-between gap-1.5 min-w-0"
                      >
                        <span className="font-mono text-[11px] font-semibold text-brand break-words">
                          {sp.tag}
                        </span>
                        <span className="text-xs text-ink-2 leading-relaxed">{sp.prompt}</span>
                      </button>
                    ))}
                  </div>
                  {showAuditSuggestions && (
                    <div data-testid="audit-sample-group" className="space-y-2 pt-1">
                      <span className="eyebrow block">Kiểm toán</span>
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                        {AUDIT_SUGGESTION_PROMPTS.map((qText) => (
                          <button
                            key={qText}
                            type="button"
                            data-testid="audit-suggestion-btn"
                            onClick={() => {
                              setPrompt(qText)
                              composerRef.current?.focus()
                            }}
                            className="text-left p-2.5 rounded-sm border border-rule bg-card hover:bg-sunk/60 hover:border-ink/40 transition-colors text-xs text-ink-2 leading-snug min-w-0"
                          >
                            {qText}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              </div>
            ) : selectedRunId && loadingDetail && !activeRun ? (
              <div className="space-y-4 py-4" aria-live="polite">
                <div className="h-20 rounded-sm shimmer border border-rule" />
                <div className="h-12 rounded-sm shimmer border border-rule" />
                <div className="h-44 rounded-sm shimmer border border-rule" />
              </div>
            ) : (
              <div className="space-y-5 pb-4">
                <article className="bg-card border border-rule border-l-[3px] border-l-ink rounded-sm p-4 space-y-1.5">
                  <div className="font-mono text-xs text-ink-3 tabular-nums">
                    Bạn ·{' '}
                    {formatHHmm(
                      runMutation.isPending
                        ? pendingStartedIso || undefined
                        : activeRun?.started_at || pendingStartedIso || undefined
                    )}
                  </div>
                  <div className="text-sm text-ink leading-relaxed">
                    {userMessageText ? (
                      userMessageText
                    ) : (
                      <span className="italic text-ink-3">(Nội dung lệnh không được lưu)</span>
                    )}
                  </div>
                </article>

                {runMutation.isPending ? (
                  <article
                    className="card p-5 space-y-4"
                    aria-live="polite"
                    aria-busy="true"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs text-ink-2">
                        Agent · Qwen 2.5 7B
                      </span>
                      <span className="inline-flex items-center gap-1.5 font-mono text-xs font-semibold text-med">
                        <span className="w-2 h-2 rounded-full bg-med animate-pulse" />
                        <span>Đang phân tích…</span>
                      </span>
                    </div>

                    <div className="h-2.5 w-full rounded-sm shimmer border border-rule/60" />

                    {elapsedSec >= 30 && (
                      <p className="text-xs font-mono text-ink-3">
                        Mô hình đang xử lý lâu hơn bình thường…
                      </p>
                    )}

                    <ToolTimeline mode="pending" />
                  </article>
                ) : isErrorState ? (
                  <article
                    role="alert"
                    className="p-5 rounded-sm border-2 border-high bg-high-soft text-ink space-y-3"
                  >
                    <div className="flex items-center justify-between gap-2 font-mono text-xs">
                      <span className="font-semibold text-high">
                        Agent · Qwen 2.5 7B · {STATUS_LABELS.FAILED}
                      </span>
                      <span className="text-ink-2 tabular-nums">
                        {formatHHmm(activeRun?.finished_at || pendingStartedIso || undefined)}
                      </span>
                    </div>
                    <p className="font-mono text-xs text-ink whitespace-pre-wrap leading-relaxed">
                      {activeRun?.error_message ||
                        lastErrorDetail ||
                        activeRun?.output_text ||
                        'Phiên chạy gặp lỗi khi kết nối tới máy chủ hoặc mô hình Qwen 2.5 7B.'}
                    </p>
                    <div>
                      <button
                        type="button"
                        onClick={() => {
                          const retryText = userMessageText || activeSamplePrompts[0].prompt
                          setPrompt(retryText)
                          window.setTimeout(() => composerRef.current?.focus(), 20)
                        }}
                        className="btn btn-ghost btn-sm"
                      >
                        <RotateCcw className="w-3.5 h-3.5" />
                        <span>Chạy lại câu hỏi này</span>
                      </button>
                    </div>
                  </article>
                ) : activeRun ? (
                  <article className="space-y-4">
                    <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-xs text-ink-2">
                      <span>
                        Agent · Qwen 2.5 7B · {formatHHmm(activeRun.finished_at || activeRun.started_at)}
                      </span>
                      <span className="text-ink-3">
                        Trạng thái: {STATUS_LABELS[activeRun.status] || activeRun.status}
                      </span>
                    </div>

                    <div className="space-y-2">
                      <button
                        type="button"
                        aria-expanded={toolsExpanded}
                        onClick={() => setToolsExpanded((v) => !v)}
                        className="w-full px-3.5 py-2.5 bg-card border border-rule rounded-sm hover:bg-sunk/60 flex flex-wrap items-center justify-between gap-3 text-left transition-colors"
                      >
                        <div className="flex items-center gap-2 font-mono text-xs text-ink">
                          {toolsExpanded ? (
                            <ChevronDown className="w-4 h-4 text-brand shrink-0" />
                          ) : (
                            <ChevronRight className="w-4 h-4 text-brand shrink-0" />
                          )}
                          <span className="font-semibold">{toolLogTitle}</span>
                        </div>

                        {toolClass.kind !== 'none' && (
                          <div className="flex items-center gap-1.5 font-mono text-xs">
                            {toolClass.kind === 'pr_flow' &&
                              TOOL_STEPS.map((s) => {
                                const matched = toolClass.prCallsByName.get(s.name)
                                if (matched?.error) {
                                  return (
                                    <span
                                      key={s.name}
                                      title={`${s.step} ${s.title}: Lỗi`}
                                      className="w-5 h-5 rounded-sm bg-high-soft border border-high/40 text-high inline-flex items-center justify-center text-[10px] font-bold"
                                    >
                                      ✕
                                    </span>
                                  )
                                }
                                if (matched) {
                                  return (
                                    <span
                                      key={s.name}
                                      title={`${s.step} ${s.title}: Thành công`}
                                      className="w-5 h-5 rounded-sm bg-low-soft border border-low/40 text-low inline-flex items-center justify-center text-[10px] font-bold"
                                    >
                                      ✓
                                    </span>
                                  )
                                }
                                return (
                                  <span
                                    key={s.name}
                                    title={`${s.step} ${s.title}: Không gọi`}
                                    className="w-5 h-5 rounded-sm bg-sunk border border-rule text-ink-3 inline-flex items-center justify-center text-[10px]"
                                  >
                                    —
                                  </span>
                                )
                              })}
                            {toolClass.kind === 'pr_flow' && toolClass.lookupCalls.length > 0 && (
                              <span aria-hidden="true" className="text-ink-3 px-0.5">
                                ·
                              </span>
                            )}
                            {toolClass.lookupCalls.map((tc, idx) => {
                              const label = getToolLabel(tc.tool_name || '(không rõ)')
                              if (tc.error) {
                                return (
                                  <span
                                    key={`lookup-${tc.seq ?? idx}-${idx}`}
                                    title={`${label}: Lỗi`}
                                    className="w-5 h-5 rounded-sm bg-high-soft border border-high/40 text-high inline-flex items-center justify-center text-[10px] font-bold"
                                  >
                                    ✕
                                  </span>
                                )
                              }
                              return (
                                <span
                                  key={`lookup-${tc.seq ?? idx}-${idx}`}
                                  title={label}
                                  className="w-5 h-5 rounded-sm bg-low-soft border border-low/40 text-low inline-flex items-center justify-center text-[10px] font-bold"
                                >
                                  ✓
                                </span>
                              )
                            })}
                          </div>
                        )}
                      </button>

                      {toolsExpanded && (
                        <ToolTimeline
                          mode="done"
                          status={activeRun.status}
                          toolCalls={activeRun.tool_calls}
                        />
                      )}
                    </div>

                    {activeRun.final_answer_source === 'SERVER_TEMPLATE' && activeRun.timed_out && (
                      <div className="px-3.5 py-2.5 rounded-sm border border-med/40 bg-med-soft text-med text-xs font-mono tabular-nums">
                        Mô hình phản hồi quá lâu ({fmtNumber(runTotalSec, 1)} giây). Câu trả lời được dựng từ số liệu của công cụ.
                      </div>
                    )}

                    {activeRun.final_answer ? (
                      <div className="space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="eyebrow">Agent trả lời</span>
                          {activeRun.final_answer_source === 'SERVER_TEMPLATE' && (
                            <span className="px-2 py-0.5 text-[10px] font-mono font-semibold bg-sunk border border-rule text-ink-2 rounded-sm">
                              Do hệ thống tổng hợp từ dữ liệu công cụ
                            </span>
                          )}
                        </div>
                        <div className="ruled p-4 bg-card border border-rule rounded-sm text-[14px] text-ink leading-7 whitespace-pre-wrap font-sans">
                          {renderCitedText(activeRun.final_answer, activeRun.citations, prIdByCode)}
                        </div>
                        {activeRun.final_answer_unverified_numbers &&
                          activeRun.final_answer_unverified_numbers.length > 0 && (
                            <div
                              role="alert"
                              className="px-3.5 py-2 rounded-sm border border-med/50 bg-med-soft text-ink flex items-start gap-2 text-xs"
                            >
                              <AlertTriangle className="w-4 h-4 text-med shrink-0 mt-0.5" />
                              <span>
                                Các số chưa đối chiếu được với dữ liệu công cụ:{' '}
                                <strong className="font-mono">
                                  {activeRun.final_answer_unverified_numbers
                                    .map((n) => fmtNumber(n, Number.isInteger(n) ? 0 : 2))
                                    .join(', ')}
                                </strong>
                                . Hãy kiểm tra trước khi dùng.
                              </span>
                            </div>
                          )}
                      </div>
                    ) : (
                      <div className="ruled p-4 bg-card border border-rule rounded-sm text-[14px] text-ink leading-7 whitespace-pre-wrap font-sans">
                        {renderCitedText(
                          activeRun.output_text ||
                          'Đã hoàn tất phân tích dữ liệu tồn kho và đối chiếu nhà cung cấp.',
                          activeRun.citations,
                          prIdByCode
                        )}
                      </div>
                    )}

                    {toolSummaryRows.length > 0 && (
                      <div className="p-3.5 bg-sunk/45 border border-rule rounded-sm space-y-2">
                        <div className="eyebrow">
                          Tóm tắt từ dữ liệu công cụ (không do mô hình viết)
                        </div>
                        <dl className="grid grid-cols-1 sm:grid-cols-[170px_1fr] gap-x-4 gap-y-1.5 text-xs">
                          {toolSummaryRows.map((row) => (
                            <React.Fragment key={row.label}>
                              <dt className="font-semibold text-ink-2">{row.label}</dt>
                              <dd className="font-mono text-ink tabular-nums">{row.value}</dd>
                            </React.Fragment>
                          ))}
                        </dl>
                      </div>
                    )}

                    {activeRun.purchase_request_code || resolvedRequestId ? (
                      (() => {
                        const prRecLine =
                          linkedRequest?.lines.find((l) => l.is_recommended) ||
                          linkedRequest?.lines[0]
                        const evalTc = toolCalls.find(
                          (t) => t.tool_name === 'evaluate_supplier_options'
                        ) as any
                        const toolRecOpt = evalTc?.result?.recommended_option
                          ? String(evalTc.result.recommended_option).toUpperCase()
                          : null
                        const prRecOpt = prRecLine?.option_type
                          ? String(prRecLine.option_type).toUpperCase()
                          : null
                        const hasRecMismatch = Boolean(
                          toolRecOpt && prRecOpt && toolRecOpt !== prRecOpt
                        )
                        const scoreText =
                          prRecLine?.score !== null &&
                            prRecLine?.score !== undefined &&
                            Number.isFinite(Number(prRecLine.score))
                            ? Number(prRecLine.score).toLocaleString('vi-VN', {
                              minimumFractionDigits: 2,
                              maximumFractionDigits: 2,
                            })
                            : '—'

                        return (
                          <div className="slip bg-card border border-rule p-5 space-y-4">
                            <div className="flex flex-wrap items-start justify-between gap-3 pb-3 border-b-2 border-dashed border-rule">
                              <div>
                                <span className="eyebrow block">Phiếu đề xuất do Agent lập</span>
                                <div className="font-mono text-xl sm:text-2xl font-bold text-brand mt-0.5">
                                  {activeRun.purchase_request_code ||
                                    linkedRequest?.code ||
                                    `PR-#${resolvedRequestId}`}
                                </div>
                              </div>
                              <div
                                className={`stamp select-none ${justStampedId === activeRun.id ? 'stamp-in' : ''
                                  }`}
                              >
                                NHÁP · CHỜ DUYỆT
                              </div>
                            </div>

                            {prRecLine && (
                              <div className="text-xs font-mono text-ink-2 flex flex-wrap items-center gap-x-1 gap-y-1">
                                <span>Khuyến nghị:</span>
                                <strong className="text-ink">
                                  {OPTION_VI_LABELS[prRecLine.option_type] || prRecLine.option_type}
                                </strong>
                                {(linkedRequest?.recommendation_basis === 'URGENCY' ||
                                  evalTc?.result?.recommendation_basis === 'URGENCY') && (
                                    <span className="px-1.5 py-0.5 text-[10px] font-mono font-bold bg-high text-card rounded-sm">
                                      Khẩn cấp
                                    </span>
                                  )}
                                <span>
                                  — {prRecLine.supplier_name || prRecLine.supplier_code} ·{' '}
                                  {formatAmount(
                                    prRecLine.unit_price,
                                    linkedRequest?.currency || 'USD'
                                  )}{' '}
                                  {linkedRequest?.currency || 'USD'}/đv · điểm{' '}
                                  <strong className="text-brand">{scoreText}</strong>
                                </span>
                              </div>
                            )}

                            {hasRecMismatch && (
                              <div
                                role="alert"
                                className="p-3 rounded-sm border border-med/50 bg-med-soft text-ink flex items-center gap-2 text-xs"
                              >
                                <AlertTriangle className="w-4 h-4 text-med shrink-0" />
                                <span>
                                  Phương án khuyến nghị trong phiếu (
                                  <strong>{OPTION_VI_LABELS[prRecOpt!] || prRecOpt}</strong>) khác
                                  với kết quả công cụ đánh giá (
                                  <strong>{OPTION_VI_LABELS[toolRecOpt!] || toolRecOpt}</strong>).
                                </span>
                              </div>
                            )}

                            <div className="flex flex-wrap items-center justify-between gap-4">
                              <div>
                                <span className="eyebrow block">Tổng giá trị phiếu</span>
                                <div className="mt-1">
                                  {loadingLinkedRequest ? (
                                    <div className="h-5 w-28 rounded-sm shimmer border border-rule" />
                                  ) : linkedRequest ? (
                                    <Money
                                      value={linkedRequest.total_value}
                                      currency={linkedRequest.currency}
                                      size="lg"
                                      className="font-bold text-ink"
                                    />
                                  ) : (
                                    <span className="font-mono text-sm text-ink-3">—</span>
                                  )}
                                </div>
                              </div>

                              <button
                                type="button"
                                onClick={() =>
                                  navigate(
                                    resolvedRequestId
                                      ? `/requests/${resolvedRequestId}`
                                      : '/requests'
                                  )
                                }
                                className="btn btn-ghost border-brand text-brand hover:bg-brand-soft/45"
                              >
                                <span>Mở phiếu đề xuất</span>
                                <ArrowUpRight className="w-4 h-4" />
                              </button>
                            </div>
                          </div>
                        )
                      })()
                    ) : toolClass.kind === 'lookup' ? (
                      <p className="text-xs text-ink-3">
                        Phiên tra cứu: Agent chỉ trả lời, không lập phiếu.
                      </p>
                    ) : (
                      <div className="slip bg-card/85 opacity-85 border border-rule p-5 space-y-3">
                        <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-dashed border-rule">
                          <div>
                            <span className="eyebrow block">Kết quả thực thi quy trình</span>
                            <div className="font-display text-base font-semibold text-ink mt-0.5">
                              Phiên phân tích không phát sinh phiếu mua hàng mới
                            </div>
                          </div>
                          <div className="stamp-muted select-none">KHÔNG LẬP PHIẾU</div>
                        </div>
                        <p className="text-xs text-ink-2 leading-relaxed">
                          {activeRun.purchase_request_skipped_reason ? (
                            <>
                              <strong className="text-ink">Lý do:</strong>{' '}
                              {activeRun.purchase_request_skipped_reason}
                            </>
                          ) : (
                            <>
                              Agent đã dừng trước bước <em>Lập phiếu NHÁP</em>. Xem nội dung phân tích phía trên để biết lý do.
                            </>
                          )}
                        </p>
                      </div>
                    )}

                    <div
                      className="font-mono text-[12px] text-ink-3 tabular-nums"
                      title="Phần lớn thời gian là Qwen 2.5 7B suy luận trên máy cục bộ."
                    >
                      {toolCalls.length > 0 ? (
                        <span>
                          Tổng {fmtNumber(runTotalSec, 1)} s · Công cụ {fmtNumber(toolTotalSec, 2)} s · Mô hình{' '}
                          {fmtNumber(modelSec, 1)} s
                        </span>
                      ) : (
                        <span>Tổng {fmtNumber(runTotalSec, 1)} s</span>
                      )}
                    </div>
                  </article>
                ) : null}
              </div>
            )}
            <div ref={scrollEndRef} />
          </div>
        </div>

        {/* 3. Sticky Bottom Composer */}
        <footer className="shrink-0 bg-card border-t-4 border-double border-rule p-4 pb-[max(1rem,env(safe-area-inset-bottom))]">
          <div className="max-w-[760px] mx-auto w-full space-y-2">
            <form
              onSubmit={(e) => {
                e.preventDefault()
                submitPrompt()
              }}
              className="flex items-end gap-2.5"
            >
              {showAuditSuggestions && !isIdleEmpty && (
                <div ref={auditPopoverRef} className="relative shrink-0">
                  <button
                    type="button"
                    data-testid="audit-popover-trigger"
                    aria-haspopup="menu"
                    aria-expanded={auditPopoverOpen}
                    disabled={runMutation.isPending}
                    onClick={() => setAuditPopoverOpen((v) => !v)}
                    className="btn btn-ghost h-[38px] px-3 text-xs font-medium whitespace-nowrap"
                  >
                    Gợi ý
                  </button>
                  {auditPopoverOpen && (
                    <div
                      role="menu"
                      aria-label="Câu hỏi kiểm toán gợi ý"
                      data-testid="audit-popover-list"
                      className="absolute bottom-full left-0 mb-2 z-30 w-[min(460px,calc(100vw-2rem))] rounded-sm border border-ink/30 bg-card shadow-stamp p-2 space-y-1"
                    >
                      <span className="eyebrow block px-2 py-1">Câu hỏi kiểm toán gợi ý</span>
                      {AUDIT_SUGGESTION_PROMPTS.map((qText) => (
                        <button
                          key={qText}
                          type="button"
                          role="menuitem"
                          data-testid="audit-suggestion-btn"
                          onClick={() => {
                            setPrompt(qText)
                            setAuditPopoverOpen(false)
                            composerRef.current?.focus()
                          }}
                          className="w-full text-left text-xs px-2.5 py-2 rounded-sm hover:bg-sunk text-ink transition-colors leading-snug"
                        >
                          {qText}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}
              <div className="flex-1 min-w-0">
                <textarea
                  ref={composerRef}
                  id="agent-workspace-composer"
                  aria-label="Nhập yêu cầu cho Agent"
                  rows={1}
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  onKeyDown={handleComposerKeyDown}
                  disabled={runMutation.isPending}
                  placeholder="Nhập yêu cầu, ví dụ: Kiểm tra SKU FOODS_3_625 tại CA_1…"
                  className="field box-border overflow-y-hidden resize-none leading-5 py-2"
                />
              </div>
              <button
                type="submit"
                disabled={!prompt.trim() || runMutation.isPending}
                className="btn btn-primary h-[38px] px-4 shrink-0"
              >
                <SendHorizontal className="w-4 h-4" />
                <span>Gửi</span>
              </button>
            </form>

            <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px] text-ink-3">
              <span>
                {isViewer
                  ? 'Tài khoản Quan sát: Agent chỉ trả lời, không lập phiếu.'
                  : 'Enter để gửi · Shift+Enter xuống dòng · Agent chỉ tạo phiếu NHÁP · Mỗi lệnh là một phiên độc lập.'}
              </span>
              {user?.role === 'ADMIN' && (
                <Link to="/import" className="text-brand font-semibold hover:underline">
                  Cần nạp dữ liệu mới? → Trang Nạp dữ liệu
                </Link>
              )}
            </div>
          </div>
        </footer>
      </section>

      {/* B4: Clear All History Confirmation Modal */}
      <Modal
        isOpen={clearAllModalOpen}
        onClose={() => {
          if (!clearAllMutation.isPending) setClearAllModalOpen(false)
        }}
        title="Xóa toàn bộ lịch sử của bạn?"
      >
        <div className="space-y-4">
          <p className="text-sm text-ink-2 leading-relaxed">
            {effectiveTotal} phiên sẽ bị ẩn khỏi lịch sử của bạn. Phiếu đề xuất đã lập vẫn giữ nguyên và vẫn xem được trong mục Phiếu đề xuất.
          </p>
          <div className="flex items-center justify-end gap-2 pt-3 border-t border-rule">
            <button
              type="button"
              onClick={() => setClearAllModalOpen(false)}
              disabled={clearAllMutation.isPending}
              className="btn btn-ghost"
            >
              Hủy
            </button>
            <button
              type="button"
              onClick={() => clearAllMutation.mutate()}
              disabled={clearAllMutation.isPending}
              className="btn btn-danger"
            >
              {clearAllMutation.isPending && <Spinner size="sm" />}
              <span>Xóa toàn bộ</span>
            </button>
          </div>
        </div>
      </Modal>
    </div>
  )
}

export default AgentChat
