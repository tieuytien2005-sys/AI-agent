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
  alert_type: 'SHORTAGE' | 'EXCESS'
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
  days_of_supply?: number | null
  days_of_supply_display?: string | null
  excess_qty?: number
  suggested_action?: string | null
  status: 'OPEN' | 'DISMISSED'
  projected_date?: string
  avg_daily_demand?: number
  forecast_method?: 'NONE' | 'LGBM' | 'LGBM_SUPPLEMENT' | 'FALLBACK_MEAN7' | string | null
  data_status?: 'NO_SALES' | 'FRESH' | 'LAGGING' | string | null
  has_inventory?: boolean | null
  history_days?: number | null
  lag_days?: number | null
  series_note?: string | null
}

export interface SeriesStateItem {
  product_id: number
  location_id: number
  sku_code: string
  product_name: string
  category: string
  store_code: string
  store_name: string
  first_sales_date?: string | null
  last_sales_date?: string | null
  history_days: number
  has_inventory: boolean
  data_status: 'NO_SALES' | 'FRESH' | 'LAGGING' | string
  forecast_method: 'NONE' | 'LGBM' | 'LGBM_SUPPLEMENT' | 'FALLBACK_MEAN7' | string
  forecast_run_id?: number | null
  lag_days?: number | null
  note?: string | null
  on_hand?: number | null
  on_order?: number | null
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
  interval_calibrated?: boolean
  forecast_method?: string | null
  data_status?: string | null
  has_inventory?: boolean | null
  history_days?: number | null
  lag_days?: number | null
  series_note?: string | null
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

export interface ComplianceCheck {
  code: string
  severity: 'HARD' | 'SOFT' | 'UNCHECKED' | 'INFO' | string
  message_vi: string
  contract_value?: number | string | null
  actual_value?: number | string | null
  unit?: string | null
  contract_no?: string | null
  clause_no?: string | null
  term_id?: number | null
  source_chunk_id?: number | null
  source_quote?: string | null
}

export interface PurchaseRequestOption {
  id: number
  purchase_request_id: number
  supplier_id: number
  supplier_code?: string | null
  supplier_name?: string | null
  role_labels: string[]
  base_unit_price: number | null
  unit_price: number
  net_unit_price: number
  qty: number
  moq_used: number | null
  lead_time_used: number | null
  eta_date: string | null
  discount_source?: 'CONTRACT' | 'QUOTE_BREAK' | 'NONE' | string | null
  discount_pct: number
  discount_clause?: string | null
  total_before_discount: number
  total_after_discount: number
  score: number | null
  compliance_status: 'OK' | 'WARN' | 'BLOCKED' | string
  compliance_checks: ComplianceCheck[]
  order_plan?: OrderPlanSnapshot | null
  no_history: boolean
  is_recommended: boolean
  is_selected: boolean
  created_at?: string | null
}

export interface RequestOptionSummary {
  option_id: number
  supplier_id: number
  supplier_code?: string | null
  supplier_name?: string | null
  qty: number
  base_unit_price: number | null
  net_unit_price: number
  unit_price: number
  discount_source?: string | null
  discount_pct: number
  discount_clause?: string | null
  total_before_discount: number
  total_after_discount: number
  eta_date: string | null
  lead_time_used: number | null
}

export interface AgentRecommendationSummary extends RequestOptionSummary {
  summary_at_creation?: string | null
}

export interface CurrentSelectionSummary extends RequestOptionSummary {
  days_late_vs_stockout: number | null
  is_earliest_valid: boolean
  earliest_valid: {
    option_id: number
    supplier_id: number
    supplier_name: string | null
    eta_date: string | null
  } | null
  changed_by?: string | null
  changed_by_email?: string | null
  changed_at?: string | null
  reason?: string | null
}

export interface PurchaseRequestOptionChange {
  id: number
  purchase_request_id: number
  from_option_id: number
  to_option_id: number
  from_supplier_name: string
  to_supplier_name: string
  changed_by: number
  changed_by_email: string
  changed_by_name?: string | null
  reason: string
  changed_at: string
  request_code?: string
}

export interface RecommendationAcceptanceStats {
  total_approved_with_snapshot: number
  kept_count: number
  changed_count: number
  acceptance_rate: number | null
  change_reasons: PurchaseRequestOptionChange[]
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
  options_snapshot_available?: boolean
  can_select_option?: boolean
  options?: PurchaseRequestOption[]
  option_changes?: PurchaseRequestOptionChange[]
  agent_recommendation?: AgentRecommendationSummary | null
  current_selection?: CurrentSelectionSummary | null
  settings_version?: number | null
  current_settings_version?: number | null
  min_reason_chars?: number | null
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
  final_answer_source?: 'MODEL' | 'MODEL_SLOTS' | 'SERVER_TEMPLATE' | 'SERVER_NOT_FOUND' | null
  final_answer_unverified_numbers?: number[] | null
  final_answer_preview?: string | null
  citations?: Citation[]
  purchase_request_skipped_reason?: string | null
  timed_out?: boolean
  timeout_stage?: 'LLM_CALL' | 'RUN_TOTAL' | string | null
  duration_ms?: number | null
}

export interface AgentRunsPage {
  total: number
  items: AgentRun[]
}

export interface SupplierOption {
  id: number
  code: string
  name: string
  category?: string
}

export interface SupplierListItem {
  id: number
  code: string
  name: string
  category: string | null
  lead_time_days: number
  moq: number
  payment_terms_days?: number | null
  latest_score?: number | null
  on_time_rate?: number | null
  defect_rate?: number | null
  active_contract_no: string | null
  compliance_flags: string[]
  no_history: boolean
}

export interface SupplierActiveContract {
  id: number
  contract_no: string
  effective_from: string | null
  effective_to: string | null
}

export interface SupplierMoqMismatch {
  scope: 'supplier' | 'quote' | string
  quote_id?: number
  sku_code: string | null
  store_code: string | null
  data_moq: number
  contract_moq: number
  moq_used: number
  contract_no: string
  clause_no: string | null
}

export interface SupplierLeadTimeMismatch {
  scope: 'supplier' | 'quote' | string
  quote_id?: number
  sku_code: string | null
  store_code: string | null
  data_lead_time_days: number
  contract_lead_time_days: number
  lead_time_used: number
  contract_no: string
  clause_no: string | null
}

export interface SupplierPriceCeilingViolation {
  quote_id: number
  sku_code: string
  store_code: string | null
  quote_price: number
  ceiling_price: number
  unit: string
  contract_no: string
  clause_no: string | null
  term_id: number
  source_chunk_id: number | null
  source_quote: string | null
  message_vi: string
}

export interface SupplierComplianceSummary {
  supplier: {
    id: number
    code: string
    name: string
    category: string | null
    lead_time_days: number
    moq: number
  }
  as_of: string
  active_contract: SupplierActiveContract | null
  active_contracts: SupplierActiveContract[]
  terms_summary: {
    confirmed_count: number
    pending_count: number
  }
  on_time_performance: {
    available: boolean
    quarter: string
    period_start: string | null
    period_end: string | null
    rate_pct: number | null
    on_time_orders: number | null
    total_orders: number | null
    source: string
    committed_rate_pct: number | null
    status: 'OK' | 'WARN' | 'UNCHECKED' | string
    message_vi: string
  }
  no_history: boolean
  moq_mismatches: SupplierMoqMismatch[]
  lead_time_mismatches: SupplierLeadTimeMismatch[]
  price_ceiling_violations: SupplierPriceCeilingViolation[]
  compliance_flags: string[]
}

export interface Citation {
  label: string
  chunk_id: number
  contract_id: number
  contract_no: string
  doc_type?: 'CONTRACT' | 'AMENDMENT' | string | null
  effective_from?: string | null
  clause_ref: string
  page_start: number | null
}

export interface Contract {
  id: number
  supplier_id: number
  supplier_code: string
  supplier_name: string
  contract_no: string
  doc_type: 'CONTRACT' | 'AMENDMENT' | string
  parent_contract_id: number | null
  parent_contract_no?: string | null
  effective_from: string | null
  effective_to: string | null
  status_code: 'ACTIVE' | 'EXPIRED' | 'NOT_YET_EFFECTIVE' | string
  status_at_business_date: string
  file_type: string
  file_sha256?: string
  page_count: number | null
  ingest_status: 'PENDING' | 'PROCESSING' | 'READY' | 'FAILED' | string
  ingest_error: string | null
  ingest_ms: number | null
  chunk_count: number | null
  structure_mode: string | null
  ingest_warnings: string[]
  created_at: string | null
  archived_at: string | null
  terms_pending?: number
  terms_confirmed?: number
  amendments?: Contract[]
}

export interface ContractTerm {
  id: number
  contract_id: number
  term_type: string
  sku_code: string | null
  store_code: string | null
  min_qty: number | null
  value_num: number
  unit: string
  clause_no: string | null
  source_chunk_id: number | null
  source_quote: string
  extracted_by: 'RULE' | 'LLM' | 'MANUAL' | string
  status: 'PENDING' | 'CONFIRMED' | 'REJECTED' | string
  confirmed_by: number | null
  confirmed_by_name?: string | null
  confirmed_at: string | null
  note: string | null
  created_at: string | null
  updated_at: string | null
}

export interface ContractTermsResponse {
  contract_id: number
  contract_no: string
  doc_type: 'CONTRACT' | 'AMENDMENT' | string
  parent_contract_id: number | null
  parent_contract_no: string | null
  effective_from: string | null
  pending_count: number
  confirmed_count: number
  rejected_count: number
  items: ContractTerm[]
}

export interface ContractChunk {
  id: number
  ord: number
  clause_ref: string
  article_no: number | null
  clause_no: string | null
  heading: string
  page_start: number | null
  page_end: number | null
  text: string
}

export interface SupersededClause {
  target_clause_no: string
  amendment_contract_id: number
  amendment_contract_no: string
  amendment_chunk_id: number
  effective_from: string
  status_code: 'ACTIVE' | 'EXPIRED' | 'NOT_YET_EFFECTIVE' | string
  status_at_business_date: string
  source: string
}

export interface AmendmentTarget {
  id?: number
  amendment_chunk_id: number
  target_contract_id?: number
  target_clause_no: string
  source?: string
}

export interface ContractDetail extends Contract {
  chunks: ContractChunk[]
  superseded_clauses: SupersededClause[]
  amendment_targets: AmendmentTarget[]
}

export interface OverlappingContract {
  id: number
  contract_no: string
  effective_from: string
  effective_to: string | null
  ingest_status: string
}

export interface ContractPreviewChunk {
  ord: number
  clause_ref: string
  article_no: number | null
  clause_no: string | null
  heading: string
  page_start: number | null
  page_end: number | null
  preview: string
}

export interface ContractPreviewResponse {
  structure_mode: string
  file_type: string
  page_count: number | null
  chunk_count: number
  chunks: ContractPreviewChunk[]
  amendment_targets: Array<{ ord: number; target_clause_no: string }>
  warnings: string[]
  overlapping_contracts: OverlappingContract[]
}

export interface ContractSearchClause {
  label?: string
  chunk_id: number
  contract_id: number
  contract_no: string
  doc_type: string
  supplier_name: string
  clause_ref: string
  clause_no: string | null
  page_start: number | null
  text: string
  score_vector: number
  score_keyword: number
  rank_rrf: number
  effective_from: string | null
  effective_to: string | null
  supersedes?: {
    contract_no: string
    clause_no: string
    text_cu: string
  }
  pending_amendment?: {
    contract_no: string
    effective_from: string
    text_moi: string
  }
}

export interface ContractSearchResult {
  found: boolean
  reason: string | null
  as_of: string
  search_ms: number
  supplier?: { id: number; code: string; name: string } | null
  supplier_query?: string
  suggestions?: string[]
  candidates?: Array<{ id: number; code: string; name: string }>
  latest_contract?: {
    contract_no: string
    effective_from: string | null
    effective_to: string | null
    status: string
    status_label: string
  } | null
  clauses: ContractSearchClause[]
}

export interface SystemSettingItem {
  key: string
  value: any
  default_value: any
  value_type: 'int' | 'float' | 'bool' | 'enum' | 'string_or_null' | 'enum_list' | string
  group_key: string
  group_label_vi: string
  label_vi: string
  description_vi: string
  constraints: Record<string, any>
  affects_alerts: boolean
  is_default: boolean
  updated_by?: number | null
  updated_by_email?: string | null
  updated_by_name?: string | null
  updated_at?: string | null
}

export interface SettingsGroupMeta {
  key: string
  label_vi: string
}

export interface SettingsSystemInfo {
  business_date: string | null
  business_date_mode: string | null
  active_forecast_run: {
    id: number
    model_name?: string | null
    model_version?: string | null
    trained_until?: string | null
  } | null
  llm_model: string
  embed_model: string
  current_settings_version: number
}

export interface SettingsResponse {
  current_version: number
  groups: SettingsGroupMeta[]
  items: SystemSettingItem[]
  stores: Array<{ code: string; name: string }>
  system_info: SettingsSystemInfo
}

export interface SettingsPreviewCounts {
  HIGH: number
  MEDIUM: number
  LOW: number
  SHORTAGE_HIGH: number
  SHORTAGE_MEDIUM: number
  SHORTAGE_LOW: number
  EXCESS_HIGH: number
  EXCESS_MEDIUM: number
  TOTAL: number
}

export interface SettingsPreviewSkuChange {
  change_type: 'ADDED' | 'REMOVED' | 'CHANGED' | string
  sku_code: string
  store_code: string
  before_type?: string | null
  before_severity?: string | null
  after_type?: string | null
  after_severity?: string | null
  before_supplier?: string | null
  after_supplier?: string | null
}

export interface SettingsPreviewResponse {
  before: SettingsPreviewCounts
  after: SettingsPreviewCounts
  changed_count: number
  changes: SettingsPreviewSkuChange[]
}

export interface SettingsVersionChange {
  key: string
  old: any
  new: any
}

export interface SettingsVersionItem {
  version: number
  changes: SettingsVersionChange[]
  changed_by?: number | null
  changed_by_email?: string | null
  changed_by_name?: string | null
  reason?: string | null
  created_at?: string | null
  rescan_result?: {
    before?: SettingsPreviewCounts | null
    after?: SettingsPreviewCounts | null
    scanned?: number
    new_alerts?: number
    updated_alerts?: number
    settings_version?: number
  } | null
}

export interface StoreSummaryItem {
  location_id: number
  store_code: string
  store_name: string
  sku_count: number
  total_series: number
  high_count: number
  medium_count: number
  low_count: number
  excess_count: number
  excess_high_count: number
  excess_medium_count: number
  alerts_total: number
  simple_forecast_count: number
  new_product_count: number
  lagging_count: number
  no_inventory_count: number
  special_state_count: number
}

export interface StoreSummaryResponse {
  stores: StoreSummaryItem[]
  totals: Omit<StoreSummaryItem, 'location_id' | 'store_code' | 'store_name'>
  display_defaults: {
    dashboard_default_store: string | null
    dashboard_default_scope: 'ALERTS' | 'ALL' | string
    default_forecast_horizon: number
  }
  thresholds: {
    excess_medium_days: number
    excess_high_days: number
    medium_rop_multiplier?: number
    warning_rop_multiplier: number
  }
  alerts_settings_version: number | null
  current_settings_version: number
}

export interface DashboardSeriesItem {
  id: number
  alert_id: number | null
  product_id: number
  location_id: number
  sku_code: string
  product_name?: string | null
  category?: string | null
  store_code: string
  location_code: string
  store_name?: string | null
  alert_type: 'SHORTAGE' | 'EXCESS' | 'NONE' | string
  risk_level: 'HIGH' | 'MEDIUM' | 'LOW' | 'NONE' | string
  status: 'OPEN' | 'SAFE' | string
  settings_version?: number | null
  on_hand: number | null
  on_order: number | null
  net_inventory: number | null
  reorder_point?: number | null
  order_up_to?: number | null
  safety_stock?: number | null
  safety_days?: number | null
  mean_total_lead?: number | null
  lead_time_days?: number | null
  lead_time_source?: AlertLeadTimeSource | null
  recommended_option?: AlertRecommendedOption | null
  default_supplier?: AlertDefaultSupplier | null
  recommended_qty?: number | null
  days_of_cover: number | null
  days_of_supply?: number | null
  days_of_supply_display?: string | null
  excess_qty?: number
  suggested_action?: string | null
  risk_reason?: AlertRiskReason | null
  qty_note?: string | null
  avg_daily_demand?: number | null
  projected_date?: string | null
  forecast_method?: string | null
  data_status?: string | null
  has_inventory: boolean
  history_days?: number | null
  lag_days?: number | null
  series_note?: string | null
}

export interface DashboardSeriesResponse {
  scope: 'ALERTS' | 'ALL' | string
  location: string | null
  total: number
  items: DashboardSeriesItem[]
  alerts_settings_version: number | null
  current_settings_version: number
}
