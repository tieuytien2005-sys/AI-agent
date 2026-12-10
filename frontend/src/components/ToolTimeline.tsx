import React from 'react'
import { AlertCircle, CheckCircle2, Clock } from 'lucide-react'
import type { AgentToolCall } from '../types'
import { fmtBizDateRange, fmtNumber, fmtQty } from './format'

export interface ToolStepMeta {
  step: string
  name: string
  title: string
  description: string
  outputHint: string
}

export const TOOL_STEPS: ToolStepMeta[] = [
  {
    step: '01',
    name: 'get_stock_risk',
    title: 'Quét rủi ro tồn kho',
    description: 'Đối chiếu tồn kho thực tế (on_hand), hàng đang về (on_order) với điểm đặt hàng lại và tính số ngày đủ hàng.',
    outputHint: 'risk_level · days_of_cover · reorder_point',
  },
  {
    step: '02',
    name: 'get_forecasts_summary',
    title: 'Tóm tắt dự báo nhu cầu',
    description: 'Trích xuất dự báo trung bình và khoảng thấp–cao (khoảng 80%) cho kỳ dự báo tiếp theo.',
    outputHint: 'total_mean · total_low–total_high',
  },
  {
    step: '03',
    name: 'get_supplier_quotes',
    title: 'Lấy báo giá hiệu lực',
    description: 'Lấy bảng giá hiệu lực, MOQ, thời gian giao hàng (lead time) và chiết khấu theo sản lượng.',
    outputHint: 'base_unit_price · lead_time_days · moq',
  },
  {
    step: '04',
    name: 'evaluate_supplier_options',
    title: 'Xếp hạng nhà cung cấp',
    description: 'Xếp hạng đa mục tiêu Giá (40%) · Tốc độ giao (30%) · Độ tin cậy (30%) cho 3 phương án Nhanh nhất, Cân bằng, Rẻ nhất.',
    outputHint: 'FASTEST · BALANCED · CHEAPEST',
  },
  {
    step: '05',
    name: 'create_purchase_request',
    title: 'Lập phiếu NHÁP',
    description: 'Ghi phiếu đề xuất (DRAFT) kèm kế hoạch đặt hàng và phương án khuyến nghị vào sổ cái.',
    outputHint: 'PR-YYYYMMDD-XXXX · status=DRAFT',
  },
]

export const LOOKUP_TOOL_LABELS: Record<string, string> = {
  search_contract_clauses: 'Tra cứu điều khoản hợp đồng',
  query_purchase_requests: 'Tra cứu phiếu đề xuất',
  get_purchase_request_audit: 'Lịch sử kiểm toán phiếu',
  get_supplier_compliance: 'Tuân thủ hợp đồng của NCC',
}

const TOOL_STEP_BY_NAME = new Map(TOOL_STEPS.map((s) => [s.name, s]))

export function getToolLabel(toolName: string): string {
  return TOOL_STEP_BY_NAME.get(toolName)?.title ?? LOOKUP_TOOL_LABELS[toolName] ?? toolName
}

export type ToolRunKind = 'pr_flow' | 'lookup' | 'none'

export interface ToolRunClassification {
  kind: ToolRunKind
  prCallsByName: Map<string, AgentToolCall>
  prStepCount: number
  lookupCalls: AgentToolCall[]
  totalCalls: number
}

export function classifyToolCalls(toolCalls: AgentToolCall[] = []): ToolRunClassification {
  const prCallsByName = new Map<string, AgentToolCall>()
  const lookupCalls: AgentToolCall[] = []

  for (const tc of toolCalls) {
    if (!tc) continue
    if (TOOL_STEP_BY_NAME.has(tc.tool_name)) {
      if (!prCallsByName.has(tc.tool_name)) {
        prCallsByName.set(tc.tool_name, tc)
      }
    } else {
      lookupCalls.push(tc)
    }
  }

  const prStepCount = TOOL_STEPS.filter((s) => prCallsByName.has(s.name)).length
  const kind: ToolRunKind =
    prStepCount > 0 ? 'pr_flow' : lookupCalls.length > 0 ? 'lookup' : 'none'

  return {
    kind,
    prCallsByName,
    prStepCount,
    lookupCalls,
    totalCalls: toolCalls.length,
  }
}

export interface ToolTimelineProps {
  mode: 'idle' | 'pending' | 'done'
  toolCalls?: AgentToolCall[]
  compact?: boolean
  status?: string
}

function formatStepDuration(ms?: number): string {
  if (ms === undefined || ms === null) return 'Đã chạy'
  if (ms >= 1000) return `${fmtNumber(ms / 1000, 2)} s`
  return `${ms} ms`
}

