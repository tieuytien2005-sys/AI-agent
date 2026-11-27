import React from 'react'
import { AlertOctagon, ArrowUpRight, FileCheck2, RotateCcw } from 'lucide-react'
import type { AgentRun } from '../types'
import { fmtAuditTime, fmtNumber } from './format'

export interface RunSlipProps {
  run: AgentRun
  onOpenRequest?: (run: AgentRun) => void
  onRetry?: () => void
  compact?: boolean
}

const STATUS_LABELS: Record<string, string> = {
  SUCCEEDED: 'Thành công',
  FAILED: 'Thất bại',
  RUNNING: 'Đang chạy',
}

function calcTotalSec(started?: string, finished?: string): string {
  if (!started || !finished) return '—'
  const diff = new Date(finished).getTime() - new Date(started).getTime()
  if (!Number.isFinite(diff) || diff <= 0) return '< 1s'
  return `${fmtNumber(diff / 1000, 1)} s`
}

export const RunSlip: React.FC<RunSlipProps> = ({
  run,
  onOpenRequest,
  onRetry,
  compact = false,
}) => {
  const isFailed = run.status === 'FAILED' || run.status === 'ERROR'
  const prCode = run.purchase_request_code
  const showDraftStamp = !isFailed && Boolean(prCode)
  const statusLabel = STATUS_LABELS[run.status] || run.status

  if (isFailed) {
    return (
      <div className="slip relative bg-card border-2 border-high p-5 sm:p-6 space-y-4">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 bg-[repeating-linear-gradient(-45deg,transparent,transparent_14px,rgba(179,38,30,0.06)_14px,rgba(179,38,30,0.06)_16px)]"
        />
        <div className="relative flex flex-wrap items-start justify-between gap-3 pb-3 border-b-2 border-dashed border-high/40">
          <div className="space-y-1">
            <span className="eyebrow text-high">Phiếu thực thi bị hủy · Phiên #{run.id || 'ERR'}</span>
            <h3 className="font-display text-xl font-semibold text-high flex items-center gap-2">
              <AlertOctagon className="w-5 h-5 shrink-0" />
              <span className="line-through decoration-2">Phiếu đề xuất mua hàng</span>
              <span>— Không thành công</span>
            </h3>
          </div>
          <span className="stamp stamp-danger">LỖI THỰC THI</span>
        </div>

        <div className="relative p-3.5 bg-high-soft/70 border border-high/30 rounded-sm text-sm text-ink space-y-1.5">
          <p className="font-semibold text-high">Nguyên nhân phiên chạy không thể hoàn tất:</p>
          <p className="font-mono text-xs text-ink leading-relaxed whitespace-pre-wrap">
            {run.error_message ||
              run.output_text ||
              'Không thể kết nối tới mô hình Qwen 2.5 (Ollama) hoặc quá thời gian chờ phản hồi.'}
          </p>
        </div>

        {onRetry && (
          <div className="relative flex justify-end">
            <button type="button" onClick={onRetry} className="btn btn-ghost btn-sm">
              <RotateCcw className="w-3.5 h-3.5" />
              <span>{run.timed_out ? 'Chạy lại câu hỏi này' : 'Thử lại'}</span>
            </button>
          </div>
        )}
      </div>
    )
  }

  return (
    <article className="slip relative bg-card border border-rule p-5 sm:p-6 space-y-4">
      {/* Header of the paper slip */}
      <div className="flex flex-wrap items-start justify-between gap-4 pb-4 border-b-2 border-dashed border-rule">
        <div className="space-y-1">
          <div className="eyebrow">
            Phiếu đề xuất do Agent lập · Phiên #{run.id}
          </div>
          <div className="flex flex-wrap items-baseline gap-3">
            <h3 className="font-display text-xl sm:text-2xl font-semibold text-ink tracking-tight">
              {prCode ? (
                <>
                  Phiếu đề xuất <span className="font-mono text-brand">{prCode}</span>
                </>
              ) : (
                'Bản ghi phân tích tồn kho & nhà cung cấp'
              )}
            </h3>
          </div>
          <div className="font-mono text-xs text-ink-3 tabular-nums">
            Lập lúc {fmtAuditTime(run.finished_at || run.started_at)} · Thời gian chạy:{' '}
            {calcTotalSec(run.started_at, run.finished_at)}
          </div>
        </div>

        {showDraftStamp ? (
          <div className="stamp stamp-in select-none" aria-label="Trạng thái phiếu: Nháp, chờ duyệt">
            NHÁP · CHỜ DUYỆT
          </div>
        ) : (
          <div className="stamp-muted select-none">KHÔNG LẬP PHIẾU</div>
        )}
      </div>

      {/* Metadata strip */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 p-2.5 bg-sunk/70 border border-rule rounded-sm font-mono text-xs tabular-nums">
        <div>
          <span className="text-[11px] text-ink-3 block">Mã phiếu</span>
          <span className="font-semibold text-brand">{prCode || 'Không lập phiếu'}</span>
        </div>
        <div>
          <span className="text-[11px] text-ink-3 block">Công cụ đã gọi</span>
          <span className="font-semibold text-ink">
            {run.tool_calls_count ?? run.tool_calls?.length ?? 5} bước
          </span>
        </div>
        <div>
          <span className="text-[11px] text-ink-3 block">Thời lượng</span>
          <span className="font-semibold text-ink">
            {calcTotalSec(run.started_at, run.finished_at)}
          </span>
        </div>
        <div>
          <span className="text-[11px] text-ink-3 block">Trạng thái</span>
          <span className="font-semibold text-ink">{statusLabel}</span>
        </div>
      </div>

      {run.final_answer_source === 'SERVER_TEMPLATE' && run.timed_out && (
        <div className="px-3.5 py-2 rounded-sm border border-med/40 bg-med-soft text-med text-xs font-mono tabular-nums">
          Mô hình phản hồi quá lâu (
          {run.duration_ms
            ? fmtNumber(run.duration_ms / 1000, 1)
            : calcTotalSec(run.started_at, run.finished_at).replace(' s', '')}{' '}
          giây). Câu trả lời được dựng từ số liệu của công cụ.
        </div>
      )}

      {/* Ruled paper body with output_text */}
      <div className="space-y-1.5">
        <div className="flex items-center justify-between text-xs text-ink-3 font-mono">
          <span>NỘI DUNG PHÂN TÍCH &amp; KHUYẾN NGHỊ MUA HÀNG</span>
          <span>TRẠNG THÁI: {statusLabel}</span>
        </div>
        <div
          className={`ruled p-4 bg-paper/50 border border-rule rounded-sm text-sm text-ink leading-7 whitespace-pre-wrap font-sans ${
            compact ? 'max-h-60 overflow-y-auto' : ''
          }`}
        >
          {run.final_answer || run.output_text || 'Đã hoàn tất phân tích dữ liệu tồn kho và khởi tạo phiếu đề xuất nháp.'}
        </div>
      </div>

      {/* Footer CTA */}
      <div className="pt-2 border-t border-rule flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2 text-xs text-ink-2">
          <FileCheck2 className="w-4 h-4 text-brand shrink-0" />
          <span>
            Phiếu do AI tạo luôn ở trạng thái <strong className="text-ink">Nháp</strong> và cần con người nộp/phê duyệt.
          </span>
        </div>

        {onOpenRequest && (run.request_id || run.purchase_request_code) && (
          <button
            type="button"
            onClick={() => onOpenRequest(run)}
            className="btn btn-ghost border-brand text-brand hover:bg-brand-soft/45"
          >
            <span>Mở phiếu đề xuất</span>
            <ArrowUpRight className="w-4 h-4" />
          </button>
        )}
      </div>
    </article>
  )
}

export default RunSlip
