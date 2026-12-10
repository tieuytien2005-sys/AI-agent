import client from './client'
import type { SupplierComplianceSummary, SupplierListItem } from '../types'

export const listSuppliers = async (category?: string): Promise<SupplierListItem[]> => {
  const params = category && category !== 'ALL' ? { category } : undefined
  const res = await client.get<SupplierListItem[]>('/suppliers', { params })
  return Array.isArray(res.data) ? res.data : []
}

export const getSupplierCompliance = async (
  id: number,
  asOf?: string
): Promise<SupplierComplianceSummary> => {
  const params = asOf ? { as_of: asOf } : undefined
  const res = await client.get<SupplierComplianceSummary>(`/suppliers/${id}/compliance`, {
    params,
  })
  return res.data
}
