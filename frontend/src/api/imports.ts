import client from './client'

export type ImportType = 'products' | 'locations' | 'suppliers' | 'quotes' | 'inventory' | 'sales'

export interface ImportRowError {
  row: number
  column: string
  value: string
  message: string
  hint?: string | null
}

export interface ImportResult {
  status: 'SUCCESS' | 'PARTIAL' | 'FAILED'
  file?: string
  rows_total: number
  rows_inserted: number
  rows_updated: number
  rows_skipped: number
  errors: ImportRowError[]
  duration_ms: number
  forecast_rerun_triggered?: boolean
}

export interface ForecastLatestRun {
  run: {
    id: number
    model_name: string
    model_version: string
    trained_until: string
    horizon_days: number
    created_at: string
    skus_covered: number
  } | null
  latest_event: {
    action: string
    after_data: Record<string, unknown> | null
    created_at: string
  } | null
}

function parseCsvLine(line: string): string[] {
  const out: string[] = []
  let cur = ''
  let inQuotes = false
  for (let i = 0; i < line.length; i++) {
    const ch = line[i]
    if (inQuotes) {
      if (ch === '"' && line[i + 1] === '"') {
        cur += '"'
        i++
      } else if (ch === '"') {
        inQuotes = false
      } else {
        cur += ch
      }
    } else if (ch === '"') {
      inQuotes = true
    } else if (ch === ',') {
      out.push(cur)
      cur = ''
    } else {
      cur += ch
    }
  }
  out.push(cur)
  return out
}

function parseCsvToObjects(text: string): Record<string, string>[] {
  const lines = text
    .replace(/^\uFEFF/, '')
    .split(/\r?\n/)
    .filter((l) => l.trim() !== '')
  if (lines.length < 2) return []
  const headers = parseCsvLine(lines[0]).map((h) => h.trim())
  return lines.slice(1).map((line) => {
    const vals = parseCsvLine(line)
    const obj: Record<string, string> = {}
    headers.forEach((h, idx) => {
      obj[h] = (vals[idx] ?? '').trim()
    })
    return obj
  })
}

export const uploadImport = async (type: ImportType, file: File) => {
  // Backend /import/products và /import/locations nhận JSON array; các loại còn lại nhận multipart CSV
  if (type === 'products' || type === 'locations') {
    const text = await file.text()
    const payload = parseCsvToObjects(text)
    return client.post<ImportResult>(`/import/${type}`, payload)
  }
  const fd = new FormData()
  fd.append('file', file)
  return client.post<ImportResult>(`/import/${type}`, fd)
}

export const downloadTemplate = (type: ImportType) =>
  client.get(`/import/template/${type}`, { responseType: 'blob' })

export const getLatestForecastRun = () =>
  client.get<ForecastLatestRun>('/forecasts/runs/latest')
