import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import * as contractsApi from '../api/contracts'
import Badge from '../components/Badge'
import Modal from '../components/Modal'
import PageHeader from '../components/PageHeader'
import Spinner from '../components/Spinner'
import { fmtAuditTime, fmtBizDate, fmtNumber } from '../components/format'
import { useAuthStore } from '../store/authStore'
import type { ContractChunk, ContractTerm, SupersededClause } from '../types'

const POLL_INTERVAL_MS = 2000
const POLL_MAX_MS = 60_000

const DOC_TYPE_LABELS: Record<string, string> = {
  CONTRACT: 'Hợp đồng',
  AMENDMENT: 'Phụ lục sửa đổi',
}

const STRUCTURE_MODE_LABELS: Record<string, string> = {
  CLAUSE: 'Theo khoản (CLAUSE)',
  ARTICLE: 'Theo điều (ARTICLE)',
  PARAGRAPH: 'Theo đoạn (PARAGRAPH)',
}

const TERM_TYPE_LABELS: Record<string, string> = {
  PRICE_CEILING: 'Giá trần',
  MOQ: 'Số lượng đặt tối thiểu (MOQ)',
  LEAD_TIME_DAYS: 'Thời gian giao tối đa',
  ON_TIME_RATE_PCT: 'Tỉ lệ giao đúng hạn tối thiểu',
  DEFECT_RATE_PCT: 'Tỉ lệ hàng lỗi tối đa',
  RETURN_DAYS: 'Thời hạn đổi trả hàng lỗi',
  PAYMENT_DAYS: 'Thời hạn thanh toán',
  LATE_PENALTY_PCT_PER_DAY: 'Phạt giao trễ mỗi ngày',
  LATE_PENALTY_CAP_PCT: 'Trần phạt giao trễ',
  NOTICE_DAYS: 'Báo trước chấm dứt hợp đồng',
  DISCOUNT_TIER: 'Chiết khấu theo số lượng',
}

const EXTRACTED_BY_LABELS: Record<string, string> = {
  RULE: 'Quy tắc',
  LLM: 'Mô hình',
  MANUAL: 'Nhập tay',
}

const TERM_STATUS_META: Record<string, { label: string; variant: string }> = {
  PENDING: { label: 'Chờ xác nhận', variant: 'pending' },
  CONFIRMED: { label: 'Đã xác nhận', variant: 'approved' },
  REJECTED: { label: 'Từ chối', variant: 'rejected' },
}

function formatTermValue(val: number, unit: string): string {
  const isInt = Number.isInteger(val)
  const digits = isInt ? 0 : unit === 'USD' ? 2 : 1
  const formatted = fmtNumber(val, digits)
  return unit === '%' ? `${formatted}%` : `${formatted} ${unit}`
}

function formatTermName(t: ContractTerm): string {
  const base = TERM_TYPE_LABELS[t.term_type] || t.term_type
  if (t.term_type === 'DISCOUNT_TIER' && t.min_qty) {
    return `${base} (từ ${fmtNumber(t.min_qty, 0)} đv)`
  }
  if (t.term_type === 'PRICE_CEILING' && t.sku_code) {
    return `${t.sku_code}${t.store_code ? ` · ${t.store_code}` : ''}`
  }
  return base
}

interface ArticleGroup {
  key: string
  title: string
  chunks: ContractChunk[]
}

function groupChunksByArticle(chunks: ContractChunk[], structureMode: string | null): ArticleGroup[] {
  const groups: ArticleGroup[] = []
  for (const ch of chunks) {
    const key = ch.article_no !== null && ch.article_no !== undefined ? `art-${ch.article_no}` : 'other'
    const last = groups[groups.length - 1]
    if (last && last.key === key) {
      last.chunks.push(ch)
    } else {
      let title = structureMode === 'PARAGRAPH' ? 'Nội dung văn bản' : 'Phụ lục & nội dung khác'
      if (ch.article_no !== null && ch.article_no !== undefined) {
        const headingClean = (ch.heading || '').trim()
        const matchesArticle = new RegExp(`^Điều\\s+${ch.article_no}\\b`, 'i').test(headingClean)
        title = matchesArticle ? headingClean : `Điều ${ch.article_no}`
      }
      groups.push({ key, title, chunks: [ch] })
    }
  }
  return groups
}

function formatPageLabel(start: number | null, end: number | null): string | null {
  if (start === null || start === undefined) return null
  if (end !== null && end !== undefined && end !== start) return `Trang ${start}–${end}`
  return `Trang ${start}`
}

