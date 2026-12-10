import React, { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  Clock,
  Download,
  FileSpreadsheet,
  Upload,
  X,
} from 'lucide-react'
import {
  downloadTemplate,
  getLatestForecastRun,
  uploadImport,
  type ForecastLatestRun,
  type ImportResult,
  type ImportRowError,
  type ImportType,
} from '../api/imports'
import Badge from '../components/Badge'
import PageHeader from '../components/PageHeader'
import Spinner from '../components/Spinner'
import { fmtAuditTime, fmtBizDate, fmtNumber, getComplianceCheckMeta } from '../components/format'

const MAX_FILE_BYTES = 10 * 1024 * 1024 // Backend MAX_CSV_BYTES = 10MB
const POLL_INTERVAL_MS = 5000
const POLL_TIMEOUT_MS = 300000

const IMPORT_OPTIONS: {
  value: ImportType
  label: string
  orderBadge: string
  hint: string
}[] = [
    {
      value: 'products',
      label: 'Danh mục sản phẩm (products)',
      orderBadge: 'Bước nạp #1 · Dữ liệu gốc',
      hint: 'Cột bắt buộc: sku_code, name, category (FOODS | HOUSEHOLD | HOBBIES). Tùy chọn: unit.',
    },
    {
      value: 'locations',
      label: 'Kho / Cửa hàng (locations)',
      orderBadge: 'Bước nạp #2 · Dữ liệu gốc',
      hint: 'Cột bắt buộc: code (mã kho không khoảng trắng), name. Tùy chọn: region.',
    },
    {
      value: 'suppliers',
      label: 'Nhà cung cấp (suppliers)',
      orderBadge: 'Bước nạp #3 · Dữ liệu gốc',
      hint: 'Cột bắt buộc: supplier_code, name, lead_time_days (nguyên > 0), moq (nguyên > 0).',
    },
    {
      value: 'quotes',
      label: 'Báo giá nhà cung cấp (quotes)',
      orderBadge: 'Bước nạp #4 · Cần SKU & NCC trước',
      hint: 'Cột bắt buộc: supplier_code, item_id, store_id, unit_cost (> 0), month (YYYY-MM).',
    },
    {
      value: 'inventory',
      label: 'Tồn kho thực tế (inventory)',
      orderBadge: 'Bước nạp #5 · Cần SKU & Kho trước',
      hint: 'Cột bắt buộc: item_id, store_id, on_hand (nguyên ≥ 0), on_order (nguyên ≥ 0).',
    },
    {
      value: 'sales',
      label: 'Lịch sử bán hàng (sales)',
      orderBadge: 'Bước nạp #6 · Tự xét chạy dự báo',
      hint: 'Cột bắt buộc: item_id, store_id, date (YYYY-MM-DD), qty_sold (nguyên ≥ 0). Tùy chọn: sell_price (> 0).',
    },
  ]

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${fmtNumber(bytes / 1024, 1)} KB`
  return `${fmtNumber(bytes / (1024 * 1024), 2)} MB`
}

async function extractSalesDateRange(file: File): Promise<{ min: string; max: string } | null> {
  const text = await file.text()
  const lines = text.replace(/^\uFEFF/, '').split(/\r?\n/).filter((l) => l.trim() !== '')
  if (lines.length < 2) return null
  const headers = lines[0].split(',').map((h) => h.trim())
  const dateIdx = headers.indexOf('date')
  if (dateIdx === -1) return null

  let min = ''
  let max = ''
  for (let i = 1; i < lines.length; i++) {
    const val = (lines[i].split(',')[dateIdx] ?? '').trim()
    if (/^\d{4}-\d{2}-\d{2}$/.test(val)) {
      if (!min || val < min) min = val
      if (!max || val > max) max = val
    }
  }
  return min && max ? { min, max } : null
}

type ForecastPollState =
  | { status: 'idle' }
  | { status: 'running'; mode: 'retrain' | 'supplement'; supplementCount?: number }
  | { status: 'done'; run: NonNullable<ForecastLatestRun['run']>; mode: 'retrain' | 'supplement'; supplementCount?: number }
  | { status: 'skipped'; reason: string }
  | { status: 'error'; message: string }
  | { status: 'timeout' }

export const ImportData: React.FC = () => {
  const queryClient = useQueryClient()
  const [importType, setImportType] = useState<ImportType>('sales')
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const [isDragging, setIsDragging] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [downloadingTpl, setDownloadingTpl] = useState(false)

  const [result, setResult] = useState<ImportResult | null>(null)
  const [rejectedErrors, setRejectedErrors] = useState<ImportRowError[] | null>(null)
  const [rejectedMessage, setRejectedMessage] = useState<string | null>(null)
  const [salesDateRange, setSalesDateRange] = useState<{ min: string; max: string } | null>(null)

  const [forecastState, setForecastState] = useState<ForecastPollState>({ status: 'idle' })
  const pollTimerRef = useRef<number | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const stopPolling = () => {
    if (pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current)
      pollTimerRef.current = null
    }
  }

  useEffect(() => {
    return () => stopPolling()
  }, [])

  const selectedMeta = IMPORT_OPTIONS.find((o) => o.value === importType)!

  const handleSelectFile = (file: File | null) => {
    if (!file) return
    if (!file.name.toLowerCase().endsWith('.csv')) {
      toast.error('Chỉ chấp nhận file định dạng .csv')
      return
    }
    if (file.size === 0) {
      toast.error('File CSV không được rỗng')
      return
    }
    if (file.size > MAX_FILE_BYTES) {
      toast.error(`Kích thước file (${formatBytes(file.size)}) vượt quá giới hạn 10MB`)
      return
    }
    setSelectedFile(file)
    setResult(null)
    setRejectedErrors(null)
    setRejectedMessage(null)
    setSalesDateRange(null)
  }

  const handleDownloadTemplate = async () => {
    setDownloadingTpl(true)
    try {
      const res = await downloadTemplate(importType)
      const blob = new Blob([res.data], { type: 'text/csv;charset=utf-8;' })
      const url = window.URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `template_${importType}.csv`
      document.body.appendChild(a)
      a.click()
      a.remove()
      window.URL.revokeObjectURL(url)
    } catch {
      toast.error('Không thể tải file mẫu. Vui lòng thử lại.')
    } finally {
      setDownloadingTpl(false)
    }
  }

  const startForecastPolling = (
    baselineRunId: number | null,
    startedAtMs: number,
    mode: 'retrain' | 'supplement',
    supplementCount = 0
  ) => {
    stopPolling()
    setForecastState({ status: 'running', mode, supplementCount })

    const checkOnce = async () => {
      if (Date.now() - startedAtMs >= POLL_TIMEOUT_MS) {
        stopPolling()
        setForecastState({ status: 'timeout' })
        return
      }
      try {
        const res = await getLatestForecastRun()
        const { run, latest_event } = res.data

        if (mode === 'retrain' && run && (baselineRunId === null || run.id > baselineRunId)) {
          stopPolling()
          setForecastState({ status: 'done', run, mode: 'retrain' })
          queryClient.invalidateQueries({ queryKey: ['business-date'] })
          queryClient.invalidateQueries({ queryKey: ['series-state'] })
          queryClient.invalidateQueries({ queryKey: ['alerts'] })
          return
        }

        if (latest_event) {
          const evTime = new Date(latest_event.created_at).getTime()
          if (evTime >= startedAtMs - 5000) {
            if (mode === 'supplement' && latest_event.action === 'FORECAST_SUPPLEMENT' && run) {
              stopPolling()
              setForecastState({ status: 'done', run, mode: 'supplement', supplementCount })
              queryClient.invalidateQueries({ queryKey: ['series-state'] })
              queryClient.invalidateQueries({ queryKey: ['alerts'] })
              return
            }
            if (latest_event.action === 'FORECAST_SKIP') {
              stopPolling()
              const reason = String(
                latest_event.after_data?.reason || 'Phiên dự báo cho ngày mới nhất đã tồn tại.'
              )
              setForecastState({ status: 'skipped', reason })
              return
            }
            if (
              latest_event.action === 'FORECAST_RETRAIN_TIMEOUT' ||
              latest_event.action === 'FORECAST_RETRAIN_FAILED' ||
              latest_event.action === 'FORECAST_RETRAIN_ERROR' ||
              latest_event.action === 'FORECAST_SUPPLEMENT_ERROR'
            ) {
              stopPolling()
              const detail =
                latest_event.action === 'FORECAST_RETRAIN_TIMEOUT'
                  ? 'Tiến trình dự báo vượt quá giới hạn 300 giây.'
                  : String(
                    latest_event.after_data?.error ||
                    latest_event.after_data?.stderr_tail ||
                    'Tiến trình dự báo gặp lỗi.'
                  )
              setForecastState({ status: 'error', message: detail })
              return
            }
          }
        }
      } catch {
        // Bỏ qua lỗi mạng tạm thời trong lúc poll
      }
    }

    pollTimerRef.current = window.setInterval(checkOnce, POLL_INTERVAL_MS)
  }

  const handleUpload = async () => {
    if (!selectedFile) return
    setUploading(true)
    setResult(null)
    setRejectedErrors(null)
    setRejectedMessage(null)
    stopPolling()
    setForecastState({ status: 'idle' })

    let baselineRunId: number | null = null
    if (importType === 'sales' || importType === 'inventory') {
      try {
        const prev = await getLatestForecastRun()
        baselineRunId = prev.data.run?.id ?? null
      } catch {
        baselineRunId = null
      }
    }
    const startedAtMs = Date.now()

    try {
      if (importType === 'sales') {
        setSalesDateRange(await extractSalesDateRange(selectedFile))
      }
      const res = await uploadImport(importType, selectedFile)
      const data = res.data
      setResult(data)
      queryClient.invalidateQueries({ queryKey: ['series-state'] })
      if (data.status === 'SUCCESS') {
        toast.success(`Đã nạp thành công ${data.rows_inserted + data.rows_updated} dòng`)
      } else if (data.status === 'PARTIAL') {
        toast.success(
          `Đã nạp ${data.rows_inserted + data.rows_updated} dòng, bỏ qua ${data.rows_skipped} dòng`
        )
      } else {
        toast.error('Không có dòng nào được nạp vào hệ thống')
      }

      if (importType === 'sales' || importType === 'inventory') {
        if (data.forecast_status === 'RETRAIN_SCHEDULED') {
          startForecastPolling(baselineRunId, startedAtMs, 'retrain')
        } else if (data.forecast_status === 'SUPPLEMENT_SCHEDULED') {
          startForecastPolling(
            baselineRunId,
            startedAtMs,
            'supplement',
            data.forecast_supplement_count ?? 1
          )
        } else if (importType === 'sales' && data.forecast_status === 'SKIPPED') {
          setForecastState({
            status: 'skipped',
            reason: data.forecast_reason || 'Chưa đủ điều kiện chạy dự báo.',
          })
        }
      }
    } catch (err: any) {
      const status = err?.response?.status
      const detail = err?.response?.data?.detail
      if (status === 403) {
        toast.error('Không có quyền thực hiện thao tác nạp dữ liệu')
      } else if (status === 422 || status === 400) {
        if (detail && typeof detail === 'object' && Array.isArray(detail.errors)) {
          setRejectedMessage(detail.message || 'Dữ liệu không hợp lệ')
          setRejectedErrors(detail.errors)
          toast.error(detail.message || 'File có lỗi kiểm tra dữ liệu')
        } else {
          const msg = typeof detail === 'string' ? detail : 'Dữ liệu file không hợp lệ'
          setRejectedMessage(msg)
          toast.error(msg)
        }
      } else if (status !== 401) {
        toast.error('Lỗi kết nối mạng hoặc máy chủ. Vui lòng thử lại.')
      }
    } finally {
      setUploading(false)
    }
  }

  const activeErrors = rejectedErrors ?? result?.errors ?? []

  const handleDownloadErrorsCsv = () => {
    if (activeErrors.length === 0) return
    const escapeCell = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`
    const header = ['row', 'column', 'value', 'message', 'hint'].join(',')
    const rows = activeErrors.map((e) =>
      [e.row, e.column, e.value, e.message, e.hint ?? ''].map(escapeCell).join(',')
    )
    const blob = new Blob(['\uFEFF' + [header, ...rows].join('\n')], {
      type: 'text/csv;charset=utf-8;',
    })
    const url = window.URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `import_errors_${importType}.csv`
    document.body.appendChild(a)
    a.click()
    a.remove()
    window.URL.revokeObjectURL(url)
  }

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Quản trị dữ liệu nguồn & Huấn luyện lại LightGBM · Chỉ ADMIN"
        title="Nạp dữ liệu CSV và Cập nhật dự báo"
        description="Kiểm tra ràng buộc toàn vẹn từng dòng trước khi ghi vào sổ cái PostgreSQL. Sau khi nạp tồn kho hoặc lịch sử bán hàng, hệ thống tự kiểm tra điều kiện huấn luyện lại hoặc dự báo bổ sung cho chuỗi mới."
      />

      {/* Step 01: Choose Data Type */}
      <section className="card p-5 sm:p-6">
        <div className="flex flex-col sm:flex-row gap-4 sm:gap-6 items-start">
          <div className="font-display text-3xl sm:text-4xl font-bold text-brand tabular-nums leading-none shrink-0 pt-0.5">
            01
          </div>
          <div className="flex-1 space-y-4 min-w-0 w-full">
            <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-3 pb-3 border-b border-rule">
              <div>
                <span className="eyebrow">Bước 1 · Phân loại bảng đích</span>
                <h2 className="font-display text-lg font-semibold text-ink">
                  Chọn loại dữ liệu cần nạp
                </h2>
                <p className="text-xs text-ink-2 mt-0.5">
                  Thứ tự khuyến nghị:{' '}
                  <span className="font-mono font-semibold text-ink">
                    products → locations → suppliers
                  </span>{' '}
                  trước, tiếp theo{' '}
                  <span className="font-mono font-semibold text-ink">quotes → inventory</span>, cuối cùng là{' '}
                  <span className="font-mono font-semibold text-brand">sales</span>.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-3 self-start lg:self-auto shrink-0">
                <span className="text-xs text-ink-2">
                  Đang chọn: <strong className="font-semibold text-ink">{selectedMeta.label}</strong>
                </span>
                <button
                  type="button"
                  onClick={handleDownloadTemplate}
                  disabled={downloadingTpl}
                  className="btn btn-ghost"
                >
                  {downloadingTpl ? <Spinner size="sm" /> : <Download className="w-3.5 h-3.5" />}
                  <span>Tải file mẫu ({importType}.csv)</span>
                </button>
              </div>
            </div>

            <div
              className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-3"
              role="radiogroup"
              aria-label="Chọn loại dữ liệu CSV"
            >
              {IMPORT_OPTIONS.map((opt) => {
                const active = importType === opt.value
                return (
                  <button
                    key={opt.value}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    onClick={() => {
                      setImportType(opt.value)
                      setResult(null)
                      setRejectedErrors(null)
                      setRejectedMessage(null)
                    }}
                    className={`p-3.5 rounded-sm border text-left transition-all flex flex-col justify-between gap-2 ${active
                      ? 'border-2 border-brand bg-brand-soft/45 shadow-stamp'
                      : 'border-rule bg-paper/60 hover:bg-sunk/70 hover:border-ink/40'
                      }`}
                  >
                    <div>
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[10px] uppercase tracking-wider text-ink-3">
                          {opt.orderBadge}
                        </span>
                        <span
                          className={`w-3.5 h-3.5 rounded-full border flex items-center justify-center ${active ? 'border-brand bg-brand' : 'border-ink-3 bg-card'
                            }`}
                        >
                          {active && <span className="w-1.5 h-1.5 rounded-full bg-card" />}
                        </span>
                      </div>
                      <div className="font-display text-sm font-semibold text-ink mt-1">
                        {opt.label}
                      </div>
                    </div>
                    <div className="text-[11px] text-ink-2 leading-relaxed">{opt.hint}</div>
                  </button>
                )
              })}
            </div>
          </div>
        </div>
      </section>

      {/* Step 02: Upload CSV File */}
      <section className="card p-5 sm:p-6">
        <div className="flex flex-col sm:flex-row gap-4 sm:gap-6 items-start">
          <div className="font-display text-3xl sm:text-4xl font-bold text-brand tabular-nums leading-none shrink-0 pt-0.5">
            02
          </div>
          <div className="flex-1 space-y-4 min-w-0 w-full">
            <div className="pb-3 border-b border-rule">
              <span className="eyebrow">Bước 2 · Tệp nguồn CSV (UTF-8, tối đa 10MB)</span>
              <h2 className="font-display text-lg font-semibold text-ink">
                Kéo thả hoặc chọn file dữ liệu
              </h2>
            </div>

            <div
              onDragOver={(e) => {
                e.preventDefault()
                setIsDragging(true)
              }}
              onDragLeave={() => setIsDragging(false)}
              onDrop={(e) => {
                e.preventDefault()
                setIsDragging(false)
                handleSelectFile(e.dataTransfer.files?.[0] ?? null)
              }}
              onClick={() => fileInputRef.current?.click()}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault()
                  fileInputRef.current?.click()
                }
              }}
              role="button"
              tabIndex={0}
              aria-label="Kéo thả file CSV vào đây hoặc bấm để chọn file"
              className={`border-2 border-dashed rounded-sm p-7 text-center cursor-pointer transition-colors ${isDragging
                ? 'border-brand bg-brand-soft/50'
                : 'border-rule hover:border-brand/60 bg-paper/50 hover:bg-sunk/40'
                }`}
            >
              <input
                ref={fileInputRef}
                type="file"
                accept=".csv,text/csv"
                className="hidden"
                onChange={(e) => {
                  handleSelectFile(e.target.files?.[0] ?? null)
                  e.target.value = ''
                }}
              />
              <Upload className="w-7 h-7 text-brand mx-auto mb-2" />
              <p className="text-sm font-semibold text-ink">
                {isDragging
                  ? 'Thả file CSV vào đây để nạp…'
                  : 'Kéo thả file CSV vào đây hoặc bấm để chọn file từ máy'}
              </p>
              <p className="text-xs text-ink-3 font-mono mt-1">
                Chỉ nhận định dạng .csv (UTF-8) · Dung lượng tối đa 10 MB
              </p>
            </div>

            {selectedFile && (
              <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 rounded-sm border border-brand/40 bg-brand-soft/35">
                <div className="flex items-center gap-2.5 min-w-0">
                  <FileSpreadsheet className="w-4 h-4 text-brand shrink-0" />
                  <span className="text-xs font-mono font-bold text-ink truncate">
                    {selectedFile.name}
                  </span>
                  <span className="text-xs font-mono text-ink-2 tabular-nums shrink-0">
                    ({formatBytes(selectedFile.size)})
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setSelectedFile(null)
                    setResult(null)
                    setRejectedErrors(null)
                    setRejectedMessage(null)
                  }}
                  disabled={uploading}
                  className="btn btn-ghost btn-sm text-high hover:border-high/50"
                >
                  <X className="w-3.5 h-3.5" />
                  <span>Bỏ chọn</span>
                </button>
              </div>
            )}

            <div className="flex justify-end">
              <button
                type="button"
                onClick={handleUpload}
                disabled={!selectedFile || uploading}
                className="btn btn-primary"
              >
                {uploading ? (
                  <Spinner size="sm" className="border-card/30 border-t-card" />
                ) : (
                  <Upload className="w-3.5 h-3.5" />
                )}
                <span>{uploading ? 'Đang tải lên và kiểm tra…' : 'Tải lên và kiểm tra'}</span>
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* Step 03: Result & Error Ledger */}
      <section className="card p-5 sm:p-6">
        <div className="flex flex-col sm:flex-row gap-4 sm:gap-6 items-start">
          <div className="font-display text-3xl sm:text-4xl font-bold text-brand tabular-nums leading-none shrink-0 pt-0.5">
            03
          </div>
          <div className="flex-1 space-y-4 min-w-0 w-full">
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 border-b border-rule">
              <div>
                <span className="eyebrow">Bước 3 · Biên bản đối soát dữ liệu</span>
                <h2 className="font-display text-lg font-semibold text-ink">
                  Kết quả kiểm tra &amp; Ghi sổ cái
                </h2>
              </div>
              {activeErrors.length > 0 && (
                <button
                  type="button"
                  onClick={handleDownloadErrorsCsv}
                  className="btn btn-ghost btn-sm self-start sm:self-auto"
                >
                  <Download className="w-3.5 h-3.5" />
                  <span>Tải danh sách lỗi (CSV)</span>
                </button>
              )}
            </div>

            {!result && !rejectedMessage ? (
              <div className="p-6 text-center border border-dashed border-rule rounded-sm bg-sunk/30 text-xs text-ink-2">
                Biên bản kết quả nạp dữ liệu (số dòng thêm mới, cập nhật, bỏ qua và bảng chi tiết lỗi theo dòng) sẽ hiển thị tại đây sau khi bấm &ldquo;Tải lên và kiểm tra&rdquo;.
              </div>
            ) : (
              <div className="space-y-4">
                {rejectedMessage && (
                  <div
                    role="alert"
                    className="p-4 rounded-sm border-2 border-high bg-high-soft/75 text-ink flex items-start gap-3"
                  >
                    <AlertTriangle className="w-5 h-5 text-high shrink-0 mt-0.5" />
                    <div className="space-y-1 text-xs">
                      <div className="font-display text-sm font-semibold text-high">
                        {rejectedMessage}
                      </div>
                      <p className="text-ink-2">
                        File bị từ chối toàn bộ (<strong className="font-mono text-ink">0 dòng</strong> được nạp vào cơ sở dữ liệu). Vui lòng sửa các dòng lỗi trong bảng bên dưới và tải lên lại.
                      </p>
                    </div>
                  </div>
                )}

                {result && (
                  <div className="space-y-3">
                    <div
                      className={`p-4 rounded-sm border text-xs flex items-start gap-3 ${result.status === 'SUCCESS'
                        ? 'border-low bg-low-soft/70 text-ink'
                        : result.status === 'PARTIAL'
                          ? 'border-med bg-med-soft/70 text-ink'
                          : 'border-high bg-high-soft/70 text-ink'
                        }`}
                    >
                      <CheckCircle2
                        className={`w-5 h-5 shrink-0 mt-0.5 ${result.status === 'SUCCESS'
                          ? 'text-low'
                          : result.status === 'PARTIAL'
                            ? 'text-med'
                            : 'text-high'
                          }`}
                      />
                      <div className="space-y-1">
                        <div className="font-display text-sm font-semibold">
                          {result.status === 'SUCCESS'
                            ? 'Nạp dữ liệu thành công toàn bộ (SUCCESS)'
                            : result.status === 'PARTIAL'
                              ? 'Nạp dữ liệu một phần (PARTIAL — các dòng lỗi đã bị bỏ qua)'
                              : 'Nạp dữ liệu thất bại (FAILED — 0 dòng được nạp)'}
                        </div>
                        {salesDateRange && (
                          <div className="font-mono tabular-nums text-ink-2">
                            Khoảng ngày dữ liệu bán hàng: <strong>{fmtBizDate(salesDateRange.min)}</strong> →{' '}
                            <strong>{fmtBizDate(salesDateRange.max)}</strong>
                          </div>
                        )}
                      </div>
                    </div>

                    {/* 5 Metric cells */}
                    <div className="grid grid-cols-2 sm:grid-cols-5 border border-rule rounded-sm bg-sunk/50 divide-y sm:divide-y-0 sm:divide-x divide-rule font-mono tabular-nums">
                      <div className="p-3">
                        <span className="eyebrow block">Tổng dòng</span>
                        <span className="text-base font-bold text-ink">{result.rows_total}</span>
                      </div>
                      <div className="p-3">
                        <span className="eyebrow block">Thêm mới</span>
                        <span className="text-base font-bold text-low">{result.rows_inserted}</span>
                      </div>
                      <div className="p-3">
                        <span className="eyebrow block">Cập nhật</span>
                        <span className="text-base font-bold text-brand">{result.rows_updated}</span>
                      </div>
                      <div className="p-3">
                        <span className="eyebrow block">Bỏ qua</span>
                        <span className="text-base font-bold text-high">{result.rows_skipped}</span>
                      </div>
                      <div className="p-3 col-span-2 sm:col-span-1">
                        <span className="eyebrow block">Thời gian</span>
                        <span className="text-base font-bold text-ink">{result.duration_ms} ms</span>
                      </div>
                    </div>

                    {/* Trạng thái dự báo ngay trong kết quả import (SPM1 F1) */}
                    {result.status !== 'FAILED' && result.forecast_status && (importType === 'sales' || result.forecast_status !== 'SKIPPED') && (
                      <div
                        className={`px-3.5 py-2.5 rounded-sm border text-xs flex items-center gap-2 ${
                          result.forecast_status === 'SKIPPED'
                            ? 'border-rule bg-sunk/60 text-ink-2'
                            : 'border-brand/40 bg-brand-soft/45 text-brand font-medium'
                        }`}
                      >
                        <Clock className="w-4 h-4 shrink-0" />
                        <span>
                          {result.forecast_status === 'RETRAIN_SCHEDULED'
                            ? 'Đã xếp lịch huấn luyện lại'
                            : result.forecast_status === 'SUPPLEMENT_SCHEDULED'
                              ? `Đã xếp lịch dự báo bổ sung cho ${result.forecast_supplement_count ?? 1} chuỗi`
                              : `Chưa chạy dự báo: ${result.forecast_reason || 'chưa đủ điều kiện'}`}
                        </span>
                      </div>
                    )}

                    {/* Chính sách tồn kho vừa tạo theo trung vị sau import inventory (SPM1 F1) */}
                    {result.status !== 'FAILED' &&
                      Array.isArray(result.created_policies) &&
                      result.created_policies.length > 0 && (
                        <div className="space-y-2 pt-2">
                          <div className="flex flex-wrap items-baseline justify-between gap-2">
                            <h3 className="font-display text-sm font-semibold text-brand">
                              Chính sách tồn kho mặc định vừa khởi tạo
                            </h3>
                            <span className="font-mono text-xs text-ink-3 tabular-nums">
                              {result.created_policies.length} chính sách
                            </span>
                          </div>
                          <div className="border border-brand/35 rounded-sm overflow-hidden">
                            <table className="ledger text-xs table-fixed w-full">
                              <thead>
                                <tr>
                                  <th className="w-36">Mã SKU</th>
                                  <th className="w-24">Cửa hàng</th>
                                  <th className="w-20 text-right">An toàn</th>
                                  <th className="w-20 text-right">Phủ hàng</th>
                                  <th className="w-20 text-right">Tối đa</th>
                                  <th className="w-20 text-right">Giao hàng</th>
                                  <th>Nguồn trung vị</th>
                                </tr>
                              </thead>
                              <tbody>
                                {result.created_policies.map((p, idx) => (
                                  <tr key={idx}>
                                    <td className="font-mono font-semibold text-ink break-words">{p.sku_code}</td>
                                    <td className="font-mono text-ink-2">{p.store_code}</td>
                                    <td className="font-mono tabular-nums text-right">{p.safety_days} ng</td>
                                    <td className="font-mono tabular-nums text-right">{p.target_cover_days} ng</td>
                                    <td className="font-mono tabular-nums text-right">{p.max_stock_days} ng</td>
                                    <td className="font-mono tabular-nums text-right">{p.lead_time_days} ng</td>
                                    <td className="text-ink-2 break-words">{p.median_source}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        </div>
                      )}

                    {/* Cảnh báo không chặn nhập cho mọi loại file (NCC, báo giá, tồn kho, lịch sử bán) */}
                    {result.status !== 'FAILED' &&
                      Array.isArray(result.warnings) &&
                      result.warnings.length > 0 && (
                        <div className="space-y-2 pt-2">
                          <div className="flex flex-wrap items-baseline justify-between gap-2">
                            <h3 className="font-display text-sm font-semibold text-med">
                              {importType === 'suppliers' || importType === 'quotes'
                                ? 'Cảnh báo ghi đè & so với hợp đồng (không chặn nhập)'
                                : 'Cảnh báo khi nạp dữ liệu (không chặn nhập)'}
                            </h3>
                            <span className="font-mono text-xs text-ink-3 tabular-nums">
                              {result.warnings.length} cảnh báo
                            </span>
                          </div>
                          <div className="border border-med/40 rounded-sm overflow-hidden">
                            <table className="ledger text-xs table-fixed w-full">
                              <thead>
                                <tr>
                                  <th className="w-16">Dòng</th>
                                  <th className="w-40">Đối tượng / Ngày</th>
                                  <th className="w-44">Loại cảnh báo</th>
                                  <th>Chi tiết</th>
                                </tr>
                              </thead>
                              <tbody>
                                {result.warnings.map((w, idx) => {
                                  const meta = getComplianceCheckMeta(w.code)
                                  const entityLabel = [
                                    w.supplier_code,
                                    w.sku_code,
                                    w.store_code,
                                    w.date ? fmtBizDate(w.date) : undefined,
                                  ]
                                    .filter(Boolean)
                                    .join(' · ')
                                  return (
                                    <tr key={idx}>
                                      <td className="font-mono tabular-nums font-semibold text-ink whitespace-nowrap">
                                        {w.row > 0 ? `#${w.row}` : '—'}
                                      </td>
                                      <td className="font-mono text-ink break-words">
                                        {entityLabel || '—'}
                                      </td>
                                      <td>
                                        <Badge variant={meta.variant} title={w.code}>
                                          {meta.label}
                                        </Badge>
                                      </td>
                                      <td className="text-ink-2 break-words">{w.message_vi}</td>
                                    </tr>
                                  )
                                })}
                              </tbody>
                            </table>
                          </div>
                        </div>
                      )}
                  </div>
                )}

                {activeErrors.length > 0 && (
                  <div className="space-y-2">
                    <div className="border border-rule rounded-sm">
                      <table className="ledger text-xs table-fixed w-full">
                        <thead>
                          <tr>
                            <th className="w-16">Dòng</th>
                            <th className="w-32 sm:w-36">Cột dữ liệu</th>
                            <th>Lý do từ chối &amp; Gợi ý sửa</th>
                          </tr>
                        </thead>
                        <tbody>
                          {activeErrors.slice(0, 50).map((err, idx) => (
                            <tr key={idx}>
                              <td className="font-mono tabular-nums font-semibold text-high whitespace-nowrap">
                                {err.row > 0 ? `#${err.row}` : '—'}
                              </td>
                              <td className="font-mono text-ink break-words">{err.column}</td>
                              <td className="text-ink break-words">
                                <span>{err.message}</span>
                                {err.value ? (
                                  <span className="ml-1.5 font-mono text-[11px] text-ink-3 break-all">
                                    (giá trị: &ldquo;{err.value}&rdquo;)
                                  </span>
                                ) : null}
                                {err.hint ? (
                                  <div className="text-[11px] text-ink-2 mt-0.5">
                                    Gợi ý: {err.hint}
                                  </div>
                                ) : null}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    {activeErrors.length > 50 && (
                      <p className="text-xs font-mono text-ink-2">
                        Hiển thị 50 dòng đầu tiên · Còn {activeErrors.length - 50} lỗi khác (bấm &ldquo;Tải danh sách lỗi (CSV)&rdquo; để xem toàn bộ).
                      </p>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Forecast Rerun Status Block (5 distinct states: running / done / skipped / error / timeout) */}
      {forecastState.status !== 'idle' && (
        <section className="card p-5 sm:p-6 space-y-3" aria-live="polite">
          <div className="flex items-center justify-between pb-2.5 border-b border-rule">
            <div>
              <span className="eyebrow">Pipeline dự báo tự động (polling 5 giây)</span>
              <h2 className="font-display text-lg font-semibold text-ink">
                Trạng thái dự báo LightGBM
              </h2>
            </div>
            <Clock className="w-4 h-4 text-brand" />
          </div>

          {forecastState.status === 'running' && (
            <div className="p-4 rounded-sm border border-brand/40 bg-brand-soft/40 flex items-center gap-3.5 text-xs text-ink">
              <Spinner size="md" />
              <div className="space-y-0.5">
                <div className="font-semibold text-sm text-brand">
                  {forecastState.mode === 'supplement'
                    ? `Đã xếp lịch dự báo bổ sung cho ${forecastState.supplementCount ?? 1} chuỗi…`
                    : 'Đã xếp lịch huấn luyện lại chuỗi nhu cầu 28 ngày…'}
                </div>
                <div className="text-ink-2">
                  Hệ thống tự động kiểm tra trạng thái mỗi 5 giây (tối đa 5 phút). Vui lòng không đóng trình duyệt.
                </div>
              </div>
            </div>
          )}

          {forecastState.status === 'done' && (
            <div className="p-4 rounded-sm border-2 border-low bg-low-soft/70 text-xs text-ink space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <span className="font-display text-base font-semibold text-low">
                  {forecastState.mode === 'supplement'
                    ? `Hoàn tất dự báo bổ sung cho ${forecastState.supplementCount ?? 1} chuỗi`
                    : 'Hoàn tất chạy lại dự báo nhu cầu'}
                </span>
                <span className="stamp stamp-approved">ĐÃ CẬP NHẬT</span>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 p-2.5 bg-card border border-rule rounded-sm font-mono tabular-nums">
                <div>
                  <span className="text-[10px] text-ink-3 block uppercase">Thời điểm hoàn tất</span>
                  <span className="font-semibold text-ink">
                    {fmtAuditTime(forecastState.run.created_at)}
                  </span>
                </div>
                <div>
                  <span className="text-[10px] text-ink-3 block uppercase">Huấn luyện tới ngày</span>
                  <span className="font-semibold text-brand">{fmtBizDate(forecastState.run.trained_until)}</span>
                </div>
                <div>
                  <span className="text-[10px] text-ink-3 block uppercase">Số SKU phủ dự báo</span>
                  <span className="font-semibold text-ink">{forecastState.run.skus_covered} SKU</span>
                </div>
              </div>
              <div>
                <Link to="/dashboard" className="btn btn-ghost btn-sm">
                  <span>Xem cảnh báo mới trên Sổ cái tồn kho</span>
                  <ArrowUpRight className="w-3.5 h-3.5" />
                </Link>
              </div>
            </div>
          )}

          {forecastState.status === 'skipped' && (
            <div className="p-4 rounded-sm border border-rule bg-sunk/60 text-xs text-ink space-y-2">
              <div className="font-display text-sm font-semibold text-ink">
                Chưa chạy dự báo: {forecastState.reason}
              </div>
              <Link to="/dashboard" className="btn btn-ghost btn-sm">
                <span>Đi tới Sổ cái tồn kho</span>
                <ArrowUpRight className="w-3.5 h-3.5" />
              </Link>
            </div>
          )}

          {forecastState.status === 'error' && (
            <div className="p-4 rounded-sm border-2 border-high bg-high-soft/75 text-xs text-ink space-y-1">
              <div className="font-display text-sm font-semibold text-high">
                Lỗi khi thực thi pipeline dự báo LightGBM
              </div>
              <p className="font-mono text-ink">{forecastState.message}</p>
            </div>
          )}

          {forecastState.status === 'timeout' && (
            <div className="p-4 rounded-sm border border-med bg-med-soft/75 text-xs text-ink space-y-1">
              <div className="font-display text-sm font-semibold text-med">
                Quá thời gian chờ phản hồi (300 giây)
              </div>
              <p className="text-ink-2">
                Tiến trình huấn luyện trên máy chủ vẫn có thể đang chạy nền. Vui lòng kiểm tra lại Sổ cái tồn kho sau ít phút.
              </p>
            </div>
          )}
        </section>
      )}
    </div>
  )
}

export default ImportData
