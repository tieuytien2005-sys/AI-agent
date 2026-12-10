import React, { useMemo, useState } from 'react'
import Modal from './Modal'
import Spinner from './Spinner'
import { fmtBizDate, fmtNumber } from './format'
import * as contractsApi from '../api/contracts'
import type { Contract, ContractPreviewResponse, SupplierOption } from '../types'

interface ContractUploadModalProps {
  isOpen: boolean
  onClose: () => void
  suppliers: SupplierOption[]
  contracts: Contract[]
  defaultEffectiveFrom?: string
  onUploaded: (contractId: number, contractNo: string) => void
}

const STRUCTURE_MODE_LABELS: Record<string, string> = {
  CLAUSE: 'Theo khoản (CLAUSE)',
  ARTICLE: 'Theo điều (ARTICLE)',
  PARAGRAPH: 'Theo đoạn (PARAGRAPH)',
}

function subtractOneDayIso(iso: string): string {
  const m = iso.match(/^(\d{4})-(\d{2})-(\d{2})$/)
  if (!m) return iso
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])))
  d.setUTCDate(d.getUTCDate() - 1)
  const y = d.getUTCFullYear()
  const mo = String(d.getUTCMonth() + 1).padStart(2, '0')
  const day = String(d.getUTCDate()).padStart(2, '0')
  return `${y}-${mo}-${day}`
}

function formatUploadError(err: any): string {
  const status = err?.response?.status
  const detail = err?.response?.data?.detail
  if (status === 409 && detail && typeof detail === 'object' && detail.existing_contract_no) {
    return `File này đã được tải lên (số hợp đồng ${detail.existing_contract_no})`
  }
  if (status === 413 && typeof detail === 'string' && detail.trim()) {
    return detail
  }
  if (typeof detail === 'string' && detail.trim()) {
    return detail
  }
  if (detail && typeof detail === 'object' && typeof detail.message === 'string') {
    return detail.message
  }
  return err?.message || 'Có lỗi xảy ra khi xử lý file hợp đồng.'
}

function formatPageRange(start: number | null, end: number | null): string {
  if (start === null || start === undefined) return '—'
  if (end !== null && end !== undefined && end !== start) return `${start}–${end}`
  return String(start)
}

