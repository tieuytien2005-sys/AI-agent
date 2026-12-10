import client from './client'
import type {
  AgentTrace,
  Decision,
  ForecastPoint,
  ForecastSkuSummary,
  OrderPlanSnapshot,
  PurchaseRequest,
  PurchaseRequestOption,
  PurchaseRequestOptionChange,
  RecommendationAcceptanceStats,
  RequestLine,
} from '../types'

function normalizeOptionType(val: any): RequestLine['option_type'] {
  const u = String(val || 'BALANCED').toUpperCase()
  if (u === 'FASTEST' || u === 'CHEAPEST' || u === 'BALANCED') return u
  return 'BALANCED'
}

function normalizeRatePercent(val: any): number {
  const num = Number(val ?? 0)
  if (num <= 1 && num > 0) return Number((num * 100).toFixed(1))
  return Number(num.toFixed(1))
}

function normalizeScore(val: any): number {
  const num = Number(val ?? 0)
  if (num <= 1 && num > 0) return Number((num * 100).toFixed(1))
  return Number(num.toFixed(1))
}

function normalizeLine(raw: Record<string, any>, idx = 0): RequestLine {
  const supplierName = String(raw.supplier_name ?? raw.supplier_code ?? `NCC #${raw.supplier_id ?? idx + 1}`)
  const supplierCode = String(raw.supplier_code ?? supplierName)
  return {
    id: Number(raw.id ?? idx + 1),
    option_type: normalizeOptionType(raw.option_type),
    supplier_code: supplierCode,
    supplier_name: supplierName,
    qty: Number(raw.qty ?? 0),
    unit_price: Number(raw.unit_price ?? 0),
    lead_time_days: Number(raw.lead_time_days ?? raw.supplier_lead_time ?? 7),
    on_time_rate: normalizeRatePercent(raw.on_time_rate ?? raw.supplier_on_time_rate ?? 0.85),
    confidence: raw.confidence !== undefined && raw.confidence !== null ? normalizeScore(raw.confidence) : null,
    is_recommended: Boolean(raw.is_recommended),
    product_id: raw.product_id ? Number(raw.product_id) : undefined,
    location_id: raw.location_id ? Number(raw.location_id) : undefined,
    forecast_run_id:
      raw.forecast_run_id !== undefined && raw.forecast_run_id !== null
        ? Number(raw.forecast_run_id)
        : null,
    sku_code: raw.sku_code ? String(raw.sku_code) : undefined,
    store_code: raw.store_code ? String(raw.store_code) : undefined,
    needed_by_date: raw.needed_by_date ? String(raw.needed_by_date) : undefined,
    reason: raw.reason ? String(raw.reason) : undefined,
    score: raw.score !== undefined && raw.score !== null ? Number(raw.score) : null,
    score_breakdown: raw.score_breakdown ?? undefined,
    expected_delivery_date: raw.expected_delivery_date ? String(raw.expected_delivery_date) : undefined,
    needed_by_date_basis: raw.needed_by_date_basis ? String(raw.needed_by_date_basis) : undefined,
    quote_id: raw.quote_id !== undefined && raw.quote_id !== null ? Number(raw.quote_id) : null,
    quote_valid_from: raw.quote_valid_from ? String(raw.quote_valid_from) : null,
    quote_valid_to: raw.quote_valid_to ? String(raw.quote_valid_to) : null,
    quote_is_stale: raw.quote_is_stale !== undefined && raw.quote_is_stale !== null ? Boolean(raw.quote_is_stale) : null,
  }
}

function normalizeDecision(raw: Record<string, any>, idx = 0): Decision {
  return {
    id: Number(raw.id ?? idx + 1),
    action: String(raw.action ?? ''),
    reason: String(raw.reason ?? ''),
    actor_name: String(raw.actor_name ?? raw.actor_email ?? 'Hệ thống'),
    created_at: String(raw.created_at ?? ''),
  }
}

export const getRequests = async (status?: string) => {
  const params: Record<string, any> = { limit: 100 }
  if (status && status !== 'ALL') params.status = status
  const res = await client.get<any>('/requests', { params })
  const rawList: any[] = Array.isArray(res.data)
    ? res.data
    : Array.isArray(res.data?.items)
      ? res.data.items
      : []

  const data: PurchaseRequest[] = rawList.map((item) => ({
    id: Number(item.id),
    code: String(item.code ?? `PR-${item.id}`),
    status: String(item.status ?? 'DRAFT'),
    total_value: Number(item.total_value ?? 0),
    currency: String(item.currency ?? 'USD'),
    summary: String(item.summary ?? ''),
    created_at: String(item.created_at ?? ''),
    created_by_run_id: item.created_by_run_id ? Number(item.created_by_run_id) : undefined,
    business_date: item.business_date ?? null,
    recommendation_basis: item.recommendation_basis ?? null,
    lines: Array.isArray(item.lines) ? item.lines.map(normalizeLine) : [],
    decisions: Array.isArray(item.decisions) ? item.decisions.map(normalizeDecision) : [],
  }))

  return { ...res, data }
}