/** Rút gọn kết quả get_forecasts_summary ưu tiên chuỗi *_display từ backend (B5) */
export function formatForecastSummaryLine(fcProd: any): string | null {
  if (!fcProd || typeof fcProd !== 'object') return null
  const pStart: string | undefined =
    fcProd.period_start || fcProd.daily_forecasts?.[0]?.forecast_date
  const pEnd: string | undefined =
    fcProd.period_end ||
    fcProd.daily_forecasts?.[fcProd.daily_forecasts.length - 1]?.forecast_date
  const dateTxt = pStart && pEnd ? fmtBizDateRange(pStart, pEnd) : null

  const hasMean =
    (typeof fcProd.total_mean_display === 'string' && fcProd.total_mean_display.trim() !== '') ||
    (fcProd.total_mean !== undefined && fcProd.total_mean !== null)

  if (hasMean) {
    const meanTxt =
      typeof fcProd.total_mean_display === 'string' && fcProd.total_mean_display.trim() !== ''
        ? fcProd.total_mean_display.trim()
        : fmtQty(fcProd.total_mean)
    const parts = [`Trung bình ${meanTxt} đv`]

    const intervalTxt =
      typeof fcProd.interval_display === 'string' && fcProd.interval_display.trim() !== ''
        ? fcProd.interval_display.trim()
        : fcProd.total_low !== undefined &&
            fcProd.total_low !== null &&
            fcProd.total_high !== undefined &&
            fcProd.total_high !== null
          ? `${fcProd.total_low_display || fmtQty(fcProd.total_low)}–${fcProd.total_high_display || fmtQty(fcProd.total_high)}`
          : null

    if (intervalTxt) {
      parts.push(`khoảng ${intervalTxt} đv`)
    }
    if (dateTxt) {
      parts.push(dateTxt)
    }
    return parts.join(' · ')
  }

  // Fallback lần chạy cũ chỉ có P50/P90
  const p50Txt =
    fcProd.total_demand_p50_display ||
    (typeof fcProd.total_demand_p50 === 'number' ? fmtQty(fcProd.total_demand_p50) : null)
  if (!p50Txt) return null
  const legacyParts = [`P50 ${p50Txt} đv`]
  const p90Txt =
    fcProd.total_demand_p90_display ||
    (typeof fcProd.total_demand_p90 === 'number' ? fmtQty(fcProd.total_demand_p90) : null)
  if (p90Txt) legacyParts.push(`P90 ${p90Txt} đv`)
  if (dateTxt) legacyParts.push(dateTxt)
  return legacyParts.join(' · ')
}