export const ContractDetail: React.FC = () => {
  const { id } = useParams<{ id: string }>()
  const contractId = Number(id)
  const location = useLocation()
  const queryClient = useQueryClient()
  const { user } = useAuthStore()
  const isAdmin = user?.role === 'ADMIN'
  const canReviewTerms = user?.role === 'ADMIN' || user?.role === 'MANAGER'

  const [highlightedChunkId, setHighlightedChunkId] = useState<number | null>(null)
  const highlightTimerRef = useRef<number | null>(null)
  const [downloading, setDownloading] = useState(false)
  const [pollingDeadline, setPollingDeadline] = useState(0)
  const pollTimerRef = useRef<number | null>(null)

  // Trạng thái khối điều khoản đã rút
  const [priceGroupOpen, setPriceGroupOpen] = useState(false)
  const [confirmAllOpen, setConfirmAllOpen] = useState(false)
  const [editingTerm, setEditingTerm] = useState<ContractTerm | null>(null)
  const [editTermVal, setEditTermVal] = useState('')
  const [editTermUnit, setEditTermUnit] = useState('')
  const [editTermNote, setEditTermNote] = useState('')

  // Modal: Sửa hiệu lực (PATCH)
  const [editOpen, setEditOpen] = useState(false)
  const [editNo, setEditNo] = useState('')
  const [editFrom, setEditFrom] = useState('')
  const [editTo, setEditTo] = useState('')

  // Modal: Ngừng sử dụng (DELETE)
  const [archiveOpen, setArchiveOpen] = useState(false)

  // Modal: Chọn khoản bị sửa (PUT /amendment-targets)
  const [targetsOpen, setTargetsOpen] = useState(false)
  const [targetPairs, setTargetPairs] = useState<
    Array<{ target_clause_no: string; amendment_chunk_id: string }>
  >([])

  const {
    data: contract,
    isLoading,
    isError,
    refetch,
  } = useQuery({
    queryKey: ['contract', contractId],
    queryFn: () => contractsApi.get(contractId),
    enabled: Number.isFinite(contractId) && contractId > 0,
  })

  const { data: parentContract, isLoading: loadingParent } = useQuery({
    queryKey: ['contract', contract?.parent_contract_id],
    queryFn: () => contractsApi.get(contract!.parent_contract_id!),
    enabled: Boolean(targetsOpen && contract?.parent_contract_id),
  })

  const {
    data: termsData,
    isLoading: loadingTerms,
  } = useQuery({
    queryKey: ['contract-terms', contractId],
    queryFn: () => contractsApi.getTerms(contractId),
    enabled: Number.isFinite(contractId) && contractId > 0,
  })

  const isProcessing =
    contract?.ingest_status === 'PENDING' || contract?.ingest_status === 'PROCESSING'

  // Polling sau khi Nạp lại hoặc khi hợp đồng đang xử lý (mỗi 2s, tối đa 60s)
  useEffect(() => {
    if (pollTimerRef.current) {
      window.clearInterval(pollTimerRef.current)
      pollTimerRef.current = null
    }
    if (!isProcessing && Date.now() >= pollingDeadline) return

    const deadline = pollingDeadline > Date.now() ? pollingDeadline : Date.now() + POLL_MAX_MS
    if (pollingDeadline <= Date.now() && isProcessing) {
      setPollingDeadline(deadline)
    }

    pollTimerRef.current = window.setInterval(() => {
      if (Date.now() >= deadline) {
        if (pollTimerRef.current) {
          window.clearInterval(pollTimerRef.current)
          pollTimerRef.current = null
        }
        setPollingDeadline(0)
        return
      }
      refetch()
    }, POLL_INTERVAL_MS)

    return () => {
      if (pollTimerRef.current) {
        window.clearInterval(pollTimerRef.current)
        pollTimerRef.current = null
      }
    }
  }, [isProcessing, pollingDeadline, refetch])

  // Cuộn tới #chunk-{id} và tô sáng 2 giây
  useEffect(() => {
    const hash = location.hash || ''
    const m = hash.match(/^#chunk-(\d+)$/)
    if (!m || !contract || contract.chunks.length === 0) return

    const targetId = Number(m[1])
    let clearTimer: number | null = null
    const scrollTimer = window.setTimeout(() => {
      const el = document.getElementById(`chunk-${targetId}`)
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' })
        setHighlightedChunkId(targetId)
        clearTimer = window.setTimeout(() => {
          setHighlightedChunkId((cur) => (cur === targetId ? null : cur))
        }, 2000)
      }
    }, 60)

    return () => {
      window.clearTimeout(scrollTimer)
      if (clearTimer !== null) window.clearTimeout(clearTimer)
    }
  }, [location.hash, contract])

  useEffect(() => {
    return () => {
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current)
      }
    }
  }, [])

  const scrollToChunk = (chunkId: number | null) => {
    if (!chunkId) return
    const el = document.getElementById(`chunk-${chunkId}`)
    if (!el) return
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    setHighlightedChunkId(chunkId)
    if (highlightTimerRef.current !== null) {
      window.clearTimeout(highlightTimerRef.current)
    }
    highlightTimerRef.current = window.setTimeout(() => {
      setHighlightedChunkId((cur) => (cur === chunkId ? null : cur))
    }, 2000)
  }

  // Ánh xạ superseded_clauses theo target_clause_no
  const supersededByClauseNo = useMemo(() => {
    const map = new Map<string, SupersededClause[]>()
    for (const sc of contract?.superseded_clauses ?? []) {
      const key = (sc.target_clause_no || '').trim()
      if (!key) continue
      const list = map.get(key) || []
      list.push(sc)
      map.set(key, list)
    }
    return map
  }, [contract?.superseded_clauses])

  // Ánh xạ amendment_targets (khi trang đang xem là phụ lục) theo amendment_chunk_id
  const targetsByAmendChunk = useMemo(() => {
    const map = new Map<number, string[]>()
    for (const t of contract?.amendment_targets ?? []) {
      const list = map.get(t.amendment_chunk_id) || []
      list.push(t.target_clause_no)
      map.set(t.amendment_chunk_id, list)
    }
    return map
  }, [contract?.amendment_targets])

  const articleGroups = useMemo(
    () => (contract ? groupChunksByArticle(contract.chunks, contract.structure_mode) : []),
    [contract]
  )

  const parentClauseOptions = useMemo(() => {
    const seen = new Set<string>()
    const opts: Array<{ clauseNo: string; label: string }> = []
    for (const ch of parentContract?.chunks ?? []) {
      const cno = (ch.clause_no || '').trim()
      if (!cno || seen.has(cno)) continue
      seen.add(cno)
      const snippet = ch.text.replace(/\s+/g, ' ').slice(0, 80)
      opts.push({
        clauseNo: cno,
        label: `Khoản ${cno} (${ch.clause_ref}) — ${snippet}${ch.text.length > 80 ? '…' : ''}`,
      })
    }
    return opts
  }, [parentContract?.chunks])

  const openEditModal = () => {
    if (!contract) return
    setEditNo(contract.contract_no)
    setEditFrom(contract.effective_from || '')
    setEditTo(contract.effective_to || '')
    setEditOpen(true)
  }

  const openTargetsModal = () => {
    if (!contract) return
    if (contract.amendment_targets.length > 0) {
      setTargetPairs(
        contract.amendment_targets.map((t) => ({
          target_clause_no: t.target_clause_no,
          amendment_chunk_id: String(t.amendment_chunk_id),
        }))
      )
    } else {
      setTargetPairs([
        {
          target_clause_no: '',
          amendment_chunk_id: contract.chunks[0] ? String(contract.chunks[0].id) : '',
        },
      ])
    }
    setTargetsOpen(true)
  }

  const patchMutation = useMutation({
    mutationFn: () =>
      contractsApi.patch(contractId, {
        contract_no: editNo.trim(),
        effective_from: editFrom,
        effective_to: editTo.trim() ? editTo.trim() : null,
      }),
    onSuccess: () => {
      toast.success('Đã cập nhật thông tin hiệu lực hợp đồng.')
      setEditOpen(false)
      queryClient.invalidateQueries({ queryKey: ['contract', contractId] })
      queryClient.invalidateQueries({ queryKey: ['contracts'] })
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể cập nhật hợp đồng.'
      toast.error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    },
  })

  const reingestMutation = useMutation({
    mutationFn: () => contractsApi.reingest(contractId),
    onSuccess: () => {
      toast.success('Đã đưa hợp đồng vào hàng đợi nạp lại…')
      setPollingDeadline(Date.now() + POLL_MAX_MS)
      queryClient.invalidateQueries({ queryKey: ['contract', contractId] })
      queryClient.invalidateQueries({ queryKey: ['contracts'] })
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể nạp lại hợp đồng.'
      toast.error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    },
  })

  const archiveMutation = useMutation({
    mutationFn: () => contractsApi.archive(contractId),
    onSuccess: () => {
      toast.success('Đã chuyển hợp đồng sang trạng thái ngừng sử dụng.')
      setArchiveOpen(false)
      queryClient.invalidateQueries({ queryKey: ['contract', contractId] })
      queryClient.invalidateQueries({ queryKey: ['contracts'] })
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể ngừng sử dụng hợp đồng.'
      toast.error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    },
  })

  const targetsMutation = useMutation({
    mutationFn: (targets: Array<{ target_clause_no: string; amendment_chunk_id: number }>) =>
      contractsApi.setAmendmentTargets(contractId, targets),
    onSuccess: () => {
      toast.success('Đã lưu danh sách khoản bị sửa cho phụ lục.')
      setTargetsOpen(false)
      queryClient.invalidateQueries({ queryKey: ['contract', contractId] })
      if (contract?.parent_contract_id) {
        queryClient.invalidateQueries({ queryKey: ['contract', contract.parent_contract_id] })
      }
      queryClient.invalidateQueries({ queryKey: ['contracts'] })
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể lưu khoản bị sửa.'
      toast.error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    },
  })

  const invalidateTermsQueries = () => {
    queryClient.invalidateQueries({ queryKey: ['contract-terms', contractId] })
    queryClient.invalidateQueries({ queryKey: ['contracts'] })
  }

  const confirmTermMutation = useMutation({
    mutationFn: (termId: number) => contractsApi.confirmTerm(termId),
    onSuccess: () => {
      toast.success('Đã xác nhận điều khoản.')
      invalidateTermsQueries()
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể xác nhận điều khoản.'
      toast.error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    },
  })

  const rejectTermMutation = useMutation({
    mutationFn: (termId: number) => contractsApi.rejectTerm(termId),
    onSuccess: () => {
      toast.success('Đã từ chối điều khoản.')
      invalidateTermsQueries()
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể từ chối điều khoản.'
      toast.error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    },
  })

  const patchTermMutation = useMutation({
    mutationFn: ({
      termId,
      value_num,
      unit,
      note,
    }: {
      termId: number
      value_num: number
      unit: string
      note: string | null
    }) => contractsApi.patchTerm(termId, { value_num, unit, note }),
    onSuccess: () => {
      toast.success('Đã cập nhật điều khoản (chuyển về Chờ xác nhận).')
      setEditingTerm(null)
      invalidateTermsQueries()
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể cập nhật điều khoản.'
      toast.error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    },
  })

  const confirmAllMutation = useMutation({
    mutationFn: () => contractsApi.confirmAllTerms(contractId),
    onSuccess: (res) => {
      toast.success(`Đã xác nhận ${fmtNumber(res.confirmed_count, 0)} điều khoản.`)
      setConfirmAllOpen(false)
      invalidateTermsQueries()
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể xác nhận tất cả điều khoản.'
      toast.error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    },
  })

  const openEditTermModal = (t: ContractTerm) => {
    setEditingTerm(t)
    setEditTermVal(String(t.value_num))
    setEditTermUnit(t.unit)
    setEditTermNote(t.note || '')
  }

  const handleDownload = async () => {
    if (!contract || downloading) return
    setDownloading(true)
    try {
      const ext = contract.file_type === 'DOCX' ? 'docx' : 'pdf'
      const safeName = contract.contract_no.replace(/\//g, '_')
      await contractsApi.downloadFile(contract.id, `${safeName}.${ext}`)
    } catch (err: any) {
      const detail = err?.response?.data?.detail || 'Không thể tải file gốc.'
      toast.error(typeof detail === 'string' ? detail : 'Không thể tải file gốc.')
    } finally {
      setDownloading(false)
    }
  }

  const handleSaveTargets = (e: React.FormEvent) => {
    e.preventDefault()
    const valid = targetPairs
      .filter((p) => p.target_clause_no.trim() && Number(p.amendment_chunk_id) > 0)
      .map((p) => ({
        target_clause_no: p.target_clause_no.trim(),
        amendment_chunk_id: Number(p.amendment_chunk_id),
      }))
    if (valid.length === 0) {
      toast.error('Cần ghép ít nhất 1 cặp khoản gốc và đoạn phụ lục.')
      return
    }
    targetsMutation.mutate(valid)
  }

  if (isLoading) {
    return (
      <div className="space-y-4" aria-live="polite">
        <div className="flex items-center gap-2 text-xs font-mono text-ink-2">
          <Spinner size="sm" />
          <span>Đang tải chi tiết hợp đồng…</span>
        </div>
        <div className="h-24 rounded-sm shimmer border border-rule" />
        <div className="h-64 rounded-sm shimmer border border-rule" />
      </div>
    )
  }

  if (isError || !contract) {
    return (
      <div className="card p-8 text-center space-y-3">
        <p className="text-sm font-semibold text-high">
          Không tìm thấy hồ sơ hợp đồng #{id}.
        </p>
        <Link to="/contracts" className="btn btn-ghost btn-sm">
          ← Quay lại Hồ sơ hợp đồng
        </Link>
      </div>
    )
  }

  const showSelectTargetsBtn =
    isAdmin &&
    contract.doc_type === 'AMENDMENT' &&
    Boolean(contract.parent_contract_id) &&
    (contract.amendment_targets.length === 0 ||
      contract.ingest_warnings.some((w) => w.includes('Chưa xác định được khoản bị sửa')))

  const validityRange = `${fmtBizDate(contract.effective_from)} – ${
    contract.effective_to ? fmtBizDate(contract.effective_to) : 'Không thời hạn'
  }`

  return (
    <div className="space-y-6">
      <div>
        <Link
          to="/contracts"
          className="inline-block font-mono text-xs text-ink-2 hover:text-brand hover:underline mb-2"
        >
          ← Quay lại Hồ sơ hợp đồng
        </Link>

        <PageHeader
          eyebrow={`${DOC_TYPE_LABELS[contract.doc_type] || contract.doc_type} · ${contract.supplier_name} (${contract.supplier_code})`}
          title={contract.contract_no}
          description={
            <span className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
              <span>Hiệu lực: {validityRange}</span>
              {contract.parent_contract_id && contract.parent_contract_no && (
                <span>
                  · Hợp đồng gốc:{' '}
                  <Link
                    to={`/contracts/${contract.parent_contract_id}`}
                    className="font-mono font-semibold text-brand hover:underline"
                  >
                    {contract.parent_contract_no}
                  </Link>
                </span>
              )}
            </span>
          }
          actions={
            <>
              <button
                type="button"
                onClick={handleDownload}
                disabled={downloading}
                className="btn btn-ghost btn-sm"
              >
                {downloading && <Spinner size="sm" />}
                <span>Tải file gốc</span>
              </button>

              {isAdmin && (
                <>
                  <button
                    type="button"
                    onClick={openEditModal}
                    className="btn btn-ghost btn-sm"
                  >
                    Sửa hiệu lực
                  </button>
                  <button
                    type="button"
                    onClick={() => reingestMutation.mutate()}
                    disabled={
                      reingestMutation.isPending || isProcessing || Boolean(contract.archived_at)
                    }
                    className="btn btn-ghost btn-sm"
                  >
                    {reingestMutation.isPending && <Spinner size="sm" />}
                    <span>Nạp lại</span>
                  </button>
                  {showSelectTargetsBtn && (
                    <button
                      type="button"
                      onClick={openTargetsModal}
                      className="btn btn-warn btn-sm"
                    >
                      Chọn khoản bị sửa
                    </button>
                  )}
                  {!contract.archived_at && (
                    <button
                      type="button"
                      onClick={() => setArchiveOpen(true)}
                      className="btn btn-danger btn-sm"
                    >
                      Ngừng sử dụng
                    </button>
                  )}
                </>
              )}
            </>
          }
        >
          {/* Dải thông số hồ sơ */}
          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2.5 p-3 bg-sunk/60 border border-rule rounded-sm font-mono text-xs tabular-nums">
            <div>
              <span className="text-[11px] text-ink-3 block">Trạng thái</span>
              <div className="mt-0.5 flex flex-wrap items-center gap-1">
                <Badge variant={(contract.status_code || '').toLowerCase()} title={contract.status_code}>
                  {contract.status_at_business_date || contract.status_code}
                </Badge>
                {contract.archived_at && <Badge variant="archived">Ngừng dùng</Badge>}
              </div>
            </div>
            <div>
              <span className="text-[11px] text-ink-3 block">Xử lý</span>
              <div className="mt-0.5">
                {contract.ingest_status === 'READY' ? (
                  <Badge variant="ready">Sẵn sàng</Badge>
                ) : contract.ingest_status === 'FAILED' ? (
                  <Badge variant="failed">Lỗi</Badge>
                ) : (
                  <Badge variant="processing">Đang xử lý</Badge>
                )}
              </div>
            </div>
            <div>
              <span className="text-[11px] text-ink-3 block">Số đoạn</span>
              <strong className="text-ink mt-0.5 block">
                {contract.chunk_count !== null ? fmtNumber(contract.chunk_count, 0) : '—'}
              </strong>
            </div>
            <div>
              <span className="text-[11px] text-ink-3 block">Định dạng</span>
              <strong className="text-ink mt-0.5 block">
                {contract.file_type}
                {contract.page_count ? ` · ${fmtNumber(contract.page_count, 0)} trang` : ''}
              </strong>
            </div>
            <div>
              <span className="text-[11px] text-ink-3 block">Mức chia</span>
              <strong className="text-ink mt-0.5 block">
                {contract.structure_mode
                  ? STRUCTURE_MODE_LABELS[contract.structure_mode] || contract.structure_mode
                  : '—'}
              </strong>
            </div>
            <div>
              <span className="text-[11px] text-ink-3 block">Ngày tải lên</span>
              <strong className="text-ink mt-0.5 block">
                {fmtAuditTime(contract.created_at)}
              </strong>
            </div>
          </div>
        </PageHeader>
      </div>

      {/* Lỗi nạp nếu FAILED */}
      {contract.ingest_status === 'FAILED' && contract.ingest_error && (
        <div
          role="alert"
          className="p-4 rounded-sm border-2 border-high/60 bg-high-soft text-ink text-xs space-y-1"
        >
          <div className="font-semibold text-high">Lỗi khi xử lý hợp đồng:</div>
          <p className="font-mono whitespace-pre-wrap">{contract.ingest_error}</p>
        </div>
      )}

      {/* Khối cảnh báo ingest_warnings ngay dưới đầu trang */}
      {contract.ingest_warnings && contract.ingest_warnings.length > 0 && (
        <div
          role="alert"
          className="p-4 rounded-sm border border-med/50 bg-med-soft text-ink text-xs space-y-2"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <strong className="text-med font-semibold">Cảnh báo nạp hồ sơ:</strong>
            {showSelectTargetsBtn && (
              <button
                type="button"
                onClick={openTargetsModal}
                className="btn btn-warn btn-sm"
              >
                Chọn khoản bị sửa
              </button>
            )}
          </div>
          <ul className="list-disc pl-5 space-y-1 leading-relaxed">
            {contract.ingest_warnings.map((w, idx) => (
              <li key={idx}>{w}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Thông báo ngừng sử dụng */}
      {contract.archived_at && (
        <div className="p-3.5 rounded-sm border border-rule bg-sunk/70 text-xs font-mono text-ink-2">
          Hợp đồng này đã được chuyển sang trạng thái ngừng sử dụng lúc{' '}
          <strong>{fmtAuditTime(contract.archived_at)}</strong>.
        </div>
      )}

      {/* Khối Điều khoản đã rút (RAG 2 - Phần F) */}
      {(() => {
        const allTerms = termsData?.items ?? []
        const generalTerms = allTerms.filter((t) => t.term_type !== 'PRICE_CEILING')
        const priceTerms = allTerms.filter((t) => t.term_type === 'PRICE_CEILING')
        const pendingCount = termsData?.pending_count ?? 0
        const confirmedCount = termsData?.confirmed_count ?? 0
        const rejectedCount = termsData?.rejected_count ?? 0
        const pricePending = priceTerms.filter((t) => t.status === 'PENDING').length
        const priceConfirmed = priceTerms.filter((t) => t.status === 'CONFIRMED').length
        const isAmendment = contract.doc_type === 'AMENDMENT'
        const effFromVn = fmtBizDate(contract.effective_from)
        const termBusy =
          confirmTermMutation.isPending ||
          rejectTermMutation.isPending ||
          patchTermMutation.isPending ||
          confirmAllMutation.isPending

        const renderTermRow = (t: ContractTerm, indented = false) => {
          const stMeta = TERM_STATUS_META[t.status] || { label: t.status, variant: 'draft' }
          const extLabel = EXTRACTED_BY_LABELS[t.extracted_by] || t.extracted_by
          const clauseLabel = t.clause_no
            ? t.clause_no.toLowerCase().includes('phụ lục')
              ? t.clause_no
              : `Khoản ${t.clause_no}`
            : '—'
          return (
            <tr key={t.id} className={indented ? 'bg-paper/45' : ''}>
              <td className={`!py-2 !px-2 xl:!px-3.5 align-top max-w-[130px] xl:max-w-[230px] ${indented ? '!pl-4 xl:!pl-7' : ''}`}>
                <div className="text-[11px] xl:text-xs font-semibold text-ink leading-snug">
                  {formatTermName(t)}
                </div>
                {isAmendment && t.clause_no && contract.parent_contract_no && (
                  <div className="font-mono text-[10px] xl:text-[11px] text-brand mt-0.5 leading-snug break-words">
                    thay khoản {t.clause_no} của {contract.parent_contract_no} từ {effFromVn}
                  </div>
                )}
                {t.note && (
                  <div className="font-mono text-[10px] xl:text-[11px] text-med mt-0.5 leading-snug">
                    Ghi chú: {t.note}
                  </div>
                )}
              </td>

              <td className="!py-2 !px-2 xl:!px-3.5 align-top font-mono text-[11px] xl:text-xs font-semibold text-ink tabular-nums whitespace-nowrap">
                <div>{formatTermValue(t.value_num, t.unit)}</div>
                <div className="xl:hidden font-normal text-[10px] text-ink-3 mt-0.5">
                  {extLabel}
                </div>
              </td>

              <td className="!py-2 !px-2 xl:!px-3.5 align-top font-mono text-[11px] xl:text-xs text-ink-2 whitespace-nowrap">
                {clauseLabel}
              </td>

              <td className="!py-2 !px-2 xl:!px-3.5 align-top max-w-[145px] xl:max-w-[330px]">
                {t.source_chunk_id ? (
                  <button
                    type="button"
                    onClick={() => scrollToChunk(t.source_chunk_id)}
                    className="text-left text-[11px] xl:text-xs text-ink-2 hover:text-brand underline decoration-rule hover:decoration-brand underline-offset-2 leading-snug break-words"
                    title="Bấm để cuộn tới đoạn nguồn"
                  >
                    «{t.source_quote}»
                  </button>
                ) : (
                  <span className="text-[11px] xl:text-xs text-ink-2 leading-snug break-words">
                    «{t.source_quote}»
                  </span>
                )}
              </td>

              <td className="hidden xl:table-cell !py-2 !px-2 xl:!px-3.5 align-top font-mono text-xs text-ink-2 whitespace-nowrap">
                {extLabel}
              </td>

              <td className="!py-2 !px-2 xl:!px-3.5 align-top whitespace-nowrap">
                <Badge variant={stMeta.variant} className="text-[10px] xl:text-[11px] px-1.5 py-0.5">
                  {stMeta.label}
                </Badge>
              </td>

              {canReviewTerms && (
                <td className="!py-2 !px-2 xl:!px-3.5 align-top whitespace-nowrap">
                  <div className="flex items-center gap-1 flex-nowrap">
                    {t.status !== 'CONFIRMED' && (
                      <button
                        type="button"
                        disabled={termBusy}
                        onClick={() => confirmTermMutation.mutate(t.id)}
                        className="btn btn-primary px-2 py-1 text-[11px] leading-none whitespace-nowrap"
                      >
                        Xác nhận
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={termBusy}
                      onClick={() => openEditTermModal(t)}
                      className="px-1.5 py-1 text-[11px] leading-none font-mono rounded-sm border border-rule text-ink-2 hover:text-ink hover:border-ink-2 bg-transparent whitespace-nowrap transition-colors"
                    >
                      Sửa
                    </button>
                    {t.status !== 'REJECTED' && (
                      <button
                        type="button"
                        disabled={termBusy}
                        onClick={() => rejectTermMutation.mutate(t.id)}
                        className="px-1.5 py-1 text-[11px] leading-none font-mono rounded-sm border border-high/45 text-high hover:bg-high-soft/50 bg-transparent whitespace-nowrap transition-colors"
                      >
                        Từ chối
                      </button>
                    )}
                  </div>
                </td>
              )}
            </tr>
          )
        }

        return (
          <section className="card overflow-hidden" aria-label="Điều khoản đã rút">
            <div className="card-head flex-wrap gap-2">
              <div className="flex flex-wrap items-baseline gap-2.5">
                <h2 className="card-title">Điều khoản đã rút</h2>
                <span className="font-mono text-[11px] text-ink-3 tabular-nums">
                  {fmtNumber(pendingCount, 0)} chờ xác nhận · {fmtNumber(confirmedCount, 0)} đã xác
                  nhận
                  {rejectedCount > 0 ? ` · ${fmtNumber(rejectedCount, 0)} từ chối` : ''}
                </span>
              </div>

              {canReviewTerms && pendingCount > 0 && (
                <button
                  type="button"
                  disabled={termBusy}
                  onClick={() => setConfirmAllOpen(true)}
                  className="btn btn-primary btn-sm"
                >
                  Xác nhận tất cả ({fmtNumber(pendingCount, 0)})
                </button>
              )}
            </div>

            {loadingTerms ? (
              <div className="p-5 flex items-center gap-2 text-xs font-mono text-ink-2">
                <Spinner size="sm" />
                <span>Đang tải danh sách điều khoản đã rút…</span>
              </div>
            ) : allTerms.length === 0 ? (
              <div className="p-6 text-center text-xs text-ink-2">
                Chưa có điều khoản nào được rút cho hồ sơ này.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="ledger w-full">
                  <thead>
                    <tr>
                      <th className="!px-2 xl:!px-3.5">Loại điều khoản</th>
                      <th className="!px-2 xl:!px-3.5">Giá trị</th>
                      <th className="!px-2 xl:!px-3.5">Khoản</th>
                      <th className="!px-2 xl:!px-3.5">Trích nguồn</th>
                      <th className="hidden xl:table-cell !px-2 xl:!px-3.5">Cách rút</th>
                      <th className="!px-2 xl:!px-3.5">Trạng thái</th>
                      {canReviewTerms && <th className="!px-2 xl:!px-3.5">Thao tác</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {generalTerms.map((t) => renderTermRow(t, false))}

                    {priceTerms.length > 0 && (
                      <>
                        <tr className="bg-sunk/60">
                          <td colSpan={canReviewTerms ? 7 : 6} className="py-2.5 px-2 xl:px-3">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex flex-wrap items-baseline gap-2 text-xs">
                                <span className="font-semibold text-ink">
                                  Bảng giá trần (Phụ lục 01)
                                </span>
                                <span className="font-mono text-ink-2 tabular-nums">
                                  {fmtNumber(priceTerms.length, 0)} mặt hàng
                                </span>
                                <span className="font-mono text-[11px] text-ink-3 tabular-nums">
                                  ({fmtNumber(pricePending, 0)} chờ / {fmtNumber(priceConfirmed, 0)}{' '}
                                  đã xác nhận)
                                </span>
                              </div>
                              <button
                                type="button"
                                onClick={() => setPriceGroupOpen((v) => !v)}
                                aria-expanded={priceGroupOpen}
                                className="btn btn-ghost px-2.5 py-1 text-[11px]"
                              >
                                {priceGroupOpen ? 'Thu gọn' : `Mở rộng (${priceTerms.length} mặt hàng)`}
                              </button>
                            </div>
                          </td>
                        </tr>
                        {priceGroupOpen && priceTerms.map((t) => renderTermRow(t, true))}
                      </>
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        )
      })()}

      {/* Thân trang: các đoạn theo thứ tự, nhóm theo Điều */}
      <section className="space-y-5" aria-label="Nội dung điều khoản hợp đồng">
        {contract.chunks.length === 0 ? (
          <div className="card p-8 text-center text-xs text-ink-2">
            {isProcessing
              ? 'Hợp đồng đang được chia đoạn và nhúng văn bản. Trang sẽ tự cập nhật mỗi 2 giây…'
              : 'Chưa có đoạn nội dung nào cho hợp đồng này.'}
          </div>
        ) : (
          articleGroups.map((group, gIdx) => (
            <div key={`${group.key}-${gIdx}`} className="card overflow-hidden">
              <div className="card-head">
                <h2 className="card-title">{group.title}</h2>
                <span className="font-mono text-[11px] text-ink-3 tabular-nums">
                  {fmtNumber(group.chunks.length, 0)} đoạn
                </span>
              </div>

              <div className="divide-y divide-rule">
                {group.chunks.map((ch) => {
                  const clauseKey = (ch.clause_no || '').trim()
                  const supersededList = clauseKey ? supersededByClauseNo.get(clauseKey) ?? [] : []
                  const activeSuperseding = supersededList.filter((s) => s.status_code === 'ACTIVE')
                  const pendingSuperseding = supersededList.filter(
                    (s) => s.status_code === 'NOT_YET_EFFECTIVE'
                  )
                  const isSupersededActive = activeSuperseding.length > 0
                  const isHighlighted = highlightedChunkId === ch.id
                  const pageLabel = formatPageLabel(ch.page_start, ch.page_end)
                  const amendTargets = targetsByAmendChunk.get(ch.id) ?? []

                  return (
                    <article
                      key={ch.id}
                      id={`chunk-${ch.id}`}
                      className={`p-4 sm:p-5 space-y-2 transition-colors duration-300 ${
                        isHighlighted
                          ? 'bg-med-soft border-l-4 border-l-brand'
                          : isSupersededActive
                            ? 'bg-sunk/30'
                            : 'bg-card'
                      }`}
                    >
                      <div className="flex flex-wrap items-baseline justify-between gap-2 font-mono text-xs">
                        <div className="flex flex-wrap items-baseline gap-2">
                          <span className="font-bold text-brand">
                            {ch.clause_ref || (ch.clause_no ? `Khoản ${ch.clause_no}` : `Đoạn #${ch.ord}`)}
                          </span>
                          {amendTargets.length > 0 && contract.parent_contract_id && (
                            <Link
                              to={`/contracts/${contract.parent_contract_id}`}
                              className="text-[11px] text-ink-2 hover:text-brand hover:underline"
                            >
                              (Sửa {amendTargets.map((c) => `Khoản ${c}`).join(', ')})
                            </Link>
                          )}
                        </div>
                        <span className="text-ink-3 tabular-nums">
                          {pageLabel ? `${pageLabel} · ` : ''}Đoạn #{ch.ord}
                        </span>
                      </div>

                      <div
                        className={`text-sm leading-relaxed whitespace-pre-wrap ${
                          isSupersededActive
                            ? 'line-through text-ink-3 decoration-ink-3/70'
                            : 'text-ink'
                        }`}
                      >
                        {ch.text}
                      </div>

                      {/* Khoản bị phụ lục còn hiệu lực thay */}
                      {activeSuperseding.map((sc) => (
                        <div
                          key={`${sc.amendment_contract_id}-${sc.amendment_chunk_id}`}
                          className="pt-1 text-xs font-mono text-ink-2"
                        >
                          Đã sửa bởi{' '}
                          <Link
                            to={`/contracts/${sc.amendment_contract_id}#chunk-${sc.amendment_chunk_id}`}
                            className="font-semibold text-brand underline decoration-brand/60 underline-offset-2 hover:text-brand-hi"
                          >
                            {sc.amendment_contract_no}
                          </Link>{' '}
                          từ {fmtBizDate(sc.effective_from)}
                        </div>
                      ))}

                      {/* Khoản có phụ lục chưa hiệu lực */}
                      {pendingSuperseding.map((sc) => (
                        <div
                          key={`${sc.amendment_contract_id}-${sc.amendment_chunk_id}`}
                          className="pt-1 text-xs font-mono text-med"
                        >
                          Sẽ sửa từ {fmtBizDate(sc.effective_from)} theo{' '}
                          <Link
                            to={`/contracts/${sc.amendment_contract_id}#chunk-${sc.amendment_chunk_id}`}
                            className="font-semibold underline underline-offset-2 hover:text-ink"
                          >
                            {sc.amendment_contract_no}
                          </Link>
                        </div>
                      ))}
                    </article>
                  )
                })}
              </div>
            </div>
          ))
        )}
      </section>

      {/* Modal Xác nhận tất cả điều khoản PENDING (ADMIN, MANAGER) */}
      <Modal
        isOpen={confirmAllOpen}
        onClose={() => {
          if (!confirmAllMutation.isPending) setConfirmAllOpen(false)
        }}
        title="Xác nhận tất cả điều khoản?"
      >
        <div className="space-y-4">
          <p className="text-sm text-ink-2 leading-relaxed">
            Bạn sắp xác nhận toàn bộ{' '}
            <strong className="font-mono text-ink">
              {fmtNumber(termsData?.pending_count ?? 0, 0)} điều khoản chờ xác nhận
            </strong>{' '}
            của hồ sơ <strong className="font-mono text-ink">{contract.contract_no}</strong>. Các
            điều khoản đã xác nhận sẽ được dùng để đối chiếu tuân thủ và được ghi nhật ký từng dòng.
          </p>
          <div className="flex items-center justify-end gap-2 pt-3 border-t border-rule">
            <button
              type="button"
              onClick={() => setConfirmAllOpen(false)}
              disabled={confirmAllMutation.isPending}
              className="btn btn-ghost"
            >
              Hủy
            </button>
            <button
              type="button"
              onClick={() => confirmAllMutation.mutate()}
              disabled={confirmAllMutation.isPending}
              className="btn btn-primary"
            >
              {confirmAllMutation.isPending && <Spinner size="sm" />}
              <span>Xác nhận tất cả</span>
            </button>
          </div>
        </div>
      </Modal>

      {/* Modal Sửa điều khoản (ADMIN, MANAGER) */}
      <Modal
        isOpen={Boolean(editingTerm)}
        onClose={() => {
          if (!patchTermMutation.isPending) setEditingTerm(null)
        }}
        title={editingTerm ? `Sửa điều khoản: ${formatTermName(editingTerm)}` : 'Sửa điều khoản'}
      >
        {editingTerm && (
          <form
            onSubmit={(e) => {
              e.preventDefault()
              const parsedVal = Number(editTermVal.replace(',', '.'))
              if (!Number.isFinite(parsedVal) || parsedVal <= 0) {
                toast.error('Giá trị phải là số lớn hơn 0.')
                return
              }
              patchTermMutation.mutate({
                termId: editingTerm.id,
                value_num: parsedVal,
                unit: editTermUnit.trim() || editingTerm.unit,
                note: editTermNote.trim() ? editTermNote.trim() : null,
              })
            }}
            className="space-y-4"
          >
            <p className="text-xs text-ink-2 leading-relaxed">
              Trích nguồn: <span className="italic text-ink">«{editingTerm.source_quote}»</span>
            </p>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label htmlFor="edit-term-val" className="label">
                  Giá trị *
                </label>
                <input
                  id="edit-term-val"
                  type="text"
                  value={editTermVal}
                  onChange={(e) => setEditTermVal(e.target.value)}
                  className="field font-mono"
                  required
                />
              </div>
              <div>
                <label htmlFor="edit-term-unit" className="label">
                  Đơn vị *
                </label>
                <input
                  id="edit-term-unit"
                  type="text"
                  value={editTermUnit}
                  onChange={(e) => setEditTermUnit(e.target.value)}
                  className="field font-mono"
                  required
                />
              </div>
            </div>
            <div>
              <label htmlFor="edit-term-note" className="label">
                Ghi chú (tùy chọn)
              </label>
              <input
                id="edit-term-note"
                type="text"
                value={editTermNote}
                onChange={(e) => setEditTermNote(e.target.value)}
                placeholder="Lý do chỉnh sửa…"
                className="field"
              />
            </div>
            <p className="font-mono text-[11px] text-ink-3">
              Sau khi lưu, điều khoản chuyển sang cách rút Nhập tay và trạng thái Chờ xác nhận.
            </p>
            <div className="flex items-center justify-end gap-2 pt-3 border-t border-rule">
              <button
                type="button"
                onClick={() => setEditingTerm(null)}
                disabled={patchTermMutation.isPending}
                className="btn btn-ghost"
              >
                Hủy
              </button>
              <button
                type="submit"
                disabled={patchTermMutation.isPending}
                className="btn btn-primary"
              >
                {patchTermMutation.isPending && <Spinner size="sm" />}
                <span>Lưu điều khoản</span>
              </button>
            </div>
          </form>
        )}
      </Modal>

      {/* Modal Sửa hiệu lực (ADMIN) */}
      <Modal
        isOpen={editOpen}
        onClose={() => {
          if (!patchMutation.isPending) setEditOpen(false)
        }}
        title="Sửa số hợp đồng và thời gian hiệu lực"
      >
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (!editFrom) {
              toast.error('Cần nhập ngày bắt đầu hiệu lực.')
              return
            }
            if (editTo && editTo < editFrom) {
              toast.error('Ngày hết hiệu lực không được nhỏ hơn ngày bắt đầu hiệu lực.')
              return
            }
            patchMutation.mutate()
          }}
          className="space-y-4"
        >
          <div>
            <label htmlFor="patch-contract-no" className="label">
              Số hợp đồng
            </label>
            <input
              id="patch-contract-no"
              type="text"
              value={editNo}
              onChange={(e) => setEditNo(e.target.value)}
              className="field font-mono"
              required
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label htmlFor="patch-eff-from" className="label">
                Hiệu lực từ *
              </label>
              <input
                id="patch-eff-from"
                type="date"
                value={editFrom}
                onChange={(e) => setEditFrom(e.target.value)}
                className="field font-mono"
                required
              />
            </div>
            <div>
              <label htmlFor="patch-eff-to" className="label">
                Hiệu lực đến (để trống nếu không thời hạn)
              </label>
              <input
                id="patch-eff-to"
                type="date"
                value={editTo}
                onChange={(e) => setEditTo(e.target.value)}
                className="field font-mono"
              />
            </div>
          </div>

          <div className="flex items-center justify-end gap-2 pt-3 border-t border-rule">
            <button
              type="button"
              onClick={() => setEditOpen(false)}
              disabled={patchMutation.isPending}
              className="btn btn-ghost"
            >
              Hủy
            </button>
            <button
              type="submit"
              disabled={patchMutation.isPending}
              className="btn btn-primary"
            >
              {patchMutation.isPending && <Spinner size="sm" />}
              <span>Lưu thay đổi</span>
            </button>
          </div>
        </form>
      </Modal>

      {/* Modal Xác nhận ngừng sử dụng (ADMIN) */}
      <Modal
        isOpen={archiveOpen}
        onClose={() => {
          if (!archiveMutation.isPending) setArchiveOpen(false)
        }}
        title="Ngừng sử dụng hợp đồng?"
      >
        <div className="space-y-4">
          <p className="text-sm text-ink-2 leading-relaxed">
            Hợp đồng <strong className="font-mono text-ink">{contract.contract_no}</strong> sẽ
            được ẩn khỏi danh sách mặc định và không còn được tìm kiếm bởi Agent. Dữ liệu gốc vẫn
            được lưu giữ để đối chiếu kiểm toán.
          </p>
          <div className="flex items-center justify-end gap-2 pt-3 border-t border-rule">
            <button
              type="button"
              onClick={() => setArchiveOpen(false)}
              disabled={archiveMutation.isPending}
              className="btn btn-ghost"
            >
              Hủy
            </button>
            <button
              type="button"
              onClick={() => archiveMutation.mutate()}
              disabled={archiveMutation.isPending}
              className="btn btn-danger"
            >
              {archiveMutation.isPending && <Spinner size="sm" />}
              <span>Xác nhận ngừng sử dụng</span>
            </button>
          </div>
        </div>
      </Modal>

      {/* Modal Chọn khoản bị sửa cho phụ lục (ADMIN) */}
      <Modal
        isOpen={targetsOpen}
        onClose={() => {
          if (!targetsMutation.isPending) setTargetsOpen(false)
        }}
        title="Chọn khoản bị sửa"
        maxWidthClass="max-w-2xl"
      >
        <form onSubmit={handleSaveTargets} className="space-y-4">
          <p className="text-xs text-ink-2 leading-relaxed">
            Ghép từng khoản của hợp đồng gốc{' '}
            <strong className="font-mono text-ink">{contract.parent_contract_no}</strong> với đoạn
            tương ứng trong phụ lục{' '}
            <strong className="font-mono text-ink">{contract.contract_no}</strong>.
          </p>

          {loadingParent ? (
            <div className="flex items-center gap-2 text-xs font-mono text-ink-2 py-4">
              <Spinner size="sm" />
              <span>Đang tải danh sách khoản của hợp đồng gốc…</span>
            </div>
          ) : (
            <div className="space-y-3">
              {targetPairs.map((pair, idx) => (
                <div
                  key={idx}
                  className="p-3 bg-sunk/50 border border-rule rounded-sm space-y-2.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[11px] font-semibold text-ink-2">
                      Cặp ghép #{idx + 1}
                    </span>
                    {targetPairs.length > 1 && (
                      <button
                        type="button"
                        onClick={() =>
                          setTargetPairs((prev) => prev.filter((_, i) => i !== idx))
                        }
                        className="font-mono text-[11px] text-high hover:underline"
                      >
                        Xóa cặp
                      </button>
                    )}
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    <div>
                      <label className="label">Khoản của hợp đồng gốc</label>
                      {parentClauseOptions.length > 0 ? (
                        <select
                          value={pair.target_clause_no}
                          onChange={(e) => {
                            const val = e.target.value
                            setTargetPairs((prev) =>
                              prev.map((item, i) =>
                                i === idx ? { ...item, target_clause_no: val } : item
                              )
                            )
                          }}
                          className="field text-xs"
                          required
                        >
                          <option value="">-- Chọn khoản gốc --</option>
                          {parentClauseOptions.map((opt) => (
                            <option key={opt.clauseNo} value={opt.clauseNo}>
                              {opt.label}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <input
                          type="text"
                          value={pair.target_clause_no}
                          onChange={(e) => {
                            const val = e.target.value
                            setTargetPairs((prev) =>
                              prev.map((item, i) =>
                                i === idx ? { ...item, target_clause_no: val } : item
                              )
                            )
                          }}
                          placeholder="VD: 4.1"
                          className="field font-mono text-xs"
                          required
                        />
                      )}
                    </div>

                    <div>
                      <label className="label">Đoạn của phụ lục</label>
                      <select
                        value={pair.amendment_chunk_id}
                        onChange={(e) => {
                          const val = e.target.value
                          setTargetPairs((prev) =>
                            prev.map((item, i) =>
                              i === idx ? { ...item, amendment_chunk_id: val } : item
                            )
                          )
                        }}
                        className="field text-xs"
                        required
                      >
                        <option value="">-- Chọn đoạn phụ lục --</option>
                        {contract.chunks.map((ch) => {
                          const snip = ch.text.replace(/\s+/g, ' ').slice(0, 75)
                          return (
                            <option key={ch.id} value={String(ch.id)}>
                              Đoạn #{ch.ord} ({ch.clause_ref}) — {snip}
                              {ch.text.length > 75 ? '…' : ''}
                            </option>
                          )
                        })}
                      </select>
                    </div>
                  </div>
                </div>
              ))}

              <button
                type="button"
                onClick={() =>
                  setTargetPairs((prev) => [
                    ...prev,
                    {
                      target_clause_no: '',
                      amendment_chunk_id: contract.chunks[0] ? String(contract.chunks[0].id) : '',
                    },
                  ])
                }
                className="btn btn-ghost btn-sm"
              >
                + Thêm cặp ghép
              </button>
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-3 border-t border-rule">
            <button
              type="button"
              onClick={() => setTargetsOpen(false)}
              disabled={targetsMutation.isPending}
              className="btn btn-ghost"
            >
              Hủy
            </button>
            <button
              type="submit"
              disabled={targetsMutation.isPending || loadingParent}
              className="btn btn-primary"
            >
              {targetsMutation.isPending && <Spinner size="sm" />}
              <span>Lưu ghép khoản</span>
            </button>
          </div>
        </form>
      </Modal>
    </div>
  )
}

export default ContractDetail
