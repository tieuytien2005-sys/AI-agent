import client from './client'

export interface BusinessDateContext {
  business_date: string
  mode: 'SIMULATION' | 'LIVE'
  source: 'FORECAST_RUN' | 'CONFIG' | 'SYSTEM_CLOCK'
  forecast_run_id: number | null
  trained_until: string | null
  forecast_start: string | null
  forecast_end: string | null
  history_start?: string | null
  history_end?: string | null
  data_label: string
  database_name: string
  is_demo_db: boolean
}

export const getBusinessDate = async (): Promise<BusinessDateContext> => {
  const res = await client.get<BusinessDateContext>('/system/business-date')
  return res.data
}
