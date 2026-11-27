import React from 'react'

export type BadgeVariant =
  | 'high'
  | 'medium'
  | 'low'
  | 'draft'
  | 'pending'
  | 'pending_approval'
  | 'approved'
  | 'rejected'
  | 'revised'
  | 'request_changes'
  | 'admin'
  | 'manager'
  | 'purchaser'
  | 'viewer'

interface BadgeProps {
  variant: BadgeVariant | string
  children?: React.ReactNode
  className?: string
  title?: string
}

const VARIANT_STYLES: Record<string, string> = {
  // Risk levels
  high: 'bg-high-soft text-high border-high/40',
  medium: 'bg-med-soft text-med border-med/40',
  low: 'bg-low-soft text-low border-low/40',
  // Request & run statuses
  draft: 'bg-sunk text-ink-2 border-rule',
  pending: 'bg-med-soft text-med border-med/40',
  pending_approval: 'bg-med-soft text-med border-med/40',
  approved: 'bg-low-soft text-low border-low/40',
  succeeded: 'bg-low-soft text-low border-low/40',
  rejected: 'bg-high-soft text-high border-high/40',
  failed: 'bg-high-soft text-high border-high/40',
  revised: 'bg-brand-soft text-brand border-brand/40',
  request_changes: 'bg-med-soft text-med border-med/40',
  // User roles
  admin: 'bg-high-soft text-high border-high/40',
  manager: 'bg-brand-soft text-brand border-brand/40',
  purchaser: 'bg-low-soft text-low border-low/40',
  viewer: 'bg-sunk text-ink-2 border-rule',
}

const VIETNAMESE_LABELS: Record<string, string> = {
  DRAFT: 'Nháp',
  PENDING: 'Chờ duyệt',
  PENDING_APPROVAL: 'Chờ duyệt',
  APPROVED: 'Đã duyệt',
  REJECTED: 'Từ chối',
  REVISED: 'Đã chỉnh sửa',
  REQUEST_CHANGES: 'Yêu cầu sửa',
  SUBMIT: 'Nộp duyệt',
  APPROVE: 'Phê duyệt',
  REJECT: 'Từ chối',
  CREATE_DRAFT: 'Tạo phiếu nháp',
  SUCCEEDED: 'Thành công',
  FAILED: 'Thất bại',
  RUNNING: 'Đang chạy',
  HIGH: 'Cao',
  MEDIUM: 'Trung bình',
  LOW: 'Thấp',
  ADMIN: 'Quản trị',
  MANAGER: 'Quản lý',
  PURCHASER: 'Mua hàng',
  VIEWER: 'Quan sát',
}

export const Badge: React.FC<BadgeProps> = ({ variant, children, className = '', title }) => {
  const key = String(variant || 'draft').toLowerCase()
  const style = VARIANT_STYLES[key] || VARIANT_STYLES.draft

  const rawText = typeof children === 'string' ? children.trim().toUpperCase() : ''
  const displayLabel =
    rawText && VIETNAMESE_LABELS[rawText]
      ? VIETNAMESE_LABELS[rawText]
      : children ?? (VIETNAMESE_LABELS[key.toUpperCase()] || key)
  const codeTitle = title ?? (rawText || key.toUpperCase())

  return (
    <span
      title={codeTitle}
      className={`inline-flex items-center px-2 py-0.5 text-[11px] font-semibold rounded-sm border font-mono tracking-tight whitespace-nowrap ${style} ${className}`}
    >
      {displayLabel}
    </span>
  )
}

export default Badge