export const ContractUploadModal: React.FC<ContractUploadModalProps> = ({
  isOpen,
  onClose,
  suppliers,
  contracts,
  defaultEffectiveFrom = '',
  onUploaded,
}) => {
  const [step, setStep] = useState<1 | 2>(1)
  const [file, setFile] = useState<File | null>(null)
  const [supplierId, setSupplierId] = useState<string>('')
  const [contractNo, setContractNo] = useState<string>('')
  const [docType, setDocType] = useState<'CONTRACT' | 'AMENDMENT'>('CONTRACT')
  const [parentContractNo, setParentContractNo] = useState<string>('')
  const [effectiveFrom, setEffectiveFrom] = useState<string>(defaultEffectiveFrom)
  const [effectiveTo, setEffectiveTo] = useState<string>('')

  const [previewData, setPreviewData] = useState<ContractPreviewResponse | null>(null)
  const [replaceContractId, setReplaceContractId] = useState<number | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const parentCandidates = useMemo(() => {
    return contracts.filter(
      (c) =>
        c.doc_type === 'CONTRACT' &&
        !c.archived_at &&
        (!supplierId || String(c.supplier_id) === supplierId)
    )
  }, [contracts, supplierId])

  const resetAll = () => {
    setStep(1)
    setFile(null)
    setSupplierId('')
    setContractNo('')
    setDocType('CONTRACT')
    setParentContractNo('')
    setEffectiveFrom(defaultEffectiveFrom)
    setEffectiveTo('')
    setPreviewData(null)
    setReplaceContractId(null)
    setErrorMsg(null)
    setSubmitting(false)
  }

  const handleClose = () => {
    if (submitting) return
    resetAll()
    onClose()
  }

  const buildFormData = (includeReplace: boolean): FormData => {
    const fd = new FormData()
    if (file) fd.append('file', file)
    fd.append('supplier_id', supplierId)
    fd.append('contract_no', contractNo.trim())
    fd.append('doc_type', docType)
    if (docType === 'AMENDMENT' && parentContractNo.trim()) {
      fd.append('parent_contract_no', parentContractNo.trim())
    }
    fd.append('effective_from', effectiveFrom)
    if (effectiveTo.trim()) {
      fd.append('effective_to', effectiveTo.trim())
    }
    if (includeReplace && replaceContractId !== null) {
      fd.append('replace_contract_id', String(replaceContractId))
    }
    return fd
  }

  const handlePreview = async (e: React.FormEvent) => {
    e.preventDefault()
    setErrorMsg(null)
    if (!file) {
      setErrorMsg('Vui lòng chọn file PDF hoặc DOCX.')
      return
    }
    if (!supplierId) {
      setErrorMsg('Vui lòng chọn nhà cung cấp.')
      return
    }
    if (!contractNo.trim()) {
      setErrorMsg('Vui lòng nhập số hợp đồng.')
      return
    }
    if (docType === 'AMENDMENT' && !parentContractNo.trim()) {
      setErrorMsg('Phụ lục sửa đổi bắt buộc chọn hợp đồng gốc.')
      return
    }
    if (!effectiveFrom) {
      setErrorMsg('Vui lòng chọn ngày bắt đầu hiệu lực.')
      return
    }
    if (effectiveTo && effectiveTo < effectiveFrom) {
      setErrorMsg('Ngày hết hiệu lực không được nhỏ hơn ngày bắt đầu hiệu lực.')
      return
    }

    setSubmitting(true)
    try {
      const data = await contractsApi.preview(buildFormData(false))
      setPreviewData(data)
      setReplaceContractId(null)
      setStep(2)
    } catch (err: any) {
      setErrorMsg(formatUploadError(err))
    } finally {
      setSubmitting(false)
    }
  }

  const handleSave = async () => {
    if (!previewData) return
    if (previewData.overlapping_contracts.length > 0 && replaceContractId === null) {
      setErrorMsg('Cần chọn thay thế hợp đồng bị chồng thời gian trước khi lưu.')
      return
    }
    setErrorMsg(null)
    setSubmitting(true)
    try {
      const created = await contractsApi.upload(buildFormData(true))
      resetAll()
      onUploaded(created.id, created.contract_no)
    } catch (err: any) {
      setErrorMsg(formatUploadError(err))
    } finally {
      setSubmitting(false)
    }
  }

  const overlaps = previewData?.overlapping_contracts ?? []
  const cutoffDateVn = effectiveFrom ? fmtBizDate(subtractOneDayIso(effectiveFrom)) : '—'
  const canSave =
    Boolean(previewData) &&
    !submitting &&
    (overlaps.length === 0 || replaceContractId !== null)

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleClose}
      title={step === 1 ? 'Tải lên hợp đồng — Bước 1/2: Thông tin' : 'Tải lên hợp đồng — Bước 2/2: Xem trước'}
      maxWidthClass="max-w-2xl"
    >
      {step === 1 ? (
        <form onSubmit={handlePreview} className="space-y-4">
          {errorMsg && (
            <div
              role="alert"
              className="p-3 rounded-sm border border-high/50 bg-high-soft text-high text-xs leading-relaxed"
            >
              {errorMsg}
            </div>
          )}

          <div>
            <label htmlFor="contract-file" className="label">
              File hợp đồng (PDF / DOCX, tối đa 20 MB) *
            </label>
            <input
              id="contract-file"
              type="file"
              accept=".pdf,.docx"
              onChange={(e) => {
                setFile(e.target.files?.[0] ?? null)
                setErrorMsg(null)
              }}
              className="field text-xs file:mr-3 file:py-1 file:px-2.5 file:border file:border-rule file:rounded-sm file:bg-sunk file:text-xs file:font-semibold file:text-ink"
            />
            {file && (
              <p className="mt-1 font-mono text-[11px] text-ink-3">
                Đã chọn: {file.name} ({fmtNumber(file.size / (1024 * 1024), 2)} MB)
              </p>
            )}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
            <div>
              <label htmlFor="contract-supplier" className="label">
                Nhà cung cấp *
              </label>
              <select
                id="contract-supplier"
                value={supplierId}
                onChange={(e) => {
                  setSupplierId(e.target.value)
                  setParentContractNo('')
                }}
                className="field"
                required
              >
                <option value="">-- Chọn nhà cung cấp --</option>
                {suppliers.map((s) => (
                  <option key={s.id} value={String(s.id)}>
                    {s.name} ({s.code})
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label htmlFor="contract-no" className="label">
                Số hợp đồng *
              </label>
              <input
                id="contract-no"
                type="text"
                value={contractNo}
                onChange={(e) => setContractNo(e.target.value)}
                placeholder="VD: HĐ-2016/FOOD-FAST"
                className="field font-mono"
                required
              />
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
            <div>
              <label htmlFor="contract-doc-type" className="label">
                Loại tài liệu *
              </label>
              <select
                id="contract-doc-type"
                value={docType}
                onChange={(e) => {
                  const next = e.target.value === 'AMENDMENT' ? 'AMENDMENT' : 'CONTRACT'
                  setDocType(next)
                  if (next === 'CONTRACT') setParentContractNo('')
                }}
                className="field"
              >
                <option value="CONTRACT">Hợp đồng</option>
                <option value="AMENDMENT">Phụ lục sửa đổi</option>
              </select>
            </div>

            {docType === 'AMENDMENT' && (
              <div>
                <label htmlFor="contract-parent" className="label">
                  Hợp đồng gốc *
                </label>
                <select
                  id="contract-parent"
                  value={parentContractNo}
                  onChange={(e) => setParentContractNo(e.target.value)}
                  className="field font-mono"
                  required
                >
                  <option value="">-- Chọn hợp đồng gốc --</option>
                  {parentCandidates.map((c) => (
                    <option key={c.id} value={c.contract_no}>
                      {c.contract_no} — {c.supplier_name}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
            <div>
              <label htmlFor="contract-eff-from" className="label">
                Hiệu lực từ *
              </label>
              <input
                id="contract-eff-from"
                type="date"
                value={effectiveFrom}
                onChange={(e) => setEffectiveFrom(e.target.value)}
                className="field font-mono"
                required
              />
            </div>

            <div>
              <label htmlFor="contract-eff-to" className="label">
                Hiệu lực đến (tùy chọn)
              </label>
              <input
                id="contract-eff-to"
                type="date"
                value={effectiveTo}
                onChange={(e) => setEffectiveTo(e.target.value)}
                className="field font-mono"
              />
            </div>
          </div>

          <div className="flex items-center justify-end gap-2 pt-3 border-t border-rule">
            <button
              type="button"
              onClick={handleClose}
              disabled={submitting}
              className="btn btn-ghost"
            >
              Hủy
            </button>
            <button type="submit" disabled={submitting} className="btn btn-primary">
              {submitting && <Spinner size="sm" />}
              <span>{submitting ? 'Đang xem trước…' : 'Xem trước'}</span>
            </button>
          </div>
        </form>
      ) : previewData ? (
        <div className="space-y-4">
          {errorMsg && (
            <div
              role="alert"
              className="p-3 rounded-sm border border-high/50 bg-high-soft text-high text-xs leading-relaxed"
            >
              {errorMsg}
            </div>
          )}

          {/* Tóm tắt cấu trúc */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 p-3 bg-sunk/65 border border-rule rounded-sm font-mono text-xs tabular-nums">
            <div>
              <span className="text-[11px] text-ink-3 block">Số hợp đồng</span>
              <strong className="text-ink break-all">{contractNo.trim()}</strong>
            </div>
            <div>
              <span className="text-[11px] text-ink-3 block">Số đoạn</span>
              <strong className="text-brand">{fmtNumber(previewData.chunk_count, 0)} đoạn</strong>
            </div>
            <div>
              <span className="text-[11px] text-ink-3 block">Mức chia</span>
              <strong className="text-ink">
                {STRUCTURE_MODE_LABELS[previewData.structure_mode] || previewData.structure_mode}
              </strong>
            </div>
            <div>
              <span className="text-[11px] text-ink-3 block">Định dạng</span>
              <strong className="text-ink">
                {previewData.file_type}
                {previewData.page_count ? ` · ${fmtNumber(previewData.page_count, 0)} trang` : ''}
              </strong>
            </div>
          </div>

          {/* Cảnh báo */}
          {previewData.warnings.length > 0 && (
            <div
              role="alert"
              className="p-3 rounded-sm border border-med/50 bg-med-soft text-ink space-y-1 text-xs"
            >
              <div className="font-semibold text-med">Cảnh báo khi chia đoạn:</div>
              <ul className="list-disc pl-4 space-y-0.5 leading-relaxed">
                {previewData.warnings.map((w, idx) => (
                  <li key={idx}>{w}</li>
                ))}
              </ul>
            </div>
          )}

          {/* Khoản bị sửa nhận ra cho phụ lục */}
          {docType === 'AMENDMENT' && (
            <div className="p-3 rounded-sm border border-rule bg-paper/60 space-y-1 text-xs">
              <div className="font-semibold text-ink">Khoản bị sửa đã nhận ra:</div>
              {previewData.amendment_targets.length > 0 ? (
                <ul className="list-disc pl-4 space-y-0.5 font-mono text-ink-2">
                  {previewData.amendment_targets.map((t, idx) => (
                    <li key={`${t.ord}-${t.target_clause_no}-${idx}`}>
                      Đoạn #{t.ord} → sửa Khoản {t.target_clause_no}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-ink-3">
                  Chưa nhận ra tự động khoản bị sửa. Sau khi lưu, bạn có thể chọn ghép thủ công trên trang chi tiết phụ lục.
                </p>
              )}
            </div>
          )}

          {/* Chồng thời gian hiệu lực */}
          {overlaps.length > 0 && (
            <div
              role="alert"
              className="p-3.5 rounded-sm border-2 border-med/60 bg-med-soft text-ink space-y-2.5 text-xs"
            >
              <div className="font-semibold text-med">
                Phát hiện hợp đồng đang có hiệu lực bị chồng thời gian
              </div>
              {overlaps.map((ov) => {
                const checked = replaceContractId === ov.id
                const endLabel = ov.effective_to ? fmtBizDate(ov.effective_to) : 'không thời hạn'
                const displayNo = ov.contract_no.startsWith('HĐ')
                  ? ov.contract_no
                  : `HĐ ${ov.contract_no}`
                return (
                  <div key={ov.id} className="space-y-1.5 pt-1 border-t border-med/20 first:border-t-0 first:pt-0">
                    <p className="font-mono text-ink">
                      <strong>{displayNo}</strong> đang có hiệu lực đến{' '}
                      <strong>{endLabel}</strong> (từ {fmtBizDate(ov.effective_from)}).
                    </p>
                    <label className="inline-flex items-start gap-2 cursor-pointer select-none">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={(e) => {
                          setReplaceContractId(e.target.checked ? ov.id : null)
                          setErrorMsg(null)
                        }}
                        className="mt-0.5 accent-brand"
                      />
                      <span className="font-semibold text-ink">
                        Thay thế hợp đồng này (kết thúc nó vào ngày {cutoffDateVn})
                      </span>
                    </label>
                  </div>
                )
              })}
              {overlaps.length > 1 && (
                <p className="text-[11px] text-ink-2">
                  Lưu ý: Hệ thống chỉ rút ngắn được 1 hợp đồng cũ mỗi lần tải lên; nếu còn hợp đồng chồng khác, hãy sửa hiệu lực trước.
                </p>
              )}
            </div>
          )}

          {/* 10 đoạn đầu */}
          <div className="space-y-1.5">
            <div className="eyebrow">
              Xem trước {Math.min(10, previewData.chunks.length)} / {fmtNumber(previewData.chunk_count, 0)} đoạn đầu
            </div>
            <div className="border border-rule rounded-sm overflow-x-auto">
              <table className="ledger text-xs">
                <thead>
                  <tr>
                    <th className="py-2 px-2.5">Số khoản</th>
                    <th className="py-2 px-2.5 text-center">Trang</th>
                    <th className="py-2 px-2.5">Nội dung (120 ký tự đầu)</th>
                  </tr>
                </thead>
                <tbody>
                  {previewData.chunks.slice(0, 10).map((ch) => (
                    <tr key={ch.ord}>
                      <td className="py-2 px-2.5 font-mono font-semibold text-ink whitespace-nowrap">
                        {ch.clause_ref || ch.clause_no || `Đoạn #${ch.ord}`}
                      </td>
                      <td className="py-2 px-2.5 font-mono text-ink-2 text-center whitespace-nowrap tabular-nums">
                        {formatPageRange(ch.page_start, ch.page_end)}
                      </td>
                      <td className="py-2 px-2.5 text-ink-2 leading-relaxed">
                        {ch.preview}
                        {ch.preview.length >= 120 ? '…' : ''}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="flex items-center justify-between gap-2 pt-3 border-t border-rule">
            <button
              type="button"
              onClick={() => {
                setStep(1)
                setErrorMsg(null)
              }}
              disabled={submitting}
              className="btn btn-ghost"
            >
              Quay lại
            </button>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleClose}
                disabled={submitting}
                className="btn btn-ghost"
              >
                Hủy
              </button>
              <button
                type="button"
                onClick={handleSave}
                disabled={!canSave}
                className="btn btn-primary"
              >
                {submitting && <Spinner size="sm" />}
                <span>{submitting ? 'Đang lưu…' : 'Lưu'}</span>
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </Modal>
  )
}

export default ContractUploadModal
