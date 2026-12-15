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

const VN_TZ = 'Asia/Ho_Chi_Minh'

function getVnDateParts(iso?: string | null): Record<string, string> | null {
  if (!iso) return null
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return null
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: VN_TZ,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).formatToParts(d)
  const map: Record<string, string> = {}
  for (const p of parts) {
    if (p.type !== 'literal') map[p.type] = p.value
  }
  return map
}

/** Định dạng thời gian giờ Việt Nam: "HH:mm · dd/MM/yyyy" */
export function fmtVnTime(iso?: string | null): string {
  if (!iso) return '—'
  const p = getVnDateParts(iso)
  if (!p) return String(iso)
  return `${p.hour}:${p.minute} · ${p.day}/${p.month}/${p.year}`
}

/** Định dạng ngắn giờ Việt Nam: "HH:mm dd/MM" */
export function fmtVnShortTime(iso?: string | null): string {
  if (!iso) return '—'
  const p = getVnDateParts(iso)
  if (!p) return String(iso)
  return `${p.hour}:${p.minute} ${p.day}/${p.month}`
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

export interface ComplianceBadgeMeta {
  label: string
  variant: 'ok' | 'warn' | 'blocked' | 'unchecked' | 'info'
}

export const COMPLIANCE_STATUS_META: Record<string, ComplianceBadgeMeta> = {
  OK: { label: 'Hợp lệ', variant: 'ok' },
  WARN: { label: 'Cảnh báo', variant: 'warn' },
  BLOCKED: { label: 'Bị loại', variant: 'blocked' },
  UNCHECKED: { label: 'Chưa kiểm', variant: 'unchecked' },
}

export const COMPLIANCE_CHECK_META: Record<string, ComplianceBadgeMeta> = {
  NO_ACTIVE_CONTRACT: { label: 'Không có hợp đồng hiệu lực', variant: 'blocked' },
  PRICE_ABOVE_CEILING: { label: 'Vượt giá trần', variant: 'blocked' },
  ON_TIME_BELOW_COMMITMENT: { label: 'Đúng hạn thấp hơn cam kết', variant: 'warn' },
  MOQ_MISMATCH: { label: 'MOQ lệch hợp đồng', variant: 'warn' },
  LEAD_TIME_MISMATCH: { label: 'Thời gian giao lệch hợp đồng', variant: 'warn' },
  SKU_NOT_IN_PRICE_TABLE: { label: 'Không có trong bảng giá trần', variant: 'warn' },
  TERMS_UNCONFIRMED: { label: 'Điều khoản chưa xác nhận', variant: 'unchecked' },
  ON_TIME_NO_DATA: { label: 'Chưa đủ dữ liệu đúng hạn', variant: 'unchecked' },
  DISCOUNT_TIER_APPLIED: { label: 'Chiết khấu theo hợp đồng', variant: 'info' },
  SUPPLIER_OVERWRITE: { label: 'Ghi đè NCC', variant: 'warn' },
  PARTIAL_CORE_DATE: { label: 'Thiếu chuỗi lõi', variant: 'warn' },
}

export function getComplianceStatusMeta(status?: string | null): ComplianceBadgeMeta {
  const key = String(status || '').toUpperCase()
  return COMPLIANCE_STATUS_META[key] || { label: key || 'Chưa kiểm', variant: 'unchecked' }
}

export function getComplianceCheckMeta(
  code?: string | null,
  severity?: string | null
): ComplianceBadgeMeta {
  const key = String(code || '').toUpperCase()
  const base = COMPLIANCE_CHECK_META[key] || { label: key || 'Kiểm tra khác', variant: 'unchecked' }
  const sev = String(severity || '').toUpperCase()
  if (sev === 'HARD') return { ...base, variant: 'blocked' }
  if (sev === 'SOFT') return { ...base, variant: 'warn' }
  if (sev === 'UNCHECKED') return { ...base, variant: 'unchecked' }
  if (sev === 'INFO') return { ...base, variant: 'info' }
  return base
}

/** Định dạng phần trăm gọn: số nguyên bỏ phần thập phân, số lẻ 1 chữ số thập phân */
export function fmtCleanPercent(value?: number | null): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  const num = Number(value)
  return `${fmtNumber(num, Number.isInteger(num) ? 0 : 1)}%`
}

export interface SeriesStatusBadge {
  label: string
  variant: 'info' | 'warn' | 'blocked'
  title: string
}

export const SERIES_LEGEND_TEXT =
  'Chú giải nhãn: «Mã hàng mới» = dự báo bổ sung bằng mô hình chung (chưa huấn luyện riêng); «Dự báo đơn giản (7 ngày)» = trung bình 7 ngày gần nhất, chưa hiệu chỉnh khoảng 80%; «Dữ liệu trễ x ngày» = ngày bán cuối trước mốc huấn luyện; «Chưa có tồn kho» = chưa nạp file tồn kho.'

export function getSeriesBadges(item?: {
  forecast_method?: string | null
  data_status?: string | null
  has_inventory?: boolean | null
  history_days?: number | null
  lag_days?: number | null
  series_note?: string | null
  note?: string | null
} | null): SeriesStatusBadge[] {
  if (!item) return []
  const badges: SeriesStatusBadge[] = []
  const fm = String(item.forecast_method || '').toUpperCase()
  const ds = String(item.data_status || '').toUpperCase()
  const note = item.series_note || item.note || ''

  if (fm === 'LGBM_SUPPLEMENT') {
    badges.push({
      label: 'Mã hàng mới',
      variant: 'info',
      title: note || 'Dự báo bổ sung bằng mô hình LightGBM chung',
    })
  } else if (fm === 'FALLBACK_MEAN7') {
    badges.push({
      label: 'Dự báo đơn giản (7 ngày)',
      variant: 'warn',
      title: note || 'Dự báo bằng trung bình 7 ngày gần nhất, chưa hiệu chỉnh khoảng 80%',
    })
  }

  if (ds === 'LAGGING') {
    const lag = item.lag_days ?? 0
    badges.push({
      label: `Dữ liệu trễ ${lag} ngày`,
      variant: 'warn',
      title: `Ngày bán cuối trễ ${lag} ngày so với mốc huấn luyện`,
    })
  }

  if (item.has_inventory === false) {
    badges.push({
      label: 'Chưa có tồn kho',
      variant: 'blocked',
      title: 'Chưa có dòng tồn kho trong inventory_levels; cần nạp file inventory',
    })
  }

  return badges
}
