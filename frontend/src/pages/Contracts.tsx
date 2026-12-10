import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import * as contractsApi from '../api/contracts'
import Badge from '../components/Badge'
import ContractUploadModal from '../components/ContractUploadModal'
import PageHeader from '../components/PageHeader'
import Spinner from '../components/Spinner'
import { fmtBizDate, fmtNumber } from '../components/format'
import { useAuthStore } from '../store/authStore'
import type { Contract, ContractSearchResult } from '../types'

const POLL_INTERVAL_MS = 2000
const POLL_MAX_MS = 60_000

const DOC_TYPE_LABELS: Record<string, string> = {
  CONTRACT: 'Hợp đồng',
  AMENDMENT: 'Phụ lục sửa đổi',
}

function formatValidityRange(from: string | null, to: string | null): string {
  if (!from && !to) return '—'
  return `${fmtBizDate(from)} – ${to ? fmtBizDate(to) : 'Không thời hạn'}`
}

function renderSearchNotFoundReason(res: ContractSearchResult): string {
  const asOfVn = fmtBizDate(res.as_of)
  switch (res.reason) {
    case 'NO_ACTIVE_CONTRACT': {
      const supName = res.supplier?.name ? ` của ${res.supplier.name}` : ''
      const base = `Không có hợp đồng còn hiệu lực${supName} tại ngày ${asOfVn} (NO_ACTIVE_CONTRACT).`
      if (res.latest_contract) {
        const lc = res.latest_contract
        return `${base} Hợp đồng gần nhất: ${lc.contract_no} (${formatValidityRange(lc.effective_from, lc.effective_to)} · ${lc.status_label}).`
      }
      return base
    }
    case 'NO_RELEVANT_CLAUSE':
      return `Không tìm thấy điều khoản phù hợp trong hợp đồng còn hiệu lực tại ngày ${asOfVn} (NO_RELEVANT_CLAUSE).`
    case 'SUPPLIER_NOT_FOUND': {
      const extra =
        res.suggestions && res.suggestions.length > 0
          ? ` Gợi ý: ${res.suggestions.join(', ')}.`
          : ''
      return `Không tìm thấy nhà cung cấp "${res.supplier_query || ''}" (SUPPLIER_NOT_FOUND).${extra}`
    }
    case 'SUPPLIER_AMBIGUOUS': {
      const cands =
        res.candidates && res.candidates.length > 0
          ? ` Các nhà cung cấp khớp: ${res.candidates.map((c) => c.name).join(', ')}.`
          : ''
      return `Tên nhà cung cấp chưa rõ ràng (SUPPLIER_AMBIGUOUS).${cands}`
    }
    default:
      return res.reason || 'Không tìm thấy điều khoản phù hợp.'
  }
}

