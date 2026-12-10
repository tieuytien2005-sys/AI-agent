import React from 'react'

export type BadgeVariant =
  | 'high'
  | 'medium'
  | 'low'
  | 'shortage'
  | 'excess'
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
  // Alert types
  shortage: 'bg-high-soft/70 text-high border-high/35',
  excess: 'bg-brand-soft text-brand border-brand/40',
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
  // Contract validity & ingest statuses
  active: 'bg-low-soft text-low border-low/40',
  expired: 'bg-sunk text-ink-2 border-rule',
  not_yet_effective: 'bg-med-soft text-med border-med/40',
  ready: 'bg-low-soft text-low border-low/40',
  processing: 'bg-med-soft text-med border-med/40',
  archived: 'bg-sunk text-ink-3 border-rule',
  // Contract compliance statuses & checks
  ok: 'bg-low-soft text-low border-low/40',
  warn: 'bg-med-soft text-med border-med/40',
  blocked: 'bg-high-soft text-high border-high/40',
  unchecked: 'bg-sunk text-ink-2 border-rule',
  info: 'bg-brand-soft text-brand border-brand/40',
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
  SHORTAGE: 'Thiếu',
  EXCESS: 'Dư',
  ACTIVE: 'Còn hiệu lực',
  EXPIRED: 'Hết hạn',
  NOT_YET_EFFECTIVE: 'Chưa hiệu lực',
  READY: 'Sẵn sàng',
  PROCESSING: 'Đang xử lý',
  ARCHIVED: 'Ngừng dùng',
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
