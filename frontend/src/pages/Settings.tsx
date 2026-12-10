import React, { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { AlertTriangle, CheckCircle2, History, RotateCcw, Save, Sliders } from 'lucide-react'
import {
  getSettings,
  getSettingsHistory,
  previewSettings,
  resetSettings,
  updateSettings,
} from '../api/settings'
import Badge from '../components/Badge'
import Modal from '../components/Modal'
import PageHeader from '../components/PageHeader'
import Spinner from '../components/Spinner'
import { fmtAuditTime, fmtBizDate, fmtNumber } from '../components/format'
import { useAuthStore } from '../store/authStore'
import type { SettingsPreviewResponse, SystemSettingItem } from '../types'

const SCORING_WEIGHT_KEYS = [
  'scoring.weight_price',
  'scoring.weight_lead',
  'scoring.weight_reliability',
] as const

const ENUM_LABELS: Record<string, string> = {
  ALERTS: 'Chỉ SKU có cảnh báo',
  ALL: 'Tất cả SKU',
  HARD: 'HARD — Chặn phương án',
  SOFT: 'SOFT — Cảnh báo mềm',
  DRAFT: 'Nháp (DRAFT)',
  PENDING_APPROVAL: 'Chờ duyệt (PENDING_APPROVAL)',
  '7': '7 ngày',
  '14': '14 ngày',
  '28': '28 ngày',
}

const ALERT_TYPE_LABELS: Record<string, string> = {
  SHORTAGE: 'Thiếu',
  EXCESS: 'Dư',
}

const SEVERITY_LABELS: Record<string, string> = {
  HIGH: 'Cao',
  MEDIUM: 'Trung bình',
  LOW: 'Thấp',
}

function valuesEqual(a: any, b: any, valueType: string): boolean {
  if (valueType === 'enum_list') {
    const la = Array.isArray(a) ? [...a].sort() : []
    const lb = Array.isArray(b) ? [...b].sort() : []
    return la.length === lb.length && la.every((v, i) => v === lb[i])
  }
  if (valueType === 'float') {
    const na = Number(a)
    const nb = Number(b)
    if (!Number.isFinite(na) || !Number.isFinite(nb)) return String(a) === String(b)
    return Math.abs(na - nb) < 1e-6
  }
  if (valueType === 'int') {
    const na = Number(a)
    const nb = Number(b)
    if (!Number.isFinite(na) || !Number.isFinite(nb)) return String(a) === String(b)
    return na === nb
  }
  if (valueType === 'string_or_null') {
    return (a ?? '') === (b ?? '')
  }
  return a === b
}

function formatSettingValue(val: any, valueType: string, key?: string): string {
  if (val === null || val === undefined || val === '') {
    if (key === 'display.dashboard_default_store' || valueType === 'string_or_null') {
      return 'Tất cả cửa hàng'
    }
    return '—'
  }
  if (valueType === 'bool') return val ? 'Bật' : 'Tắt'
  if (valueType === 'enum_list' && Array.isArray(val)) {
    return val.map((v) => ENUM_LABELS[String(v)] || String(v)).join(', ')
  }
  if (valueType === 'enum') {
    return ENUM_LABELS[String(val)] || String(val)
  }
  if (valueType === 'float') {
    return fmtNumber(Number(val), 1)
  }
  if (valueType === 'int') {
    if (key === 'display.default_forecast_horizon') return `${val} ngày`
    if (key?.startsWith('scoring.weight_')) return `${val}%`
    return String(val)
  }
  return String(val)
}

function formatConstraint(item: SystemSettingItem): string {
  const c = item.constraints || {}
  if (item.value_type === 'int') {
    if (Array.isArray(c.options)) {
      return `Chọn trong: ${c.options.join(', ')}`
    }
    const parts: string[] = []
    if (c.min !== undefined && c.max !== undefined) parts.push(`${c.min} – ${c.max}`)
    if (c.gt_key === 'alerts.excess_medium_days') parts.push('phải > ngưỡng Dư Trung bình')
    if (c.sum_group === 'scoring_weights') parts.push('tổng 3 trọng số = 100')
    return parts.join(' · ') || 'Số nguyên'
  }
  if (item.value_type === 'float') {
    const stepTxt = c.step ? `, bước ${fmtNumber(c.step, 1)}` : ''
    const ltTxt = c.lt_key === 'alerts.warning_rop_multiplier' ? ' · phải < hệ số cảnh báo thấp' : ''
    return `${fmtNumber(c.min, 1)} – ${fmtNumber(c.max, 1)}${stepTxt}${ltTxt}`
  }
  if (item.value_type === 'bool') return 'Bật / Tắt'
  if (item.value_type === 'enum') {
    return Array.isArray(c.options) ? c.options.join(' hoặc ') : 'Danh sách chọn'
  }
  if (item.value_type === 'enum_list') {
    return 'Chọn ít nhất 1 trạng thái'
  }
  if (item.value_type === 'string_or_null') {
    return 'Tất cả hoặc chọn 1 cửa hàng'
  }
  return '—'
}

export const Settings: React.FC = () => {
  const queryClient = useQueryClient()
  const { user } = useAuthStore()
  const isAdmin = user?.role === 'ADMIN'

  const [activeTab, setActiveTab] = useState<'config' | 'history'>('config')
  const [drafts, setDrafts] = useState<Record<string, any>>({})
  const [saveReason, setSaveReason] = useState('')
  const [confirmSaveModal, setConfirmSaveModal] = useState<{ rescan: boolean } | null>(null)
  const [resetModal, setResetModal] = useState<{
    keys: 'ALL' | string[]
    title: string
    affectsAlerts: boolean
  } | null>(null)
  const [resetReason, setResetReason] = useState('')
  const [previewData, setPreviewData] = useState<SettingsPreviewResponse | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [previewError, setPreviewError] = useState<string | null>(null)

  const {
    data: settingsData,
    isLoading,
    isError,
  } = useQuery({
    queryKey: ['system-settings'],
    queryFn: getSettings,
  })

  const {
    data: historyData,
    isLoading: historyLoading,
  } = useQuery({
    queryKey: ['system-settings-history'],
    queryFn: () => getSettingsHistory(50),
  })

  const itemsByKey = useMemo(() => {
    const map: Record<string, SystemSettingItem> = {}
    for (const item of settingsData?.items || []) {
      map[item.key] = item
    }
    return map
  }, [settingsData])

  const minReasonChars = useMemo(() => {
    const raw = itemsByKey['approval.min_reason_chars']?.value
    const n = Number(raw)
    return Number.isFinite(n) && n >= 5 ? n : 10
  }, [itemsByKey])

  const effectiveValues = useMemo(() => {
    const map: Record<string, any> = {}
    for (const item of settingsData?.items || []) {
      map[item.key] = Object.prototype.hasOwnProperty.call(drafts, item.key)
        ? drafts[item.key]
        : item.value
    }
    return map
  }, [settingsData, drafts])

  const dirtyChanges = useMemo(() => {
    const out: Record<string, any> = {}
    for (const item of settingsData?.items || []) {
      if (!Object.prototype.hasOwnProperty.call(drafts, item.key)) continue
      const candidate = drafts[item.key]
      if (!valuesEqual(candidate, item.value, item.value_type)) {
        out[item.key] = candidate
      }
    }
    return out
  }, [settingsData, drafts])

  const dirtyKeys = useMemo(() => Object.keys(dirtyChanges), [dirtyChanges])
  const hasDirtyAlerts = useMemo(
    () => dirtyKeys.some((k) => Boolean(itemsByKey[k]?.affects_alerts)),
    [dirtyKeys, itemsByKey]
  )

  const scoringWeightSum = useMemo(() => {
    return SCORING_WEIGHT_KEYS.reduce((acc, k) => {
      const v = Number(effectiveValues[k])
      return acc + (Number.isFinite(v) ? v : 0)
    }, 0)
  }, [effectiveValues])

  const validationErrors = useMemo(() => {
    const errs: Record<string, string> = {}
    for (const item of settingsData?.items || []) {
      const v = effectiveValues[item.key]
      const c = item.constraints || {}
      if (item.value_type === 'int') {
        const num = Number(v)
        if (v === '' || v === null || v === undefined || !Number.isInteger(num)) {
          errs[item.key] = 'Phải là số nguyên hợp lệ.'
        } else {
          if (Array.isArray(c.options) && !c.options.includes(num)) {
            errs[item.key] = `Chỉ chấp nhận: ${c.options.join(', ')}.`
          }
          if (c.min !== undefined && num < Number(c.min)) {
            errs[item.key] = `Tối thiểu là ${c.min}.`
          }
          if (c.max !== undefined && num > Number(c.max)) {
            errs[item.key] = `Tối đa là ${c.max}.`
          }
        }
      } else if (item.value_type === 'float') {
        const num = Number(v)
        if (v === '' || v === null || v === undefined || !Number.isFinite(num)) {
          errs[item.key] = 'Phải là số hợp lệ.'
        } else {
          if (c.min !== undefined && num < Number(c.min) - 1e-9) {
            errs[item.key] = `Tối thiểu là ${fmtNumber(c.min, 1)}.`
          }
          if (c.max !== undefined && num > Number(c.max) + 1e-9) {
            errs[item.key] = `Tối đa là ${fmtNumber(c.max, 1)}.`
          }
        }
      } else if (item.value_type === 'enum_list') {
        if (!Array.isArray(v) || v.length < Number(c.min_items || 1)) {
          errs[item.key] = `Chọn ít nhất ${c.min_items || 1} trạng thái.`
        }
      }
    }

    const medDays = Number(effectiveValues['alerts.excess_medium_days'])
    const highDays = Number(effectiveValues['alerts.excess_high_days'])
    if (
      !errs['alerts.excess_medium_days'] &&
      !errs['alerts.excess_high_days'] &&
      Number.isFinite(medDays) &&
      Number.isFinite(highDays) &&
      highDays <= medDays
    ) {
      errs['alerts.excess_high_days'] = `Ngưỡng Dư Cao (${highDays} ngày) phải lớn hơn ngưỡng Dư Trung bình (${medDays} ngày).`
    }

    const medRop = Number(effectiveValues['alerts.medium_rop_multiplier'])
    const warnRop = Number(effectiveValues['alerts.warning_rop_multiplier'])
    if (
      !errs['alerts.medium_rop_multiplier'] &&
      !errs['alerts.warning_rop_multiplier'] &&
      Number.isFinite(medRop) &&
      Number.isFinite(warnRop) &&
      medRop >= warnRop - 1e-9
    ) {
      errs['alerts.medium_rop_multiplier'] = `Hệ số cảnh báo trung bình (${fmtNumber(medRop, 1)}) phải nhỏ hơn hệ số cảnh báo thấp (${fmtNumber(warnRop, 1)}).`
    }

    const anyWeightErr = SCORING_WEIGHT_KEYS.some((k) => Boolean(errs[k]))
    if (!anyWeightErr && scoringWeightSum !== 100) {
      const msg = `Tổng 3 trọng số chấm điểm NCC phải bằng 100% (hiện tại: ${scoringWeightSum}%).`
      for (const wk of SCORING_WEIGHT_KEYS) {
        errs[wk] = msg
      }
    }

    return errs
  }, [settingsData, effectiveValues, scoringWeightSum])

  const hasValidationErrors = Object.keys(validationErrors).length > 0
  const dirtyChangesJson = useMemo(() => JSON.stringify(dirtyChanges), [dirtyChanges])

  // Tự gọi preview (debounce 500ms) khi có thông số affects_alerts thay đổi và hợp lệ
  useEffect(() => {
    if (!isAdmin || !hasDirtyAlerts || hasValidationErrors) {
      setPreviewData(null)
      setPreviewError(null)
      setPreviewLoading(false)
      return
    }
    let cancelled = false
    setPreviewLoading(true)
    setPreviewError(null)

    const timer = window.setTimeout(async () => {
      try {
        const res = await previewSettings(dirtyChanges)
        if (!cancelled) {
          setPreviewData(res)
          setPreviewLoading(false)
        }
      } catch (err: any) {
        if (!cancelled) {
          const detail = err?.response?.data?.detail
          setPreviewError(
            typeof detail === 'string'
              ? detail
              : detail?.message || 'Không thể chạy xem trước ảnh hưởng.'
          )
          setPreviewData(null)
          setPreviewLoading(false)
        }
      }
    }, 500)

    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAdmin, hasDirtyAlerts, hasValidationErrors, dirtyChangesJson])

  const invalidateAllAfterChange = () => {
    queryClient.invalidateQueries({ queryKey: ['system-settings'] })
    queryClient.invalidateQueries({ queryKey: ['system-settings-history'] })
    queryClient.invalidateQueries({ queryKey: ['dashboard-store-summary'] })
    queryClient.invalidateQueries({ queryKey: ['dashboard-series'] })
    queryClient.invalidateQueries({ queryKey: ['alerts'] })
    queryClient.invalidateQueries({ queryKey: ['series-state'] })
  }

  const updateMutation = useMutation({
    mutationFn: (payload: { changes: Record<string, any>; reason: string; rescan: boolean }) =>
      updateSettings(payload),
    onSuccess: (res: any, vars) => {
      toast.success(
        vars.rescan
          ? `Đã lưu cấu hình phiên bản ${res.version} và quét lại cảnh báo!`
          : `Đã lưu cấu hình phiên bản ${res.version}!`
      )
      setDrafts({})
      setSaveReason('')
      setPreviewData(null)
      setConfirmSaveModal(null)
      invalidateAllAfterChange()
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail
      const msg =
        typeof detail === 'string'
          ? detail
          : detail?.message || 'Không thể lưu cấu hình.'
      toast.error(msg)
    },
  })

  const resetMutation = useMutation({
    mutationFn: (payload: { keys: 'ALL' | string[]; reason: string; rescan: boolean }) =>
      resetSettings(payload),
    onSuccess: (res: any, vars) => {
      if (res?.no_changes) {
        toast('Các thông số đã ở giá trị mặc định.')
      } else {
        toast.success(
          vars.rescan
            ? `Đã khôi phục mặc định (phiên bản ${res.version}) và quét lại cảnh báo!`
            : `Đã khôi phục mặc định (phiên bản ${res.version})!`
        )
      }
      setDrafts({})
      setPreviewData(null)
      setResetModal(null)
      setResetReason('')
      invalidateAllAfterChange()
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail
      const msg =
        typeof detail === 'string'
          ? detail
          : detail?.message || 'Không thể khôi phục mặc định.'
      toast.error(msg)
    },
  })

  const setFieldValue = (key: string, value: any) => {
    setDrafts((prev) => ({ ...prev, [key]: value }))
  }

  const revertField = (key: string) => {
    setDrafts((prev) => {
      const next = { ...prev }
      delete next[key]
      return next
    })
  }

  const trimmedSaveReason = saveReason.trim()
  const canSubmitSave =
    isAdmin &&
    dirtyKeys.length > 0 &&
    !hasValidationErrors &&
    trimmedSaveReason.length >= minReasonChars &&
    !updateMutation.isPending

  const hasAnyNonDefault = useMemo(
    () => (settingsData?.items || []).some((item) => !item.is_default),
    [settingsData]
  )

  const trimmedResetReason = resetReason.trim()
  const canConfirmReset = trimmedResetReason.length >= minReasonChars && !resetMutation.isPending

  const groupedItems = useMemo(() => {
    const groups = settingsData?.groups || []
    const items = settingsData?.items || []
    return groups.map((g) => ({
      ...g,
      items: items.filter((it) => it.group_key === g.key),
    }))
  }, [settingsData])

  const sysInfo = settingsData?.system_info

  const renderInput = (item: SystemSettingItem) => {
    const val = effectiveValues[item.key]
    const disabled = !isAdmin
    const inputId = `setting-input-${item.key}`

    if (item.value_type === 'bool') {
      const checked = Boolean(val)
      return (
        <button
          id={inputId}
          type="button"
          role="switch"
          aria-checked={checked}
          disabled={disabled}
          onClick={() => setFieldValue(item.key, !checked)}
          className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-sm border font-mono text-xs font-semibold transition-colors ${
            checked
              ? 'bg-brand text-card border-ink'
              : 'bg-sunk text-ink-2 border-rule'
          } disabled:opacity-60 disabled:cursor-not-allowed`}
        >
          <span>{checked ? 'Đang bật' : 'Đang tắt'}</span>
        </button>
      )
    }

    if (item.value_type === 'string_or_null') {
      return (
        <select
          id={inputId}
          disabled={disabled}
          value={val ?? ''}
          onChange={(e) => setFieldValue(item.key, e.target.value === '' ? null : e.target.value)}
          className="field font-mono text-xs max-w-xs disabled:opacity-60 disabled:bg-sunk/60"
        >
          <option value="">Tất cả cửa hàng</option>
          {(settingsData?.stores || []).map((st) => (
            <option key={st.code} value={st.code}>
              {st.code} — {st.name}
            </option>
          ))}
        </select>
      )
    }

    if (item.value_type === 'enum') {
      const opts: string[] = Array.isArray(item.constraints?.options)
        ? item.constraints.options
        : []
      return (
        <select
          id={inputId}
          disabled={disabled}
          value={String(val ?? '')}
          onChange={(e) => setFieldValue(item.key, e.target.value)}
          className="field font-mono text-xs max-w-xs disabled:opacity-60 disabled:bg-sunk/60"
        >
          {opts.map((o) => (
            <option key={o} value={o}>
              {ENUM_LABELS[o] || o}
            </option>
          ))}
        </select>
      )
    }

    if (item.value_type === 'enum_list') {
      const opts: string[] = Array.isArray(item.constraints?.options)
        ? item.constraints.options
        : []
      const selected: string[] = Array.isArray(val) ? val : []
      return (
        <div className="flex flex-wrap gap-3">
          {opts.map((opt) => {
            const isChecked = selected.includes(opt)
            return (
              <label
                key={opt}
                className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-sm border text-xs font-mono ${
                  isChecked ? 'border-brand bg-brand-soft/45 text-ink font-semibold' : 'border-rule bg-paper text-ink-2'
                } ${disabled ? 'opacity-60 cursor-not-allowed' : 'cursor-pointer'}`}
              >
                <input
                  type="checkbox"
                  disabled={disabled}
                  checked={isChecked}
                  onChange={() => {
                    const next = isChecked
                      ? selected.filter((x) => x !== opt)
                      : [...selected, opt]
                    setFieldValue(item.key, next)
                  }}
                  className="accent-[rgb(var(--brand))]"
                />
                <span>{ENUM_LABELS[opt] || opt}</span>
              </label>
            )
          })}
        </div>
      )
    }

    if (item.value_type === 'int' && Array.isArray(item.constraints?.options)) {
      const opts: number[] = item.constraints.options
      return (
        <select
          id={inputId}
          disabled={disabled}
          value={String(val ?? '')}
          onChange={(e) => setFieldValue(item.key, Number(e.target.value))}
          className="field font-mono text-xs max-w-[180px] disabled:opacity-60 disabled:bg-sunk/60"
        >
          {opts.map((o) => (
            <option key={o} value={String(o)}>
              {ENUM_LABELS[String(o)] || String(o)}
            </option>
          ))}
        </select>
      )
    }

    const isFloat = item.value_type === 'float'
    const minAttr = item.constraints?.min
    const maxAttr = item.constraints?.max
    const stepAttr = isFloat ? item.constraints?.step ?? 0.1 : 1

    return (
      <input
        id={inputId}
        type="number"
        disabled={disabled}
        min={minAttr}
        max={maxAttr}
        step={stepAttr}
        value={val === null || val === undefined ? '' : val}
        onChange={(e) => {
          const raw = e.target.value
          if (raw === '') {
            setFieldValue(item.key, '')
            return
          }
          const parsed = isFloat ? Number(raw) : parseInt(raw, 10)
          setFieldValue(item.key, Number.isNaN(parsed) ? raw : parsed)
        }}
        className="field font-mono text-xs tabular-nums max-w-[140px] disabled:opacity-60 disabled:bg-sunk/60"
      />
    )
  }

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow={`Quản trị cấu hình nghiệp vụ · Phiên bản ${settingsData?.current_version ?? '—'}`}
        title="Cài đặt hệ thống"
        description="Điều chỉnh các thông số nghiệp vụ cho cảnh báo tồn kho, chấm điểm nhà cung cấp, kiểm tra hợp đồng và quy trình phê duyệt. Mọi thay đổi đều lưu phiên bản và nhật ký kiểm toán."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {!isAdmin && (
              <Badge variant="manager" title="Quản lý chỉ có quyền xem cấu hình">
                Chỉ xem (Quản lý)
              </Badge>
            )}
            {isAdmin && (
              <button
                type="button"
                disabled={!hasAnyNonDefault || resetMutation.isPending}
                onClick={() => {
                  setResetReason('')
                  setResetModal({
                    keys: 'ALL',
                    title: 'Khôi phục tất cả thông số về mặc định',
                    affectsAlerts: true,
                  })
                }}
                className="btn btn-ghost btn-sm"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                <span>Khôi phục tất cả mặc định</span>
              </button>
            )}
          </div>
        }
      />

      {!isAdmin && (
        <div
          role="status"
          className="px-4 py-3 rounded-sm border border-brand/35 bg-brand-soft/45 text-xs text-ink flex items-center gap-2.5"
        >
          <Sliders className="w-4 h-4 text-brand shrink-0" />
          <span>
            Bạn đang đăng nhập bằng vai trò <strong>Quản lý</strong> — chỉ xem thông số cấu hình và lịch sử thay đổi. Chỉ Quản trị viên mới được phép lưu hoặc khôi phục mặc định.
          </span>
        </div>
      )}

      {/* Tabs: Cấu hình / Lịch sử */}
      <div className="flex items-center gap-2 border-b border-rule">
        <button
          type="button"
          onClick={() => setActiveTab('config')}
          className={`px-4 py-2.5 text-xs font-semibold border-b-2 transition-colors inline-flex items-center gap-2 ${
            activeTab === 'config'
              ? 'border-brand text-brand'
              : 'border-transparent text-ink-2 hover:text-ink'
          }`}
        >
          <Sliders className="w-3.5 h-3.5" />
          <span>Thông số nghiệp vụ</span>
          {dirtyKeys.length > 0 && (
            <span className="px-1.5 py-0.5 rounded-sm bg-med text-card font-mono text-[10px]">
              {dirtyKeys.length} đang sửa
            </span>
          )}
        </button>
        <button
          type="button"
          onClick={() => setActiveTab('history')}
          className={`px-4 py-2.5 text-xs font-semibold border-b-2 transition-colors inline-flex items-center gap-2 ${
            activeTab === 'history'
              ? 'border-brand text-brand'
              : 'border-transparent text-ink-2 hover:text-ink'
          }`}
        >
          <History className="w-3.5 h-3.5" />
          <span>Lịch sử ({historyData?.total ?? 0})</span>
        </button>
      </div>

      {isLoading ? (
        <div className="card p-6 space-y-3">
          <div className="flex items-center gap-2 text-xs font-mono text-ink-2">
            <Spinner size="sm" />
            <span>Đang tải cấu hình hệ thống…</span>
          </div>
          {[1, 2, 3].map((n) => (
            <div key={n} className="h-16 rounded-sm shimmer border border-rule/60" />
          ))}
        </div>
      ) : isError || !settingsData ? (
        <div className="card p-8 text-center space-y-2 bg-high-soft/30">
          <AlertTriangle className="w-6 h-6 text-high mx-auto" />
          <p className="text-sm font-semibold text-high">Không thể tải danh sách cài đặt hệ thống</p>
        </div>
      ) : activeTab === 'config' ? (
        <div className="space-y-6">
          {/* Setting Groups */}
          {groupedItems.map((group) => (
            <section key={group.key} className="card overflow-hidden">
              <div className="card-head">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="card-title">{group.label_vi}</h2>
                  <span className="font-mono text-xs text-ink-3">({group.items.length} thông số)</span>
                </div>
                {group.key === 'scoring' && (
                  <div
                    data-testid="scoring-weight-sum"
                    className={`font-mono text-xs font-semibold px-2.5 py-1 rounded-sm border tabular-nums ${
                      scoringWeightSum === 100
                        ? 'bg-low-soft text-low border-low/40'
                        : 'bg-high-soft text-high border-high/50'
                    }`}
                  >
                    Tổng 3 trọng số: {scoringWeightSum}% / 100%
                  </div>
                )}
              </div>

              {group.key === 'scoring' && scoringWeightSum !== 100 && (
                <div
                  role="alert"
                  className="px-4 py-2.5 bg-high-soft border-b border-high/30 text-xs text-high font-medium flex items-center gap-2"
                >
                  <AlertTriangle className="w-4 h-4 shrink-0" />
                  <span>
                    Tổng 3 trọng số Giá + Thời gian giao + Tỉ lệ đúng hạn phải bằng đúng 100% (hiện tại: {scoringWeightSum}%).
                  </span>
                </div>
              )}

              <div className="divide-y divide-rule">
                {group.items.map((item) => {
                  const isDirty = Object.prototype.hasOwnProperty.call(dirtyChanges, item.key)
                  const errMsg = validationErrors[item.key]

                  return (
                    <div
                      key={item.key}
                      data-setting-key={item.key}
                      className={`p-4 sm:px-5 transition-colors ${
                        isDirty ? 'bg-med-soft/45 border-l-4 border-l-med' : ''
                      }`}
                    >
                      <div className="grid grid-cols-1 lg:grid-cols-[1fr_280px] gap-4 items-start">
                        <div className="space-y-1.5 min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <label
                              htmlFor={`setting-input-${item.key}`}
                              className="text-sm font-semibold text-ink"
                            >
                              {item.label_vi}
                            </label>
                            {isDirty && <Badge variant="warn">Đang sửa</Badge>}
                            {item.affects_alerts && (
                              <Badge variant="info" title="Thay đổi này có thể làm đổi mức cảnh báo tồn kho">
                                Ảnh hưởng cảnh báo
                              </Badge>
                            )}
                            {!item.is_default && (
                              <Badge variant="draft">Khác mặc định</Badge>
                            )}
                          </div>
                          <p className="text-xs text-ink-2 leading-relaxed">{item.description_vi}</p>
                          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-mono text-[11px] text-ink-3 tabular-nums">
                            <span>
                              Đang lưu:{' '}
                              <strong className="text-ink">
                                {formatSettingValue(item.value, item.value_type, item.key)}
                              </strong>
                            </span>
                            <span>
                              Mặc định:{' '}
                              <strong className="text-ink-2">
                                {formatSettingValue(item.default_value, item.value_type, item.key)}
                              </strong>
                            </span>
                            <span>Giới hạn: {formatConstraint(item)}</span>
                          </div>
                          {errMsg && (
                            <p role="alert" className="text-xs font-medium text-high pt-0.5">
                              {errMsg}
                            </p>
                          )}
                        </div>

                        <div className="flex flex-col lg:items-end gap-2">
                          {renderInput(item)}
                          {isAdmin && (
                            <div className="flex flex-wrap items-center gap-2">
                              {isDirty && (
                                <button
                                  type="button"
                                  onClick={() => revertField(item.key)}
                                  className="text-[11px] font-mono text-ink-2 underline underline-offset-2 hover:text-ink"
                                >
                                  Hoàn tác nháp
                                </button>
                              )}
                              {!item.is_default && (
                                <button
                                  type="button"
                                  onClick={() => {
                                    setResetReason('')
                                    setResetModal({
                                      keys: [item.key],
                                      title: `Khôi phục mặc định: ${item.label_vi}`,
                                      affectsAlerts: item.affects_alerts,
                                    })
                                  }}
                                  className="btn btn-ghost btn-sm text-[11px] py-1 px-2"
                                >
                                  <RotateCcw className="w-3 h-3" />
                                  <span>Khôi phục mặc định</span>
                                </button>
                              )}
                            </div>
                          )}
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            </section>
          ))}

          {/* Preview Impact Panel (debounced 500ms when affects_alerts changes) */}
          {isAdmin && hasDirtyAlerts && (
            <section
              data-testid="settings-preview-panel"
              className="card overflow-hidden border-2 border-brand/50"
            >
              <div className="card-head bg-brand-soft/45">
                <div className="space-y-0.5">
                  <h2 className="card-title">Ảnh hưởng nếu áp dụng</h2>
                  <p className="text-xs text-ink-2">
                    Chạy thử quét tồn kho với cấu hình đang chỉnh (chưa ghi vào cơ sở dữ liệu).
                  </p>
                </div>
                {previewLoading && (
                  <div className="flex items-center gap-2 font-mono text-xs text-brand">
                    <Spinner size="sm" />
                    <span>Đang tính ảnh hưởng…</span>
                  </div>
                )}
              </div>

              {hasValidationErrors ? (
                <div className="p-4 text-xs text-high">
                  Sửa hết lỗi kiểm tra hợp lệ ở trên để xem trước ảnh hưởng tới cảnh báo.
                </div>
              ) : previewError ? (
                <div className="p-4 text-xs text-high">{previewError}</div>
              ) : previewData ? (
                <div className="p-4 sm:p-5 space-y-4">
                  <div className="overflow-x-auto">
                    <table className="ledger text-xs table-fixed w-full">
                      <thead>
                        <tr>
                          <th className="w-48">Nhóm cảnh báo</th>
                          <th className="w-24 text-right">Trước</th>
                          <th className="w-24 text-right">Sau</th>
                          <th className="w-24 text-right">Chênh lệch</th>
                        </tr>
                      </thead>
                      <tbody className="font-mono tabular-nums">
                        {(
                          [
                            { label: 'Thiếu hàng — Cao', key: 'SHORTAGE_HIGH' },
                            { label: 'Thiếu hàng — Trung bình', key: 'SHORTAGE_MEDIUM' },
                            { label: 'Thiếu hàng — Thấp', key: 'SHORTAGE_LOW' },
                            { label: 'Dư hàng — Cao', key: 'EXCESS_HIGH' },
                            { label: 'Dư hàng — Trung bình', key: 'EXCESS_MEDIUM' },
                            { label: 'Tổng cảnh báo đang mở', key: 'TOTAL' },
                          ] as const
                        ).map((row) => {
                          const beforeVal = previewData.before[row.key] ?? 0
                          const afterVal = previewData.after[row.key] ?? 0
                          const diff = afterVal - beforeVal
                          const isTotal = row.key === 'TOTAL'
                          return (
                            <tr key={row.key} className={isTotal ? 'bg-sunk/60 font-bold' : ''}>
                              <td className="font-sans text-ink">{row.label}</td>
                              <td className="text-right text-ink-2">{beforeVal}</td>
                              <td className="text-right text-ink font-semibold">{afterVal}</td>
                              <td
                                className={`text-right font-semibold ${
                                  diff > 0 ? 'text-high' : diff < 0 ? 'text-low' : 'text-ink-3'
                                }`}
                              >
                                {diff > 0 ? `+${diff}` : String(diff)}
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>

                  {previewData.changed_count === 0 ? (
                    <div className="flex items-center gap-2 text-xs text-ink-2">
                      <CheckCircle2 className="w-4 h-4 text-low shrink-0" />
                      <span>Không có SKU nào thay đổi mức cảnh báo hoặc NCC khuyến nghị.</span>
                    </div>
                  ) : (
                    <div className="space-y-2">
                      <div className="text-xs font-semibold text-ink">
                        Danh sách SKU thay đổi ({previewData.changed_count} chuỗi)
                      </div>
                      <div className="overflow-x-auto border border-rule rounded-sm">
                        <table className="ledger text-xs table-fixed w-full">
                          <thead>
                            <tr>
                              <th className="w-36">Mã SKU</th>
                              <th className="w-24">Cửa hàng</th>
                              <th className="w-28">Biến động</th>
                              <th>Trước</th>
                              <th>Sau</th>
                            </tr>
                          </thead>
                          <tbody>
                            {previewData.changes.map((ch, idx) => (
                              <tr key={`${ch.sku_code}-${ch.store_code}-${idx}`}>
                                <td className="font-mono font-semibold text-ink break-words">
                                  {ch.sku_code}
                                </td>
                                <td className="font-mono text-ink-2">{ch.store_code}</td>
                                <td>
                                  <Badge
                                    variant={
                                      ch.change_type === 'ADDED'
                                        ? 'high'
                                        : ch.change_type === 'REMOVED'
                                          ? 'low'
                                          : 'warn'
                                    }
                                  >
                                    {ch.change_type === 'ADDED'
                                      ? 'Thêm mới'
                                      : ch.change_type === 'REMOVED'
                                        ? 'Hết cảnh báo'
                                        : 'Đổi mức / NCC'}
                                  </Badge>
                                </td>
                                <td className="text-ink-2 break-words">
                                  {ch.before_type
                                    ? `${ALERT_TYPE_LABELS[ch.before_type] || ch.before_type} (${SEVERITY_LABELS[ch.before_severity || ''] || ch.before_severity || '—'})`
                                    : 'An toàn'}
                                  {ch.before_supplier ? ` · ${ch.before_supplier}` : ''}
                                </td>
                                <td className="text-ink font-medium break-words">
                                  {ch.after_type
                                    ? `${ALERT_TYPE_LABELS[ch.after_type] || ch.after_type} (${SEVERITY_LABELS[ch.after_severity || ''] || ch.after_severity || '—'})`
                                    : 'An toàn'}
                                  {ch.after_supplier ? ` · ${ch.after_supplier}` : ''}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}
                </div>
              ) : null}
            </section>
          )}

          {/* Save & Reason Panel (ADMIN only, always mounted so typing never loses focus/cursor) */}
          {isAdmin && (
            <section className="card p-4 sm:p-5 space-y-4 border-2 border-ink/25">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="card-title">Xác nhận lưu thay đổi cấu hình</h2>
                  <p className="text-xs text-ink-2 mt-0.5">
                    {dirtyKeys.length > 0
                      ? `Đang có ${dirtyKeys.length} thông số thay đổi. Nhập lý do bắt buộc để tạo phiên bản mới.`
                      : 'Chỉnh sửa ít nhất một thông số ở trên để lưu phiên bản cấu hình mới.'}
                  </p>
                </div>
                {dirtyKeys.length > 0 && (
                  <button
                    type="button"
                    onClick={() => {
                      setDrafts({})
                      setPreviewData(null)
                    }}
                    className="btn btn-ghost btn-sm"
                  >
                    Hủy các chỉnh sửa nháp
                  </button>
                )}
              </div>

              <div>
                <div className="flex items-baseline justify-between gap-2 mb-1.5">
                  <label htmlFor="settings-save-reason" className="label mb-0">
                    Lý do thay đổi <span className="text-high">* (bắt buộc)</span>
                  </label>
                  <span
                    data-testid="settings-reason-counter"
                    className={`font-mono text-[11px] tabular-nums ${
                      trimmedSaveReason.length >= minReasonChars ? 'text-low' : 'text-ink-3'
                    }`}
                  >
                    {trimmedSaveReason.length}/{minReasonChars} ký tự tối thiểu
                  </span>
                </div>
                <textarea
                  id="settings-save-reason"
                  rows={3}
                  value={saveReason}
                  onChange={(e) => setSaveReason(e.target.value)}
                  placeholder={`Nhập lý do nghiệp vụ cho thay đổi cấu hình (tối thiểu ${minReasonChars} ký tự)...`}
                  className="field"
                />
              </div>

              <div className="flex flex-wrap items-center justify-end gap-2 pt-2 border-t border-rule">
                {hasDirtyAlerts ? (
                  <>
                    <button
                      type="button"
                      disabled={!canSubmitSave}
                      onClick={() => setConfirmSaveModal({ rescan: false })}
                      className="btn btn-ghost"
                    >
                      <Save className="w-3.5 h-3.5" />
                      <span>Chỉ lưu</span>
                    </button>
                    <button
                      type="button"
                      disabled={!canSubmitSave}
                      onClick={() => setConfirmSaveModal({ rescan: true })}
                      className="btn btn-primary"
                    >
                      <Save className="w-3.5 h-3.5" />
                      <span>Lưu và quét lại</span>
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    disabled={!canSubmitSave}
                    onClick={() => setConfirmSaveModal({ rescan: false })}
                    className="btn btn-primary"
                  >
                    <Save className="w-3.5 h-3.5" />
                    <span>Chỉ lưu</span>
                  </button>
                )}
              </div>
            </section>
          )}

          {/* Read-only System Info Block */}
          {sysInfo && (
            <section className="card overflow-hidden">
              <div className="card-head">
                <h2 className="card-title">Thông tin hệ thống (chỉ xem)</h2>
                <span className="font-mono text-[11px] text-ink-3">
                  Tham số kỹ thuật do quản trị hạ tầng cấu hình
                </span>
              </div>
              <div className="p-4 sm:p-5 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-4 font-mono text-xs">
                <div>
                  <span className="eyebrow block">Ngày nghiệp vụ</span>
                  <div className="mt-1 font-semibold text-ink">
                    {fmtBizDate(sysInfo.business_date)}
                  </div>
                  <div className="text-[11px] text-ink-3">{sysInfo.business_date_mode || '—'}</div>
                </div>
                <div>
                  <span className="eyebrow block">Lần dự báo đang dùng</span>
                  <div className="mt-1 font-semibold text-ink">
                    {sysInfo.active_forecast_run
                      ? `#${sysInfo.active_forecast_run.id} · ${sysInfo.active_forecast_run.model_name || 'LightGBM'}`
                      : '—'}
                  </div>
                  <div className="text-[11px] text-ink-3">
                    {sysInfo.active_forecast_run?.trained_until
                      ? `Huấn luyện đến ${fmtBizDate(sysInfo.active_forecast_run.trained_until)}`
                      : sysInfo.active_forecast_run?.model_version || '—'}
                  </div>
                </div>
                <div>
                  <span className="eyebrow block">Mô hình LLM</span>
                  <div className="mt-1 font-semibold text-ink break-all">{sysInfo.llm_model}</div>
                </div>
                <div>
                  <span className="eyebrow block">Mô hình nhúng</span>
                  <div className="mt-1 font-semibold text-ink break-all">{sysInfo.embed_model}</div>
                </div>
                <div>
                  <span className="eyebrow block">Phiên bản cấu hình</span>
                  <div className="mt-1 font-semibold text-brand">
                    Phiên bản {sysInfo.current_settings_version}
                  </div>
                </div>
              </div>
            </section>
          )}
        </div>
      ) : (
        /* Tab Lịch sử */
        <section className="card overflow-hidden">
          <div className="card-head">
            <div>
              <h2 className="card-title">Lịch sử phiên bản cấu hình</h2>
              <p className="text-xs text-ink-2">
                Mỗi lần lưu hoặc khôi phục mặc định tạo một phiên bản mới kèm người thực hiện, lý do và kết quả quét lại (nếu có).
              </p>
            </div>
          </div>
          {historyLoading ? (
            <div className="p-6 flex items-center gap-2 text-xs font-mono text-ink-2">
              <Spinner size="sm" />
              <span>Đang tải lịch sử cấu hình…</span>
            </div>
          ) : (historyData?.items || []).length === 0 ? (
            <div className="p-8 text-center text-xs text-ink-2">Chưa có lịch sử cấu hình.</div>
          ) : (
            <div className="overflow-x-auto">
              <table className="ledger text-xs table-fixed w-full">
                <thead>
                  <tr>
                    <th className="w-20">Phiên bản</th>
                    <th className="w-40">Người sửa</th>
                    <th className="w-36">Thời gian</th>
                    <th>Thay đổi (Cũ → Mới)</th>
                    <th className="w-48">Lý do</th>
                    <th className="w-36">Kết quả quét</th>
                  </tr>
                </thead>
                <tbody>
                  {(historyData?.items || []).map((ver) => (
                    <tr key={ver.version}>
                      <td className="font-mono font-bold text-brand whitespace-nowrap">
                        v{ver.version}
                      </td>
                      <td className="break-words">
                        <div className="font-semibold text-ink">
                          {ver.changed_by_name || 'Hệ thống'}
                        </div>
                        {ver.changed_by_email && (
                          <div className="font-mono text-[11px] text-ink-3 break-all">
                            {ver.changed_by_email}
                          </div>
                        )}
                      </td>
                      <td className="font-mono text-[11px] text-ink-2 whitespace-nowrap">
                        {fmtAuditTime(ver.created_at)}
                      </td>
                      <td className="break-words">
                        {ver.changes.length === 0 ? (
                          <span className="text-ink-3 italic">Khởi tạo mặc định</span>
                        ) : (
                          <ul className="space-y-1">
                            {ver.changes.map((ch, idx) => {
                              const spec = itemsByKey[ch.key]
                              const vtype = spec?.value_type || 'string'
                              return (
                                <li key={`${ver.version}-${ch.key}-${idx}`} className="leading-snug">
                                  <span className="font-semibold text-ink">
                                    {spec?.label_vi || ch.key}:
                                  </span>{' '}
                                  <span className="font-mono text-ink-3">
                                    {formatSettingValue(ch.old, vtype, ch.key)}
                                  </span>{' '}
                                  →{' '}
                                  <span className="font-mono font-semibold text-brand">
                                    {formatSettingValue(ch.new, vtype, ch.key)}
                                  </span>
                                </li>
                              )
                            })}
                          </ul>
                        )}
                      </td>
                      <td className="text-ink-2 break-words">{ver.reason || '—'}</td>
                      <td className="font-mono text-[11px] text-ink-2 break-words">
                        {ver.rescan_result?.before && ver.rescan_result?.after ? (
                          <span>
                            Tổng: {ver.rescan_result.before.TOTAL} →{' '}
                            <strong className="text-ink">{ver.rescan_result.after.TOTAL}</strong>
                          </span>
                        ) : (
                          <span className="text-ink-3">Không quét lại</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {/* Modal xác nhận Lưu */}
      <Modal
        isOpen={Boolean(confirmSaveModal)}
        onClose={() => {
          if (!updateMutation.isPending) setConfirmSaveModal(null)
        }}
        title={
          confirmSaveModal?.rescan
            ? 'Xác nhận lưu cấu hình và quét lại cảnh báo'
            : 'Xác nhận chỉ lưu cấu hình'
        }
        maxWidthClass="max-w-xl"
      >
        {confirmSaveModal && (
          <div className="space-y-4">
            <div className="text-xs text-ink-2 leading-relaxed">
              {confirmSaveModal.rescan ? (
                <span>
                  Hệ thống sẽ lưu các thay đổi dưới đây thành phiên bản mới và{' '}
                  <strong className="text-ink">quét lại toàn bộ cảnh báo tồn kho</strong> ngay lập tức.
                </span>
              ) : (
                <span>
                  Hệ thống sẽ lưu các thay đổi dưới đây thành phiên bản mới mà{' '}
                  <strong className="text-ink">chưa quét lại cảnh báo</strong>.
                  {hasDirtyAlerts
                    ? ' Dashboard sẽ hiển thị dải thông báo cảnh báo đang tính theo cấu hình cũ.'
                    : ''}
                </span>
              )}
            </div>

            <div className="border border-rule rounded-sm bg-sunk/40 p-3 space-y-1.5 text-xs">
              {dirtyKeys.map((k) => {
                const spec = itemsByKey[k]
                if (!spec) return null
                return (
                  <div key={k} className="flex flex-wrap items-baseline justify-between gap-2">
                    <span className="font-semibold text-ink">{spec.label_vi}</span>
                    <span className="font-mono">
                      <span className="text-ink-3">
                        {formatSettingValue(spec.value, spec.value_type, k)}
                      </span>{' '}
                      →{' '}
                      <strong className="text-brand">
                        {formatSettingValue(dirtyChanges[k], spec.value_type, k)}
                      </strong>
                    </span>
                  </div>
                )
              })}
            </div>

            <div className="text-xs">
              <span className="font-semibold text-ink">Lý do: </span>
              <span className="text-ink-2">{trimmedSaveReason}</span>
            </div>

            <div className="flex items-center justify-end gap-2 pt-3 border-t border-rule">
              <button
                type="button"
                disabled={updateMutation.isPending}
                onClick={() => setConfirmSaveModal(null)}
                className="btn btn-ghost"
              >
                Hủy bỏ
              </button>
              <button
                type="button"
                disabled={updateMutation.isPending}
                onClick={() =>
                  updateMutation.mutate({
                    changes: dirtyChanges,
                    reason: trimmedSaveReason,
                    rescan: confirmSaveModal.rescan,
                  })
                }
                className="btn btn-primary"
              >
                {updateMutation.isPending && <Spinner size="sm" />}
                <span>
                  {confirmSaveModal.rescan ? 'Xác nhận lưu & quét lại' : 'Xác nhận chỉ lưu'}
                </span>
              </button>
            </div>
          </div>
        )}
      </Modal>

      {/* Modal Khôi phục mặc định (từng thông số hoặc tất cả) */}
      <Modal
        isOpen={Boolean(resetModal)}
        onClose={() => {
          if (!resetMutation.isPending) setResetModal(null)
        }}
        title={resetModal?.title || 'Khôi phục mặc định'}
        maxWidthClass="max-w-lg"
      >
        {resetModal && (
          <div className="space-y-4">
            <p className="text-xs text-ink-2 leading-relaxed">
              {resetModal.keys === 'ALL'
                ? 'Toàn bộ 18 thông số nghiệp vụ sẽ được đưa về giá trị mặc định ban đầu và tạo một phiên bản cấu hình mới.'
                : 'Thông số này sẽ được đưa về giá trị mặc định ban đầu và tạo một phiên bản cấu hình mới.'}
            </p>

            <div>
              <div className="flex items-baseline justify-between gap-2 mb-1.5">
                <label htmlFor="settings-reset-reason" className="label mb-0">
                  Lý do khôi phục <span className="text-high">* (bắt buộc)</span>
                </label>
                <span
                  className={`font-mono text-[11px] tabular-nums ${
                    trimmedResetReason.length >= minReasonChars ? 'text-low' : 'text-ink-3'
                  }`}
                >
                  {trimmedResetReason.length}/{minReasonChars} ký tự tối thiểu
                </span>
              </div>
              <textarea
                id="settings-reset-reason"
                rows={3}
                value={resetReason}
                onChange={(e) => setResetReason(e.target.value)}
                placeholder={`Nhập lý do khôi phục mặc định (tối thiểu ${minReasonChars} ký tự)...`}
                className="field"
              />
            </div>

            <div className="flex flex-wrap items-center justify-end gap-2 pt-3 border-t border-rule">
              <button
                type="button"
                disabled={resetMutation.isPending}
                onClick={() => setResetModal(null)}
                className="btn btn-ghost"
              >
                Hủy bỏ
              </button>
              <button
                type="button"
                disabled={!canConfirmReset}
                onClick={() =>
                  resetMutation.mutate({
                    keys: resetModal.keys,
                    reason: trimmedResetReason,
                    rescan: false,
                  })
                }
                className="btn btn-ghost"
              >
                Chỉ khôi phục
              </button>
              {resetModal.affectsAlerts && (
                <button
                  type="button"
                  disabled={!canConfirmReset}
                  onClick={() =>
                    resetMutation.mutate({
                      keys: resetModal.keys,
                      reason: trimmedResetReason,
                      rescan: true,
                    })
                  }
                  className="btn btn-primary"
                >
                  {resetMutation.isPending && <Spinner size="sm" />}
                  <span>Khôi phục &amp; quét lại</span>
                </button>
              )}
            </div>
          </div>
        )}
      </Modal>
    </div>
  )
}

export default Settings