export const Contracts: React.FC = () => {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { user } = useAuthStore()
  const isAdmin = user?.role === 'ADMIN'

  // Bộ lọc danh sách
  const [filterSupplierId, setFilterSupplierId] = useState<string>('')
  const [includeArchived, setIncludeArchived] = useState<boolean>(false)
  const [uploadOpen, setUploadOpen] = useState<boolean>(false)

  // Trạng thái theo dõi nạp nền (mỗi 2s, tối đa 60s)
  const [pollingDeadline, setPollingDeadline] = useState<number>(0)
  const pollTimerRef = useRef<number | null>(null)

  // Ô tìm trong hợp đồng
  const [searchQuery, setSearchQuery] = useState<string>('')
  const [searchSupplier, setSearchSupplier] = useState<string>('')
  const [searchAsOf, setSearchAsOf] = useState<string>('')
  const [searching, setSearching] = useState<boolean>(false)
  const [searchError, setSearchError] = useState<string | null>(null)
  const [searchResult, setSearchResult] = useState<ContractSearchResult | null>(null)

  const { data: suppliers = [] } = useQuery({
    queryKey: ['suppliers'],
    queryFn: contractsApi.listSuppliers,
  })

  const {
    data: listData,
    isLoading,
    isError,
    refetch,
  } = useQuery({
    queryKey: ['contracts', filterSupplierId, includeArchived],
    queryFn: () =>
      contractsApi.list({
        supplier_id: filterSupplierId ? Number(filterSupplierId) : undefined,
        include_archived: includeArchived,
      }),
  })

  const businessDate = listData?.business_date || ''
  const rawItems = listData?.items ?? []

  // Khởi tạo ngày áp dụng tìm kiếm theo ngày nghiệp vụ
  useEffect(() => {
    if (businessDate && !searchAsOf) {
      setSearchAsOf(businessDate)
    }
  }, [businessDate, searchAsOf])

  // Sắp xếp danh sách: hợp đồng gốc trước, phụ lục thụt vào ngay dưới hợp đồng gốc
  const displayRows = useMemo(() => {
    const rows: Array<{ contract: Contract; isChild: boolean }> = []
    const parentIds = new Set<number>()
    const emittedAmendmentIds = new Set<number>()

    for (const item of rawItems) {
      if (item.doc_type === 'CONTRACT') {
        parentIds.add(item.id)
        rows.push({ contract: item, isChild: false })
        const kids = item.amendments ?? []
        for (const kid of kids) {
          emittedAmendmentIds.add(kid.id)
          rows.push({ contract: kid, isChild: true })
        }
      }
    }

    // Phụ lục mồ côi (ví dụ hợp đồng gốc đã ẩn vì ngừng dùng)
    for (const item of rawItems) {
      if (item.doc_type === 'AMENDMENT' && !emittedAmendmentIds.has(item.id)) {
        rows.push({
          contract: item,
          isChild: Boolean(item.parent_contract_id && parentIds.has(item.parent_contract_id)),
        })
      }
    }
    return rows
  }, [rawItems])

  const hasProcessingRow = useMemo(
    () =>
      rawItems.some(
        (c) => c.ingest_status === 'PENDING' || c.ingest_status === 'PROCESSING'
      ),
    [rawItems]
  )

  // Tự động hỏi lại mỗi 2 giây, tối đa 60 giây sau khi tải lên hoặc khi có dòng đang xử lý
  useEffect(() => {
    if (pollTimerRef.current) {
      window.clearInterval(pollTimerRef.current)
      pollTimerRef.current = null
    }
    if (!hasProcessingRow && Date.now() >= pollingDeadline) {
      return
    }
    const deadline = pollingDeadline > Date.now() ? pollingDeadline : Date.now() + POLL_MAX_MS
    if (pollingDeadline <= Date.now() && hasProcessingRow) {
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
  }, [hasProcessingRow, pollingDeadline, refetch])

  const handleUploaded = (_contractId: number, contractNo: string) => {
    setUploadOpen(false)
    toast.success(`Đã lưu ${contractNo}. Hệ thống đang xử lý chia đoạn và nhúng văn bản…`)
    setPollingDeadline(Date.now() + POLL_MAX_MS)
    queryClient.invalidateQueries({ queryKey: ['contracts'] })
  }

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault()
    const q = searchQuery.trim()
    if (!q) {
      setSearchError('Vui lòng nhập câu hỏi hoặc từ khóa cần tìm.')
      return
    }
    setSearchError(null)
    setSearching(true)
    try {
      const res = await contractsApi.search({
        q,
        supplier: searchSupplier || undefined,
        as_of: searchAsOf || undefined,
        top_k: 5,
      })
      setSearchResult(res)
    } catch (err: any) {
      const detail = err?.response?.data?.detail || err?.message || 'Không thể tìm kiếm hợp đồng.'
      setSearchError(typeof detail === 'string' ? detail : JSON.stringify(detail))
      setSearchResult(null)
    } finally {
      setSearching(false)
    }
  }

  const renderIngestCell = (c: Contract) => {
    if (c.ingest_status === 'READY') {
      return <Badge variant="ready">Sẵn sàng</Badge>
    }
    if (c.ingest_status === 'FAILED') {
      return (
        <div className="space-y-0.5">
          <Badge variant="failed">Lỗi</Badge>
          {c.ingest_error && (
            <div
              className="text-[11px] text-high leading-snug max-w-[200px] line-clamp-2"
              title={c.ingest_error}
            >
              {c.ingest_error}
            </div>
          )}
        </div>
      )
    }
    return <Badge variant="processing">Đang xử lý</Badge>
  }

  const renderValidityBadge = (c: Contract) => {
    const code = (c.status_code || '').toLowerCase()
    const label = c.status_at_business_date || c.status_code
    return (
      <Badge variant={code} title={c.status_code}>
        {label}
      </Badge>
    )
  }

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow={
          businessDate
            ? `Hồ sơ pháp lý · Ngày nghiệp vụ ${fmtBizDate(businessDate)}`
            : 'Hồ sơ pháp lý · Hợp đồng & Phụ lục'
        }
        title="Hồ sơ hợp đồng"
        description="Quản lý hợp đồng cung ứng, phụ lục sửa đổi theo ngày nghiệp vụ và tra cứu nhanh điều khoản."
        actions={
          isAdmin ? (
            <button
              type="button"
              onClick={() => setUploadOpen(true)}
              className="btn btn-primary"
            >
              Tải lên hợp đồng
            </button>
          ) : undefined
        }
      />

      {/* Ô Tìm trong hợp đồng */}
      <section className="card" aria-label="Tìm trong hợp đồng">
        <div className="card-head">
          <h2 className="card-title">Tìm trong hợp đồng</h2>
          <span className="font-mono text-[11px] text-ink-3">
            Tìm kết hợp ngữ nghĩa + từ khóa theo hiệu lực tại ngày áp dụng
          </span>
        </div>

        <div className="p-4 sm:p-5 space-y-4">
          <form onSubmit={handleSearch} className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-12 gap-3 items-end">
            <div className="md:col-span-2 xl:col-span-5">
              <label htmlFor="contract-search-q" className="label">
                Câu hỏi / từ khóa
              </label>
              <input
                id="contract-search-q"
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="VD: Thời gian giao hàng hoặc phạt giao trễ là bao nhiêu?"
                className="field"
              />
            </div>

            <div className="xl:col-span-3">
              <label htmlFor="contract-search-supplier" className="label">
                Nhà cung cấp (tùy chọn)
              </label>
              <select
                id="contract-search-supplier"
                value={searchSupplier}
                onChange={(e) => setSearchSupplier(e.target.value)}
                className="field"
              >
                <option value="">Tất cả nhà cung cấp</option>
                {suppliers.map((s) => (
                  <option key={s.id} value={String(s.id)}>
                    {s.name}
                  </option>
                ))}
              </select>
            </div>

            <div className="xl:col-span-2">
              <label htmlFor="contract-search-asof" className="label">
                Ngày áp dụng
              </label>
              <input
                id="contract-search-asof"
                type="date"
                value={searchAsOf}
                onChange={(e) => setSearchAsOf(e.target.value)}
                className="field font-mono text-xs"
              />
            </div>

            <div className="md:col-span-2 xl:col-span-2 flex items-center gap-2">
              <button
                type="submit"
                disabled={searching}
                className="btn btn-primary w-full justify-center"
              >
                {searching && <Spinner size="sm" />}
                <span>{searching ? 'Đang tìm…' : 'Tìm kiếm'}</span>
              </button>
            </div>
          </form>

          {searchError && (
            <div
              role="alert"
              className="p-3 rounded-sm border border-high/50 bg-high-soft text-high text-xs"
            >
              {searchError}
            </div>
          )}

          {searchResult && (
            <div className="pt-3 border-t border-rule space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-xs text-ink-2">
                <span>
                  Kết quả tại ngày <strong>{fmtBizDate(searchResult.as_of)}</strong>
                  {searchResult.supplier ? ` · ${searchResult.supplier.name}` : ''}
                  {searchResult.found
                    ? ` · ${fmtNumber(searchResult.clauses.length, 0)} đoạn khớp`
                    : ''}
                </span>
                <button
                  type="button"
                  onClick={() => setSearchResult(null)}
                  className="text-ink-3 hover:text-ink underline"
                >
                  Đóng kết quả
                </button>
              </div>

              {!searchResult.found ? (
                <div
                  role="status"
                  data-testid="search-not-found"
                  className="p-3.5 rounded-sm border border-med/40 bg-med-soft text-ink text-xs leading-relaxed"
                >
                  {renderSearchNotFoundReason(searchResult)}
                </div>
              ) : (
                <ol className="divide-y divide-rule border border-rule rounded-sm bg-paper/45">
                  {searchResult.clauses.slice(0, 5).map((cl, idx) => (
                    <li key={`${cl.chunk_id}-${idx}`} className="p-3.5 space-y-1.5">
                      <div className="flex flex-wrap items-baseline justify-between gap-2">
                        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs">
                          <span className="font-mono font-bold text-brand">
                            {cl.clause_ref || (cl.clause_no ? `Khoản ${cl.clause_no}` : `Đoạn #${idx + 1}`)}
                          </span>
                          <span className="text-ink-3">·</span>
                          <span className="font-mono font-semibold text-ink">{cl.contract_no}</span>
                          {cl.page_start !== null && cl.page_start !== undefined && (
                            <>
                              <span className="text-ink-3">·</span>
                              <span className="font-mono text-ink-3">Trang {cl.page_start}</span>
                            </>
                          )}
                          <span className="text-ink-3">·</span>
                          <span className="text-ink-2">{cl.supplier_name}</span>
                        </div>

                        <Link
                          to={`/contracts/${cl.contract_id}#chunk-${cl.chunk_id}`}
                          className="font-mono text-xs font-semibold text-brand hover:underline whitespace-nowrap"
                        >
                          Mở đoạn →
                        </Link>
                      </div>

                      <p className="text-xs text-ink leading-relaxed whitespace-pre-wrap">
                        {cl.text}
                      </p>

                      {cl.supersedes && (
                        <div className="font-mono text-[11px] text-brand">
                          Đang thay thế Khoản {cl.supersedes.clause_no} của {cl.supersedes.contract_no}
                        </div>
                      )}
                      {cl.pending_amendment && (
                        <div className="font-mono text-[11px] text-med">
                          Sẽ sửa từ {fmtBizDate(cl.pending_amendment.effective_from)} theo{' '}
                          {cl.pending_amendment.contract_no}
                        </div>
                      )}
                    </li>
                  ))}
                </ol>
              )}
            </div>
          )}
        </div>
      </section>

      {/* Danh sách hợp đồng */}
      <section className="card overflow-hidden">
        <div className="card-head">
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-center gap-2">
              <label htmlFor="filter-supplier" className="text-xs font-semibold text-ink-2 whitespace-nowrap">
                Nhà cung cấp:
              </label>
              <select
                id="filter-supplier"
                value={filterSupplierId}
                onChange={(e) => setFilterSupplierId(e.target.value)}
                className="field py-1.5 text-xs w-auto min-w-[200px]"
              >
                <option value="">Tất cả nhà cung cấp</option>
                {suppliers.map((s) => (
                  <option key={s.id} value={String(s.id)}>
                    {s.name}
                  </option>
                ))}
              </select>
            </div>

            <label className="inline-flex items-center gap-2 text-xs text-ink cursor-pointer select-none">
              <input
                type="checkbox"
                checked={includeArchived}
                onChange={(e) => setIncludeArchived(e.target.checked)}
                className="accent-brand"
              />
              <span>Hiện cả hợp đồng đã ngừng dùng</span>
            </label>
          </div>

          <div className="font-mono text-xs text-ink-3 tabular-nums">
            {fmtNumber(displayRows.length, 0)} hồ sơ
            {hasProcessingRow ? ' · Đang tự cập nhật mỗi 2 giây' : ''}
          </div>
        </div>

        {isLoading ? (
          <div className="p-6 space-y-3" aria-live="polite">
            <div className="flex items-center gap-2 text-xs font-mono text-ink-2">
              <Spinner size="sm" />
              <span>Đang tải danh sách hợp đồng…</span>
            </div>
            {[1, 2, 3, 4].map((n) => (
              <div key={n} className="h-10 rounded-sm shimmer border border-rule/60" />
            ))}
          </div>
        ) : isError ? (
          <div className="p-8 text-center space-y-2 bg-high-soft/30">
            <p className="text-sm font-semibold text-high">
              Không thể tải danh sách hồ sơ hợp đồng.
            </p>
            <button type="button" onClick={() => refetch()} className="btn btn-ghost btn-sm">
              Thử tải lại
            </button>
          </div>
        ) : displayRows.length === 0 ? (
          <div className="p-10 text-center space-y-2">
            <p className="font-display text-base font-semibold text-ink">
              Chưa có hợp đồng nào khớp bộ lọc
            </p>
            <p className="text-xs text-ink-2">
              Thay đổi bộ lọc nhà cung cấp hoặc bật tùy chọn hiện hợp đồng đã ngừng dùng.
            </p>
          </div>
        ) : (
          <>
            {/* Mobile cards (< 768px) */}
            <div className="md:hidden divide-y divide-rule">
              {displayRows.map(({ contract: c, isChild }) => (
                <div
                  key={c.id}
                  onClick={() => navigate(`/contracts/${c.id}`)}
                  className={`p-4 space-y-2 cursor-pointer hover:bg-sunk/40 ${
                    isChild ? 'pl-8 bg-paper/50 border-l-2 border-l-brand/40' : ''
                  } ${c.archived_at ? 'opacity-70' : ''}`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="font-mono font-semibold text-sm text-brand break-all">
                        {isChild ? '↳ ' : ''}
                        {c.contract_no}
                      </div>
                      <div className="text-xs text-ink-2 mt-0.5">{c.supplier_name}</div>
                    </div>
                    {renderValidityBadge(c)}
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-mono text-ink-2">
                    <span>
                      {DOC_TYPE_LABELS[c.doc_type] || c.doc_type} ·{' '}
                      {c.chunk_count !== null ? `${fmtNumber(c.chunk_count, 0)} đoạn` : '—'}
                    </span>
                    <span>{formatValidityRange(c.effective_from, c.effective_to)}</span>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      {renderIngestCell(c)}
                      {c.archived_at && <Badge variant="archived">Ngừng dùng</Badge>}
                    </div>
                    <span className="font-mono text-[11px] text-ink-2 tabular-nums">
                      Điều khoản: {fmtNumber(c.terms_pending ?? 0, 0)} chờ /{' '}
                      {fmtNumber(c.terms_confirmed ?? 0, 0)} đã xác nhận
                    </span>
                  </div>
                </div>
              ))}
            </div>

            {/* Desktop & Tablet Table (>= 768px): cột phụ dùng breakpoint xl để không tràn ngang ở 1024px */}
            <div className="hidden md:block">
              <table className="ledger">
                <thead>
                  <tr>
                    <th className="px-1.5 xl:px-3">Nhà cung cấp</th>
                    <th className="px-1.5 xl:px-3">Số hợp đồng</th>
                    <th className="hidden xl:table-cell">Loại</th>
                    <th className="px-1.5 xl:px-3">Hiệu lực</th>
                    <th className="px-1.5 xl:px-3 text-center">Trạng thái</th>
                    <th className="px-1.5 xl:px-3">Điều khoản</th>
                    <th className="hidden xl:table-cell text-right">Số đoạn</th>
                    <th className="hidden xl:table-cell px-2 xl:px-3">Xử lý</th>
                  </tr>
                </thead>
                <tbody>
                  {displayRows.map(({ contract: c, isChild }) => {
                    const typeLabel = DOC_TYPE_LABELS[c.doc_type] || c.doc_type
                    const pendingCnt = c.terms_pending ?? 0
                    const confirmedCnt = c.terms_confirmed ?? 0
                    return (
                      <tr
                        key={c.id}
                        onClick={() => navigate(`/contracts/${c.id}`)}
                        className={`cursor-pointer ${
                          isChild ? 'bg-paper/55' : ''
                        } ${c.archived_at ? 'opacity-70' : ''}`}
                      >
                        <td className="py-2.5 px-1.5 xl:px-3 max-w-[130px] xl:max-w-[200px]">
                          <div className="text-xs xl:text-sm font-medium text-ink leading-snug">
                            {c.supplier_name}
                          </div>
                          <div className="xl:hidden font-mono text-[10px] text-ink-3 mt-0.5 tabular-nums">
                            {typeLabel} ·{' '}
                            {c.chunk_count !== null ? `${fmtNumber(c.chunk_count, 0)} đoạn` : '—'}
                          </div>
                        </td>

                        <td
                          className={`py-2.5 px-1.5 xl:px-3 font-mono text-[11px] xl:text-sm max-w-[145px] xl:max-w-none ${
                            isChild ? 'pl-4 xl:pl-7' : ''
                          }`}
                        >
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Link
                              to={`/contracts/${c.id}`}
                              onClick={(e) => e.stopPropagation()}
                              className="font-semibold text-brand hover:underline break-all xl:break-words"
                            >
                              {isChild ? '↳ ' : ''}
                              {c.contract_no}
                            </Link>
                            {c.archived_at && <Badge variant="archived">Ngừng dùng</Badge>}
                          </div>
                        </td>

                        <td className="hidden xl:table-cell whitespace-nowrap text-xs text-ink-2">
                          {typeLabel}
                        </td>

                        <td className="py-2.5 px-1.5 xl:px-3 font-mono text-[11px] xl:text-xs text-ink-2 whitespace-nowrap tabular-nums">
                          {formatValidityRange(c.effective_from, c.effective_to)}
                        </td>

                        <td className="py-2.5 px-1.5 xl:px-3 text-center whitespace-nowrap">
                          <div className="flex flex-col items-center gap-1">
                            {renderValidityBadge(c)}
                            <div className="xl:hidden">{renderIngestCell(c)}</div>
                          </div>
                        </td>

                        <td className="py-2.5 px-1.5 xl:px-3 font-mono text-[11px] xl:text-xs tabular-nums leading-snug whitespace-nowrap">
                          <div className={pendingCnt > 0 ? 'font-semibold text-med' : 'text-ink-2'}>
                            {fmtNumber(pendingCnt, 0)} chờ
                          </div>
                          <div className={confirmedCnt > 0 ? 'font-semibold text-low' : 'text-ink-3'}>
                            {fmtNumber(confirmedCnt, 0)} đã xác nhận
                          </div>
                        </td>

                        <td className="hidden xl:table-cell text-right font-mono text-xs text-ink tabular-nums whitespace-nowrap">
                          {c.chunk_count !== null ? fmtNumber(c.chunk_count, 0) : '—'}
                        </td>

                        <td className="hidden xl:table-cell py-2.5 px-2 xl:px-3">{renderIngestCell(c)}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>

      {isAdmin && (
        <ContractUploadModal
          isOpen={uploadOpen}
          onClose={() => setUploadOpen(false)}
          suppliers={suppliers}
          contracts={rawItems}
          defaultEffectiveFrom={businessDate}
          onUploaded={handleUploaded}
        />
      )}
    </div>
  )
}

export default Contracts
