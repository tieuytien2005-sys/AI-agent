import React from 'react'
import { currencyCode, formatAmount } from './money.ts'

export interface MoneyProps {
  value: number | null | undefined
  currency?: string | null
  size?: 'sm' | 'md' | 'lg'
  unit?: string
  alignCodeColumn?: boolean
  className?: string
}

const SIZE_CLASSES: Record<'sm' | 'md' | 'lg', { amount: string; code: string }> = {
  sm: { amount: 'text-xs', code: 'text-[10px]' },
  md: { amount: 'text-sm', code: 'text-xs' },
  lg: { amount: 'text-base', code: 'text-xs' },
}

export const Money: React.FC<MoneyProps> = ({
  value,
  currency,
  size = 'md',
  unit,
  alignCodeColumn = false,
  className = '',
}) => {
  const formatted = formatAmount(value, currency)
  const code = currencyCode(currency)
  const isMissingCurrency = code === '—'
  const sz = SIZE_CLASSES[size]

  return (
    <span className={`inline-flex items-baseline gap-1.5 font-mono tabular-nums whitespace-nowrap ${className}`}>
      <span className={sz.amount}>{formatted}</span>
      <span
        className={`${sz.code} font-normal text-ink-3 ${
          alignCodeColumn ? 'inline-block w-10 text-left' : ''
        }`}
        title={isMissingCurrency ? 'Không rõ loại tiền' : undefined}
      >
        {code}
        {unit ? ` / ${unit}` : ''}
      </span>
    </span>
  )
}

export default Money
