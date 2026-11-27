export type UserRole = 'ADMIN' | 'MANAGER' | 'PURCHASER' | 'VIEWER'

export interface User {
  id: number
  email: string
  full_name: string
  role: UserRole
  is_active: boolean
}

export interface AlertRiskReason {
  code: string
  text: string
}

export interface AlertLeadTimeSource {
  lead_time_days: number
  supplier_id?: number | null
  supplier_code?: string | null
  supplier_name?: string | null
  quote_id?: number | null
  source?: 'RECOMMENDED_OPTION' | 'DEFAULT_SUPPLIER_QUOTE' | 'POLICY_FALLBACK' | string
}

export interface AlertRecommendedOption {
  option_type: 'FASTEST' | 'BALANCED' | 'CHEAPEST' | 'DEFAULT_FALLBACK' | string
  recommendation_basis?: 'SCORE' | 'URGENCY' | 'FALLBACK' | string
  supplier_id?: number | null
  supplier_code?: string | null
  supplier_name?: string | null
  quote_id?: number | null
  lead_time_days: number
  unit_price?: number | null
  total_value?: number | null
  score?: number | null
}

export interface AlertDefaultSupplier {
  supplier_code?: string | null
  supplier_name?: string | null
  lead_time_days?: number | null
}

export interface Alert {
  id: number
  product_id: number
  sku_code: string
  location_id: number
  location_code: string
  risk_level: 'HIGH' | 'MEDIUM' | 'LOW'
  on_hand: number
  safety_stock?: number
  reorder_point?: number
  on_order?: number
  net_inventory?: number
  lead_time_days?: number
  lead_time_source?: AlertLeadTimeSource | null
  recommended_option?: AlertRecommendedOption | null
  default_supplier?: AlertDefaultSupplier | null
  mean_total_lead?: number | null
  safety_days?: number
  order_up_to?: number
  recommended_qty?: number
  basis?: string
  forecast_run_id?: number | null
  risk_reason?: AlertRiskReason | null
  qty_note?: string | null
  days_of_cover: number
  status: 'OPEN' | 'DISMISSED'
  projected_date?: string
  avg_daily_demand?: number
}

export interface RequestLine {
  id: number
  option_type: 'FASTEST' | 'BALANCED' | 'CHEAPEST'
  supplier_code: string
  supplier_name: string
  qty: number
  unit_price: number
  lead_time_days: number
  on_time_rate: number
  confidence: number | null
  is_recommended: boolean
  product_id?: number
  location_id?: number
  forecast_run_id?: number | null
  sku_code?: string
  store_code?: string
  needed_by_date?: string
  reason?: string
  score?: number | null
  score_breakdown?: { price: number; lead_time: number; reliability: number }
  expected_delivery_date?: string
  needed_by_date_basis?: string
  quote_id?: number | null
  quote_valid_from?: string | null
  quote_valid_to?: string | null
  quote_is_stale?: boolean | null
}

export interface Decision {
  id: number
  action: string
  reason: string
  actor_name: string
  created_at: string
}

export interface ForecastPoint {
  date: string
  p10: number
  p50: number
  p90: number
  mean?: number | null
}

export interface ForecastSkuSummary {
  sku_code: string
  store_code: string
  total_p50_28d?: number | null
  total_p90_28d?: number | null
  total_mean: number | null
  total_low: number | null
  total_high: number | null
  forecasts?: ForecastPoint[]
}

export interface OrderPlanOptionSnapshot {
  option_type: string
  supplier_id?: number
  supplier_name?: string
  is_recommended?: boolean
  line_qty?: number
  forecast_run_id: number | null
  basis: string
  lead_time_days: number
  target_cover_days: number
  cover_days: number
  on_hand: number
  on_order: number
  mean_total_lead: number | null
  safety_stock: number
  reorder_point: number
  mean_total_cover: number | null
  safety_stock_cover: number
  order_up_to: number
  recommended_qty: number
  q90_lead: number | null
  q90_cover: number | null
}

export interface OrderPlanRiskRecheck {
  alert_level?: string | null
  recheck_level?: string | null
  lead_time_days?: number | null
  reorder_point?: number | null
}

export interface OrderPlanSnapshot {
  forecast_run_id: number | null
  basis: string
  lead_time_days: number
  target_cover_days: number
  cover_days: number
  on_hand: number
  on_order: number
  mean_total_lead: number | null
  safety_stock: number
  reorder_point: number
  mean_total_cover: number | null
  safety_stock_cover: number
  order_up_to: number
  recommended_qty: number
  q90_lead: number | null
  q90_cover: number | null
  recommended_option?: string | null
  options?: OrderPlanOptionSnapshot[]
  risk_recheck?: OrderPlanRiskRecheck | null
}

export interface AgentTrace {
  agent_run_id: number
  final_answer?: string | null
  tool_calls?: AgentToolCall[]
  get_forecasts_summary?: {
    arguments?: Record<string, any>
    result?: any
  } | null
  evaluate_supplier_options?: {
    arguments?: Record<string, any>
    result?: any
  } | null
}

export interface PurchaseRequest {
  id: number
  code: string
  status: string
  total_value: number
  currency: string
  summary: string
  created_at: string
  lines: RequestLine[]
  decisions: Decision[]
  created_by_run_id?: number
  agent_trace?: AgentTrace | null
  forecasts?: ForecastPoint[]
  forecast_summary?: ForecastSkuSummary | null
  order_plan?: OrderPlanSnapshot | null
  agent_note?: string | null
  stockout_date_estimate?: string | null
  business_date?: string | null
  recommendation_basis?: 'SCORE' | 'URGENCY' | null
  recommendation_reason?: string | null
}

export interface AgentToolCall {
  seq: number
  tool_name: string
  duration_ms?: number
  error?: string | null
  arguments?: Record<string, any>
  result?: any
}

export interface AgentRun {
  id: number
  status: string
  output_text: string
  error_message?: string | null
  started_at: string
  finished_at: string
  tokens_in: number
  tokens_out: number
  request_id?: number
  purchase_request_code?: string
  tool_calls_count?: number
  model_name?: string
  tool_calls?: AgentToolCall[]
  prompt?: string
  business_date?: string | null
  final_answer?: string | null
  final_answer_raw?: string | null
  final_answer_slots_used?: string[] | null
  final_answer_rewrites?: number | null
  final_answer_validation_errors?: string[] | null
  final_answer_source?: 'MODEL' | 'MODEL_SLOTS' | 'SERVER_TEMPLATE' | null
  final_answer_unverified_numbers?: number[] | null
  final_answer_preview?: string | null
  purchase_request_skipped_reason?: string | null
  timed_out?: boolean
  timeout_stage?: 'LLM_CALL' | 'RUN_TOTAL' | string | null
  duration_ms?: number | null
}

export interface AgentRunsPage {
  total: number
  items: AgentRun[]
}
