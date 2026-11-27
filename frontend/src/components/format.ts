function parseIsoDateParts(iso?: string | null): { y: string; m: string; d: string } | null {
  if (!iso) return null
  const match = String(iso).trim().match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (!match) return null
  return { y: match[1], m: match[2], d: match[3] }
}

/** Định dạng ngày nghiệp vụ: "2016-06-08" -> "08/06/2016" */
export function fmtBizDate(iso?: string | null): string {
  if (!iso) return '—'
  const parts = parseIsoDateParts(iso)
  if (parts) return `${parts.d}/${parts.m}/${parts.y}`
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  const dd = String(d.getDate()).padStart(2, '0')
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  return `${dd}/${mm}/${d.getFullYear()}`
}

/** Định dạng khoảng ngày nghiệp vụ: "02/06–08/06/2016" */
export function fmtBizDateRange(start?: string | null, end?: string | null): string {
  if (!start && !end) return '—'
  if (!end) return fmtBizDate(start)
  if (!start) return fmtBizDate(end)
  const s = parseIsoDateParts(start)
  const e = parseIsoDateParts(end)
  if (s && e) {
    if (s.y === e.y) return `${s.d}/${s.m}–${e.d}/${e.m}/${e.y}`
    return `${s.d}/${s.m}/${s.y}–${e.d}/${e.m}/${e.y}`
  }
  return `${fmtBizDate(start)}–${fmtBizDate(end)}`
}

/** Định dạng thời gian kiểm toán: "HH:mm · dd/MM/yyyy" */
export function fmtAuditTime(iso?: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  const hh = String(d.getHours()).padStart(2, '0')
  const mi = String(d.getMinutes()).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  return `${hh}:${mi} · ${dd}/${mm}/${d.getFullYear()}`
}

/** Định dạng số theo chuẩn vi-VN (dấu chấm hàng nghìn, dấu phẩy thập phân) */
export function fmtNumber(value?: number | null, digits = 1): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return new Intl.NumberFormat('vi-VN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(Number(value))
}

/** Định dạng mọi số lượng hàng hóa chuẩn vi-VN với đúng 1 chữ số thập phân */
export function fmtQty(value?: number | null): string {
  return fmtNumber(value, 1)
}

/** Định dạng phần trăm theo chuẩn vi-VN: 0.942 -> "94,2%", 94.2 -> "94,2%" */
export function fmtPercent(value?: number | null, digits = 1): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  const num = Number(value)
  const pct = num > 0 && num <= 1 ? num * 100 : num
  return `${fmtNumber(pct, digits)}%`
}