export const ToolTimeline: React.FC<ToolTimelineProps> = ({
  mode,
  toolCalls = [],
}) => {
  if (mode === 'idle') {
    return (
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
        {TOOL_STEPS.map((s) => (
          <div
            key={s.name}
            className="p-3 bg-card border border-rule rounded-sm flex flex-col justify-between gap-2 min-w-0"
          >
            <div className="space-y-1">
              <span className="font-mono text-[11px] font-bold text-brand block">{s.step}</span>
              <div className="text-xs font-semibold text-ink leading-snug">{s.title}</div>
            </div>
            <code className="font-mono text-[10px] text-ink-2 bg-sunk/80 px-1.5 py-0.5 rounded-sm border border-rule break-all block">
              {s.name}
            </code>
          </div>
        ))}
      </div>
    )
  }

  if (mode === 'pending') {
    return (
      <ol className="divide-y divide-rule border border-rule rounded-sm bg-card">
        {TOOL_STEPS.map((s) => (
          <li
            key={s.name}
            className="px-3.5 py-2.5 grid grid-cols-[2rem_1.25rem_1fr_auto] items-center gap-2"
          >
            <span className="font-mono text-xs font-semibold text-ink-3">{s.step}</span>
            <Clock className="w-3.5 h-3.5 text-ink-3" />
            <div className="min-w-0">
              <span className="text-xs font-semibold text-ink mr-2">{s.title}</span>
              <code className="font-mono text-[11px] text-ink-3 break-all">{s.name}</code>
            </div>
            <span className="font-mono text-xs text-ink-3 tabular-nums whitespace-nowrap text-right">
              Đang chờ…
            </span>
          </li>
        ))}
      </ol>
    )
  }

  // mode === 'done'
  const { kind, prCallsByName, lookupCalls } = classifyToolCalls(toolCalls)

  if (kind === 'none') {
    return (
      <div className="px-3.5 py-2.5 border border-rule rounded-sm bg-card font-mono text-xs text-ink-3">
        Phiên này không gọi công cụ nào.
      </div>
    )
  }

  const renderLookupRow = (tc: AgentToolCall, idx: number) => {
    const toolName = tc.tool_name || '(không rõ)'
    const label = getToolLabel(toolName)
    const hasError = Boolean(tc.error)
    const hasDuration = tc.duration_ms !== undefined && tc.duration_ms !== null

    return (
      <li key={`lookup-${tc.seq ?? idx}-${idx}`} className="px-3.5 py-2.5 space-y-1.5">
        <div className="grid grid-cols-[2rem_1.25rem_1fr_auto] items-center gap-2">
          <span className="font-mono text-xs font-semibold text-ink-3">T{idx + 1}</span>
          {hasError ? (
            <AlertCircle className="w-4 h-4 text-high" />
          ) : (
            <CheckCircle2 className="w-4 h-4 text-low" />
          )}
          <div className="min-w-0 break-words">
            <span className="text-xs font-semibold text-ink mr-2">{label}</span>
            {label !== toolName && (
              <code className="font-mono text-[11px] text-ink-3 break-all">{toolName}</code>
            )}
          </div>
          <div className="font-mono text-xs tabular-nums whitespace-nowrap text-right">
            {hasError ? (
              <span className="text-high font-semibold">
                Lỗi{hasDuration ? ` · ${formatStepDuration(tc.duration_ms)}` : ''}
              </span>
            ) : (
              <span className="text-ink-2 font-medium">
                Thành công{hasDuration ? ` · ${formatStepDuration(tc.duration_ms)}` : ''}
              </span>
            )}
          </div>
        </div>

        {hasError && tc.error && (
          <div className="ml-8 p-2 bg-high-soft/70 border border-high/30 rounded-sm font-mono text-[11px] text-high">
            Lỗi: {tc.error}
          </div>
        )}
      </li>
    )
  }

  if (kind === 'lookup') {
    return (
      <ol className="divide-y divide-rule border border-rule rounded-sm bg-card">
        {lookupCalls.map(renderLookupRow)}
      </ol>
    )
  }

  return (
    <ol className="divide-y divide-rule border border-rule rounded-sm bg-card">
      {TOOL_STEPS.map((s) => {
        const matched = prCallsByName.get(s.name)
        const hasError = Boolean(matched?.error)
        const wasCalled = Boolean(matched)
        const fcSummaryLine =
          s.name === 'get_forecasts_summary' && wasCalled && !hasError
            ? formatForecastSummaryLine(matched?.result?.products?.[0])
            : null

        return (
          <li key={s.name} className="px-3.5 py-2.5 space-y-1.5">
            <div className="grid grid-cols-[2rem_1.25rem_1fr_auto] items-center gap-2">
              <span className="font-mono text-xs font-semibold text-ink-3">{s.step}</span>
              {hasError ? (
                <AlertCircle className="w-4 h-4 text-high" />
              ) : wasCalled ? (
                <CheckCircle2 className="w-4 h-4 text-low" />
              ) : (
                <span className="w-4 h-4 inline-flex items-center justify-center font-mono text-xs text-ink-3">
                  —
                </span>
              )}
              <div className="min-w-0 break-words">
                <span className="text-xs font-semibold text-ink mr-2">{s.title}</span>
                <code className="font-mono text-[11px] text-ink-3 break-all">{s.name}</code>
              </div>
              <div className="font-mono text-xs tabular-nums whitespace-nowrap text-right">
                {hasError ? (
                  <span className="text-high font-semibold">
                    Lỗi{matched?.duration_ms !== undefined ? ` · ${formatStepDuration(matched.duration_ms)}` : ''}
                  </span>
                ) : wasCalled ? (
                  <span className="text-ink-2 font-medium">
                    {formatStepDuration(matched?.duration_ms)}
                  </span>
                ) : (
                  <span className="text-ink-3">Không gọi</span>
                )}
              </div>
            </div>

            {fcSummaryLine && (
              <div className="ml-8 font-mono text-xs text-ink-2 tabular-nums">
                {fcSummaryLine}
              </div>
            )}

            {hasError && matched?.error && (
              <div className="ml-8 p-2 bg-high-soft/70 border border-high/30 rounded-sm font-mono text-[11px] text-high">
                Lỗi: {matched.error}
              </div>
            )}
          </li>
        )
      })}
      {lookupCalls.map(renderLookupRow)}
    </ol>
  )
}

export default ToolTimeline