export const getRequest = async (id: number) => {
  const res = await client.get<any>(`/requests/${id}`)
  const raw = res.data || {}
  let lines: RequestLine[] = Array.isArray(raw.lines) ? raw.lines.map(normalizeLine) : []
  const decisions: Decision[] = Array.isArray(raw.decisions) ? raw.decisions.map(normalizeDecision) : []
  let forecasts: ForecastPoint[] = []

  const baseLine = lines[0]
  const agentTrace: AgentTrace | null =
    raw.agent_trace && typeof raw.agent_trace === 'object' ? (raw.agent_trace as AgentTrace) : null

  // B1 & B5: Đọc dữ liệu phương án và dự báo từ agent_trace trên phiếu (không gọi /api/agent/runs/{id})
  if (agentTrace) {
    const toolCalls: any[] = Array.isArray(agentTrace.tool_calls) ? agentTrace.tool_calls : []
    const evalResult =
      agentTrace.evaluate_supplier_options?.result ??
      toolCalls.find((tc) => tc.tool_name === 'evaluate_supplier_options')?.result

    if (lines.length < 3 && evalResult?.options) {
      const opts = evalResult.options
      const recKey = String(
        baseLine?.option_type || evalResult.recommended_option || 'FASTEST'
      ).toUpperCase()
      const order: Array<'FASTEST' | 'BALANCED' | 'CHEAPEST'> = ['FASTEST', 'BALANCED', 'CHEAPEST']
      const enriched: RequestLine[] = []
      order.forEach((optKey, idx) => {
        const o = opts[optKey]
        if (o) {
          enriched.push(
            normalizeLine(
              {
                id: idx + 1,
                option_type: optKey,
                supplier_code: o.supplier_code || o.supplier_name,
                supplier_name: o.supplier_name || o.supplier_code,
                qty: o.qty ?? baseLine?.qty ?? evalResult.qty ?? 33,
                unit_price: o.unit_price,
                lead_time_days: o.lead_time_days,
                on_time_rate: o.on_time_rate,
                score: o.score,
                is_recommended: optKey === recKey,
                product_id: baseLine?.product_id || evalResult.product_id,
                location_id: baseLine?.location_id || evalResult.location_id,
                sku_code: baseLine?.sku_code || evalResult.sku_code,
                store_code: baseLine?.store_code || evalResult.store_code || 'CA_1',
                needed_by_date: o.expected_delivery_date || baseLine?.needed_by_date,
                reason: o.pros || baseLine?.reason,
              },
              idx
            )
          )
        }
      })
      if (enriched.length > 0) {
        lines = enriched
      }
    }

    const fcResult =
      agentTrace.get_forecasts_summary?.result ??
      toolCalls.find((tc) => tc.tool_name === 'get_forecasts_summary')?.result
    const daily = fcResult?.products?.[0]?.daily_forecasts
    if (Array.isArray(daily) && daily.length > 0) {
      forecasts = daily.map((d: any) => ({
        date: String(d.date ?? d.forecast_date ?? ''),
        p10: Number(d.p10 ?? 0),
        p50: Number(d.p50 ?? 0),
        p90: Number(d.p90 ?? 0),
        mean: d.mean !== undefined && d.mean !== null ? Number(d.mean) : null,
      }))
    }
  }

  // Lấy đầy đủ chuỗi 28 ngày và tổng dự báo (total_mean, total_low, total_high) từ /api/forecasts/{run}/skus
  let forecastSummary: ForecastSkuSummary | null = null
  const productId = lines[0]?.product_id
  const locationId = lines[0]?.location_id
  const orderPlan: OrderPlanSnapshot | null =
    raw.order_plan && typeof raw.order_plan === 'object' ? (raw.order_plan as OrderPlanSnapshot) : null

  if (productId) {
    try {
      let targetRunId: number | null =
        orderPlan?.forecast_run_id ?? lines.find((l) => l.forecast_run_id)?.forecast_run_id ?? null
      if (!targetRunId) {
        const latestRes = await client.get<any>('/forecasts/latest/summary')
        targetRunId = latestRes.data?.run_id ? Number(latestRes.data.run_id) : null
      }
      if (targetRunId) {
        const params: Record<string, any> = { product_id: productId }
        if (locationId) params.location_id = locationId
        const skuRes = await client.get<any[]>(`/forecasts/${targetRunId}/skus`, { params })
        const firstSku = Array.isArray(skuRes.data) ? skuRes.data[0] : null
        if (firstSku) {
          const mappedPts: ForecastPoint[] = Array.isArray(firstSku.forecasts)
            ? firstSku.forecasts.map((d: any) => ({
                date: String(d.date ?? d.forecast_date ?? ''),
                p10: Number(d.p10 ?? 0),
                p50: Number(d.p50 ?? 0),
                p90: Number(d.p90 ?? 0),
                mean: d.mean !== undefined && d.mean !== null ? Number(d.mean) : null,
              }))
            : []
          if (mappedPts.length > 0) {
            forecasts = mappedPts
          }
          const p90Sum = mappedPts.reduce((acc, pt) => acc + (Number(pt.p90) || 0), 0)
          forecastSummary = {
            sku_code: String(firstSku.sku_code ?? lines[0]?.sku_code ?? ''),
            store_code: String(firstSku.store_code ?? lines[0]?.store_code ?? ''),
            total_p50_28d:
              firstSku.total_p50_28d !== undefined && firstSku.total_p50_28d !== null
                ? Number(firstSku.total_p50_28d)
                : null,
            total_p90_28d: mappedPts.length > 0 ? p90Sum : null,
            total_mean:
              firstSku.total_mean !== undefined && firstSku.total_mean !== null
                ? Number(firstSku.total_mean)
                : null,
            total_low:
              firstSku.total_low !== undefined && firstSku.total_low !== null
                ? Number(firstSku.total_low)
                : null,
            total_high:
              firstSku.total_high !== undefined && firstSku.total_high !== null
                ? Number(firstSku.total_high)
                : null,
            interval_calibrated:
              firstSku.interval_calibrated !== undefined ? Boolean(firstSku.interval_calibrated) : true,
            forecast_method: firstSku.forecast_method ? String(firstSku.forecast_method) : null,
            data_status: firstSku.data_status ? String(firstSku.data_status) : null,
            has_inventory:
              firstSku.has_inventory !== undefined && firstSku.has_inventory !== null
                ? Boolean(firstSku.has_inventory)
                : null,
            history_days:
              firstSku.history_days !== undefined && firstSku.history_days !== null
                ? Number(firstSku.history_days)
                : null,
            lag_days:
              firstSku.lag_days !== undefined && firstSku.lag_days !== null
                ? Number(firstSku.lag_days)
                : null,
            series_note: firstSku.series_note ? String(firstSku.series_note) : null,
            forecasts: mappedPts,
          }
        }
      }
    } catch {
      // Không bắt buộc nếu chưa có forecast run
    }
  }

  const orderMap: Record<string, number> = { FASTEST: 0, BALANCED: 1, CHEAPEST: 2 }
  lines.sort((a, b) => (orderMap[a.option_type] ?? 9) - (orderMap[b.option_type] ?? 9))

  const detail: PurchaseRequest = {
    id: Number(raw.id),
    code: String(raw.code ?? `PR-${raw.id}`),
    status: String(raw.status ?? 'DRAFT'),
    total_value: Number(raw.total_value ?? 0),
    currency: String(raw.currency ?? 'USD'),
    summary: String(raw.summary ?? ''),
    created_at: String(raw.created_at ?? ''),
    created_by_run_id: raw.created_by_run_id ? Number(raw.created_by_run_id) : undefined,
    agent_trace: agentTrace,
    agent_note: raw.agent_note ?? null,
    stockout_date_estimate: raw.stockout_date_estimate ?? null,
    business_date: raw.business_date ?? null,
    recommendation_basis: raw.recommendation_basis ?? null,
    recommendation_reason: raw.recommendation_reason ?? null,
    order_plan: orderPlan,
    forecast_summary: forecastSummary,
    lines,
    decisions,
    forecasts,
    options_snapshot_available: Boolean(raw.options_snapshot_available),
    can_select_option: Boolean(raw.can_select_option),
    options: Array.isArray(raw.options) ? (raw.options as PurchaseRequestOption[]) : [],
    option_changes: Array.isArray(raw.option_changes)
      ? (raw.option_changes as PurchaseRequestOptionChange[])
      : [],
    agent_recommendation: raw.agent_recommendation ?? null,
    current_selection: raw.current_selection ?? null,
    settings_version:
      raw.settings_version !== undefined && raw.settings_version !== null
        ? Number(raw.settings_version)
        : null,
    current_settings_version:
      raw.current_settings_version !== undefined && raw.current_settings_version !== null
        ? Number(raw.current_settings_version)
        : null,
    min_reason_chars:
      raw.min_reason_chars !== undefined && raw.min_reason_chars !== null
        ? Number(raw.min_reason_chars)
        : null,
  }

  return { ...res, data: detail }
}

export const selectRequestOption = (
  id: number,
  body: { option_id: number; reason: string }
) => client.post(`/purchase-requests/${id}/select-option`, body)

export const getRecommendationAcceptanceStats = async (): Promise<RecommendationAcceptanceStats> => {
  const res = await client.get<RecommendationAcceptanceStats>(
    '/purchase-requests/stats/recommendation-acceptance'
  )
  return res.data
}

export const submitRequest = (id: number) => client.post(`/requests/${id}/submit`)

export const approveRequest = (id: number, reason: string) =>
  client.post(`/requests/${id}/approve`, { reason })

export const rejectRequest = (id: number, reason: string) =>
  client.post(`/requests/${id}/reject`, { reason })

export const reviseRequest = (id: number, reason: string) =>
  client.post(`/requests/${id}/revise`, { reason })

export const lookupRequestIdsByCodes = async (codes: string[]): Promise<Record<string, number>> => {
  const unique = Array.from(new Set(codes.map((c) => c.trim().toUpperCase()).filter(Boolean)))
  if (unique.length === 0) return {}
  const res = await client.get<{ items?: Record<string, number> }>('/requests/lookup-codes', {
    params: { codes: unique.join(',') },
  })
  return res.data?.items || {}
}
