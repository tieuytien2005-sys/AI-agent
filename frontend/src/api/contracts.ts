import client from './client'
import type {
  Contract,
  ContractDetail,
  ContractPreviewResponse,
  ContractSearchResult,
  ContractTerm,
  ContractTermsResponse,
  SupplierOption,
} from '../types'

export interface ContractListResponse {
  business_date: string
  items: Contract[]
}

export interface ContractUploadResponse {
  id: number
  contract_no: string
  doc_type: string
  ingest_status: string
  file_sha256: string
  file_type: string
}

export const list = async (params?: {
  supplier_id?: number
  include_archived?: boolean
}): Promise<ContractListResponse> => {
  const res = await client.get<ContractListResponse>('/contracts', { params })
  return res.data
}

export const get = async (id: number): Promise<ContractDetail> => {
  const res = await client.get<ContractDetail>(`/contracts/${id}`)
  return res.data
}

export const preview = async (formData: FormData): Promise<ContractPreviewResponse> => {
  const res = await client.post<ContractPreviewResponse>('/contracts/preview', formData)
  return res.data
}

export const upload = async (formData: FormData): Promise<ContractUploadResponse> => {
  const res = await client.post<ContractUploadResponse>('/contracts', formData)
  return res.data
}

export const patch = async (
  id: number,
  body: { contract_no?: string; effective_from?: string; effective_to?: string | null }
) => {
  const res = await client.patch<{
    id: number
    contract_no: string
    effective_from: string | null
    effective_to: string | null
  }>(`/contracts/${id}`, body)
  return res.data
}

export const archive = async (id: number) => {
  const res = await client.delete<{ id: number; archived: boolean; archived_at: string }>(
    `/contracts/${id}`
  )
  return res.data
}

export const reingest = async (id: number) => {
  const res = await client.post<{ id: number; contract_no: string; ingest_status: string }>(
    `/contracts/${id}/reingest`
  )
  return res.data
}

export const setAmendmentTargets = async (
  id: number,
  targets: Array<{ target_clause_no: string; amendment_chunk_id: number }>
) => {
  const res = await client.put<{
    id: number
    targets: Array<{ amendment_chunk_id: number; target_clause_no: string; source: string }>
    ingest_warnings: string[]
  }>(`/contracts/${id}/amendment-targets`, { targets })
  return res.data
}

export const search = async (params: {
  q: string
  supplier?: string
  as_of?: string
  top_k?: number
  include_inactive?: boolean
}): Promise<ContractSearchResult> => {
  const res = await client.get<ContractSearchResult>('/contracts/search', { params })
  return res.data
}

export const fileUrl = (id: number): string => `/api/contracts/${id}/file`

export const downloadFile = async (id: number, fallbackName: string): Promise<void> => {
  const res = await client.get<Blob>(`/contracts/${id}/file`, { responseType: 'blob' })
  const disposition = String(res.headers['content-disposition'] || '')
  const match = disposition.match(/filename\*?=(?:UTF-8''|")?([^";]+)/i)
  const filename = match ? decodeURIComponent(match[1].replace(/"/g, '')) : fallbackName
  const url = window.URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.URL.revokeObjectURL(url)
}

export const listSuppliers = async (): Promise<SupplierOption[]> => {
  const res = await client.get<SupplierOption[]>('/suppliers')
  return Array.isArray(res.data) ? res.data : []
}

export const getTerms = async (contractId: number): Promise<ContractTermsResponse> => {
  const res = await client.get<ContractTermsResponse>(`/contracts/${contractId}/terms`)
  return res.data
}

export const patchTerm = async (
  termId: number,
  body: { value_num?: number; unit?: string; note?: string | null }
): Promise<ContractTerm> => {
  const res = await client.patch<ContractTerm>(`/contracts/terms/${termId}`, body)
  return res.data
}

export const confirmTerm = async (termId: number): Promise<ContractTerm> => {
  const res = await client.post<ContractTerm>(`/contracts/terms/${termId}/confirm`)
  return res.data
}

export const rejectTerm = async (termId: number, note?: string): Promise<ContractTerm> => {
  const res = await client.post<ContractTerm>(
    `/contracts/terms/${termId}/reject`,
    note !== undefined ? { note } : undefined
  )
  return res.data
}

export const confirmAllTerms = async (
  contractId: number
): Promise<{ contract_id: number; confirmed_count: number; confirmed_ids: number[] }> => {
  const res = await client.post<{
    contract_id: number
    confirmed_count: number
    confirmed_ids: number[]
  }>(`/contracts/${contractId}/terms/confirm-all`)
  return res.data
}

export const extractTerms = async (
  contractId: number
): Promise<{ id: number; contract_no: string; status: string }> => {
  const res = await client.post<{ id: number; contract_no: string; status: string }>(
    `/contracts/${contractId}/extract-terms`
  )
  return res.data
}

export function buildContractNoMap(items: Contract[]): Record<string, number> {
  const map: Record<string, number> = {}
  for (const item of items) {
    if (item.contract_no) map[item.contract_no] = item.id
    for (const am of item.amendments || []) {
      if (am.contract_no) map[am.contract_no] = am.id
    }
  }
  return map
}
