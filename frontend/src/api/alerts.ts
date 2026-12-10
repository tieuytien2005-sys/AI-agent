import client from './client'
import type { Alert, SeriesStateItem } from '../types'

function optNum(val: any): number | undefined {
  if (val === undefined || val === null || val === '') return undefined
  const n = Number(val)
  return Number.isFinite(n) ? n : undefined
}

function normalizeAlert(raw: Record<string, any>): Alert {
  const details =
    typeof raw.details === 'string'
      ? (() => {
          try {
            return JSON.parse(raw.details)
          } catch {
            return {}
          }
        })()
      : raw.details || {}

  const rawRisk = String(raw.risk_level || raw.severity || 'LOW').toUpperCase()
  const risk_level: Alert['risk_level'] =
    rawRisk === 'HIGH' ? 'HIGH' : rawRisk === 'MEDIUM' ? 'MEDIUM' : 'LOW'
  const rawType = String(raw.alert_type || raw.risk_type || 'SHORTAGE').toUpperCase()
  const alert_type: Alert['alert_type'] = rawType === 'EXCESS' ? 'EXCESS' : 'SHORTAGE'

  const onHand = Number(raw.on_hand ?? details.on_hand ?? 0)
  const onOrder = optNum(raw.on_order ?? details.on_order)
  const netInvRaw = optNum(raw.net_inventory ?? details.net_inventory)
  const netInv = netInvRaw !== undefined ? netInvRaw : onOrder !== undefined ? onHand + onOrder : undefined
  const rawReason = details.risk_reason
  const riskReason =
    rawReason && typeof rawReason === 'object' && rawReason.text
      ? { code: String(rawReason.code ?? ''), text: String(rawReason.text) }
      : null
  const rawLtSrc = details.lead_time_source
  const leadTimeSource =
    rawLtSrc && typeof rawLtSrc === 'object'
      ? {
          lead_time_days: Number(rawLtSrc.lead_time_days ?? details.lead_time_days ?? 0),
          supplier_id: rawLtSrc.supplier_id !== undefined && rawLtSrc.supplier_id !== null ? Number(rawLtSrc.supplier_id) : null,
          supplier_code: rawLtSrc.supplier_code ? String(rawLtSrc.supplier_code) : null,
          supplier_name: rawLtSrc.supplier_name ? String(rawLtSrc.supplier_name) : null,
          quote_id: rawLtSrc.quote_id !== undefined && rawLtSrc.quote_id !== null ? Number(rawLtSrc.quote_id) : null,
          source: rawLtSrc.source ? String(rawLtSrc.source) : undefined,
        }
      : null

  const rawRecOpt = details.recommended_option
  const recommendedOption =
    rawRecOpt && typeof rawRecOpt === 'object'
      ? {
          option_type: String(rawRecOpt.option_type ?? ''),
          recommendation_basis: rawRecOpt.recommendation_basis ? String(rawRecOpt.recommendation_basis) : undefined,
          supplier_id: rawRecOpt.supplier_id !== undefined && rawRecOpt.supplier_id !== null ? Number(rawRecOpt.supplier_id) : null,
          supplier_code: rawRecOpt.supplier_code ? String(rawRecOpt.supplier_code) : null,
          supplier_name: rawRecOpt.supplier_name ? String(rawRecOpt.supplier_name) : null,
          quote_id: rawRecOpt.quote_id !== undefined && rawRecOpt.quote_id !== null ? Number(rawRecOpt.quote_id) : null,
          lead_time_days: Number(rawRecOpt.lead_time_days ?? details.lead_time_days ?? 0),
          unit_price: optNum(rawRecOpt.unit_price) ?? null,
          total_value: optNum(rawRecOpt.total_value) ?? null,
          score: optNum(rawRecOpt.score) ?? null,
        }
      : null
  const rawDefSup = details.default_supplier
  const defaultSupplier =
    rawDefSup && typeof rawDefSup === 'object'
      ? {
          supplier_code: rawDefSup.supplier_code ? String(rawDefSup.supplier_code) : null,
          supplier_name: rawDefSup.supplier_name ? String(rawDefSup.supplier_name) : null,
          lead_time_days: optNum(rawDefSup.lead_time_days) ?? null,
        }
      : null

  return {
    id: Number(raw.id),
    product_id: Number(raw.product_id ?? 1),
    sku_code: String(raw.sku_code ?? ''),
    location_id: Number(raw.location_id ?? 1),
    location_code: String(raw.location_code ?? raw.store_code ?? 'CA_1'),
    alert_type,
    risk_level,
    on_hand: onHand,
    safety_stock: optNum(raw.safety_stock ?? details.safety_stock),
    reorder_point: optNum(raw.reorder_point ?? details.reorder_point),
    on_order: onOrder,
    net_inventory: netInv,
    lead_time_days: optNum(raw.lead_time_days ?? details.lead_time_days),
    lead_time_source: leadTimeSource,
    recommended_option: recommendedOption,
    default_supplier: defaultSupplier,
    mean_total_lead:
      details.mean_total_lead !== undefined && details.mean_total_lead !== null
        ? optNum(details.mean_total_lead) ?? null
        : null,
    safety_days: optNum(details.safety_days),
    order_up_to: optNum(raw.order_up_to ?? details.order_up_to),
    recommended_qty: optNum(raw.recommended_qty ?? details.recommended_qty),
    basis: details.basis ? String(details.basis) : undefined,
    forecast_run_id:
      details.forecast_run_id !== undefined && details.forecast_run_id !== null
        ? Number(details.forecast_run_id)
        : null,
    risk_reason: riskReason,
    qty_note: details.qty_note ? String(details.qty_note) : null,
    days_of_cover: Number(raw.days_of_cover ?? details.days_of_cover ?? 0),
    days_of_supply:
      details.days_of_supply !== undefined && details.days_of_supply !== null
        ? optNum(details.days_of_supply) ?? null
        : null,
    days_of_supply_display: details.days_of_supply_display
      ? String(details.days_of_supply_display)
      : null,
    excess_qty: optNum(details.excess_qty) ?? 0,
    suggested_action: details.suggested_action ? String(details.suggested_action) : null,
    status: raw.status === 'DISMISSED' ? 'DISMISSED' : 'OPEN',
    projected_date: raw.projected_date ? String(raw.projected_date) : undefined,
    avg_daily_demand: optNum(details.avg_daily_demand),
    forecast_method: raw.forecast_method ? String(raw.forecast_method) : null,
    data_status: raw.data_status ? String(raw.data_status) : null,
    has_inventory:
      raw.has_inventory !== undefined && raw.has_inventory !== null
        ? Boolean(raw.has_inventory)
        : null,
    history_days: optNum(raw.history_days) ?? null,
    lag_days: optNum(raw.lag_days) ?? null,
    series_note: raw.series_note ? String(raw.series_note) : null,
  }
}

export const getSeriesState = async () => {
  const res = await client.get<{ total: number; items: SeriesStateItem[] }>('/forecasts/series-state')
  return { ...res, data: res.data?.items ?? [] }
}

export const getAlerts = async (status?: string) => {
  const res = await client.get<any>('/alerts', { params: { status } })
  const rawList: any[] = Array.isArray(res.data)
    ? res.data
    : Array.isArray(res.data?.items)
      ? res.data.items
      : []

  const riskWeight: Record<Alert['risk_level'], number> = { HIGH: 0, MEDIUM: 1, LOW: 2 }
  const normalized = rawList
    .map(normalizeAlert)
    .sort((a, b) => riskWeight[a.risk_level] - riskWeight[b.risk_level] || a.days_of_cover - b.days_of_cover)

  return { ...res, data: normalized }
}

export const scanAlerts = () => client.post('/alerts/scan')

export const dismissAlert = async (id: number) => {
  try {
    return await client.put(`/alerts/${id}/dismiss`, {})
  } catch {
    return await client.post(`/alerts/${id}/dismiss`)
  }
}
