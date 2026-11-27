const DIGITS: Record<string, number> = { VND: 0, USD: 2 }

export function formatAmount(value: number | null | undefined, currency?: string | null): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  const code = (currency || '').toUpperCase()
  const digits = DIGITS[code] ?? 2
  return new Intl.NumberFormat('vi-VN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(Number(value))
}

export function currencyCode(currency?: string | null): string {
  return currency ? currency.toUpperCase() : '—'
}
