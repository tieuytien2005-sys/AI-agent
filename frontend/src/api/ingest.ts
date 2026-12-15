import client from './client'

export type StoreConnectionStatus = 'ACTIVE' | 'LAGGING' | 'NO_KEY' | 'REVOKED'

export interface StoreConnectionItem {
  location_id: number
  store_code: string
  name: string
  region: string | null
  status: StoreConnectionStatus
  is_active: boolean
  created_at: string | null
  revoked_at: string | null
  last_push_at: string | null
  last_data_date: string | null
  lag_days: number | null
  stale_threshold_days: number
}

export interface StoreKeyResult {
  store_code: string
  api_key: string
  rotated: boolean
  note: string
}

export interface StoreRevokeResult {
  store_code: string
  status: 'REVOKED'
  revoked_at: string | null
}

export interface IngestBatchError {
  section?: string | null
  row?: number | string | null
  column?: string | null
  value?: string | number | null
  message: string
  hint?: string | null
}

export interface IngestBatchItem {
  id: number
  location_id: number
  store_code: string
  batch_id: string
  payload_sha256: string
  data_date: string | null
  sales_rows: number
  inventory_rows: number
  status: 'ACCEPTED' | 'DUPLICATE' | 'REJECTED' | string
  errors: IngestBatchError[] | null
  received_at: string | null
}

export interface PipelineRunItem {
  id: number
  started_at: string | null
  finished_at: string | null
  trigger_batch_ids: number[]
  forecast_decision: 'RETRAIN' | 'SUPPLEMENT' | 'SKIPPED' | string | null
  forecast_reason: string | null
  forecast_run_id_before: number | null
  forecast_run_id_after: number | null
  business_date_before: string | null
  business_date_after: string | null
  alerts_opened: number
  alerts_closed: number
  step_timings: Record<string, number> | null
  status: 'SUCCEEDED' | 'FAILED' | 'RUNNING' | string
  error: string | null
}

export interface IngestListResponse<T> {
  enabled: boolean
  items: T[]
}

export function isStoreIngestNotEnabled(err: any): boolean {
  return (
    err?.response?.status === 503 &&
    err?.response?.data?.code === 'STORE_INGEST_NOT_ENABLED'
  )
}

export function sumStepTimingsMs(stepTimings?: Record<string, number> | null): number | null {
  if (!stepTimings || typeof stepTimings !== 'object') return null
  const vals = Object.values(stepTimings).filter(
    (v): v is number => typeof v === 'number' && Number.isFinite(v)
  )
  if (vals.length === 0) return null
  return vals.reduce((acc, v) => acc + v, 0)
}

/** Tính ngày dữ liệu hiệu dụng của cửa hàng khi cửa hàng chậm chưa từng gửi (last_data_date=null) */
export function resolveStoreDataDate(
  store: Pick<StoreConnectionItem, 'last_data_date' | 'lag_days'>,
  latestDataDate?: string | null,
  fallbackBizDate?: string | null
): string | null {
  if (store.last_data_date) return store.last_data_date
  if (latestDataDate && store.lag_days !== null && store.lag_days !== undefined) {
    const m = String(latestDataDate).match(/^(\d{4})-(\d{2})-(\d{2})/)
    if (m) {
      const dt = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])))
      dt.setUTCDate(dt.getUTCDate() - store.lag_days)
      return dt.toISOString().slice(0, 10)
    }
  }
  return fallbackBizDate ?? null
}

export const listStoreConnections = async (): Promise<IngestListResponse<StoreConnectionItem>> => {
  try {
    const res = await client.get<IngestListResponse<StoreConnectionItem>>('/ingest/stores')
    return res.data
  } catch (err) {
    if (isStoreIngestNotEnabled(err)) return { enabled: false, items: [] }
    throw err
  }
}

export const createOrRotateStoreKey = async (storeCode: string): Promise<StoreKeyResult> => {
  const res = await client.post<StoreKeyResult>(
    `/ingest/stores/${encodeURIComponent(storeCode)}/key`
  )
  return res.data
}

export const revokeStoreKey = async (storeCode: string): Promise<StoreRevokeResult> => {
  const res = await client.post<StoreRevokeResult>(
    `/ingest/stores/${encodeURIComponent(storeCode)}/revoke`
  )
  return res.data
}

export const listIngestBatches = async (params?: {
  store?: string
  limit?: number
}): Promise<IngestListResponse<IngestBatchItem>> => {
  try {
    const res = await client.get<IngestListResponse<IngestBatchItem>>('/ingest/batches', {
      params: {
        ...(params?.store ? { store: params.store } : {}),
        limit: params?.limit ?? 50,
      },
    })
    return res.data
  } catch (err) {
    if (isStoreIngestNotEnabled(err)) return { enabled: false, items: [] }
    throw err
  }
}

export const listPipelineRuns = async (
  limit = 20
): Promise<IngestListResponse<PipelineRunItem>> => {
  try {
    const res = await client.get<IngestListResponse<PipelineRunItem>>('/ingest/pipeline-runs', {
      params: { limit },
    })
    return res.data
  } catch (err) {
    if (isStoreIngestNotEnabled(err)) return { enabled: false, items: [] }
    throw err
  }
}
