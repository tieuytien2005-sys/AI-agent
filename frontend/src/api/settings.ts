import client from './client'
import type {
  DashboardSeriesResponse,
  SettingsPreviewResponse,
  SettingsResponse,
  SettingsVersionItem,
  StoreSummaryResponse,
} from '../types'

export const getSettings = async (): Promise<SettingsResponse> => {
  const res = await client.get<SettingsResponse>('/settings')
  return res.data
}

export const previewSettings = async (
  changes: Record<string, any>
): Promise<SettingsPreviewResponse> => {
  const res = await client.post<SettingsPreviewResponse>('/settings/preview', { changes })
  return res.data
}

export const updateSettings = async (payload: {
  changes: Record<string, any>
  reason: string
  rescan: boolean
}) => {
  const res = await client.put('/settings', payload)
  return res.data
}

export const resetSettings = async (payload: {
  keys: 'ALL' | string[]
  reason: string
  rescan: boolean
}) => {
  const res = await client.post('/settings/reset', payload)
  return res.data
}

export const getSettingsHistory = async (
  limit = 50
): Promise<{ total: number; items: SettingsVersionItem[] }> => {
  const res = await client.get<{ total: number; items: SettingsVersionItem[] }>(
    '/settings/history',
    { params: { limit } }
  )
  return res.data
}

export const rescanAlerts = async () => {
  const res = await client.post('/alerts/rescan')
  return res.data
}

export const getStoreSummary = async (): Promise<StoreSummaryResponse> => {
  const res = await client.get<StoreSummaryResponse>('/dashboard/store-summary')
  return res.data
}

export const getDashboardSeries = async (params: {
  location?: string | null
  scope: 'ALERTS' | 'ALL'
}): Promise<DashboardSeriesResponse> => {
  const query: Record<string, string> = { scope: params.scope }
  if (params.location) query.location = params.location
  const res = await client.get<DashboardSeriesResponse>('/dashboard/series', { params: query })
  return res.data
}
