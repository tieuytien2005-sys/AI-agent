import React, { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { AlertTriangle, Bot, Eye, FileStack, LayoutDashboard, Send } from 'lucide-react'
import {
  getRecommendationAcceptanceStats,
  getRequests,
  submitRequest,
} from '../api/requests'
import Badge from '../components/Badge'
import Modal from '../components/Modal'
import Money from '../components/Money.tsx'
import PageHeader from '../components/PageHeader'
import Spinner from '../components/Spinner'
import { fmtAuditTime, fmtCleanPercent } from '../components/format'
import { useAuthStore } from '../store/authStore'
import type { PurchaseRequest } from '../types'

const PAGE_SIZE = 15

const TABS = [
  { key: 'ALL', label: 'Tất cả' },
  { key: 'DRAFT', label: 'Nháp' },
  { key: 'PENDING_APPROVAL', label: 'Chờ duyệt' },
  { key: 'APPROVED', label: 'Đã duyệt' },
  { key: 'REJECTED', label: 'Từ chối' },
] as const

const EMPTY_TAB_MESSAGES: Record<string, { title: string; hint: string }> = {
  ALL: {
    title: 'Chưa có phiếu đề xuất mua hàng nào trong sổ cái',
    hint: 'Hãy quét cảnh báo tại Sổ cái tồn kho hoặc giao lệnh cho AI Agent để khởi tạo phiếu đề xuất nháp đầu tiên.',
  },
  DRAFT: {
    title: 'Không có phiếu nào đang ở trạng thái Nháp',
    hint: 'Khi AI Agent phân tích xong một SKU có rủi ro đứt hàng, phiếu đề xuất mới sẽ xuất hiện tại mục Nháp này.',
  },
  PENDING_APPROVAL: {
    title: 'Không có phiếu nào đang chờ phê duyệt',
    hint: 'Nhân viên mua hàng có thể nộp duyệt các phiếu ở mục Nháp để chuyển hồ sơ sang trạng thái Chờ duyệt.',
  },
  APPROVED: {
    title: 'Chưa có phiếu đề xuất nào được phê duyệt',
    hint: 'Quản lý (MANAGER / ADMIN) mở chi tiết phiếu Chờ duyệt để đối chiếu 3 nhà cung cấp và đóng dấu phê duyệt.',
  },
  REJECTED: {
    title: 'Không có phiếu đề xuất nào bị từ chối',
    hint: 'Các phiếu bị từ chối kèm lý do kiểm toán sẽ được lưu trữ tại ngăn hồ sơ này.',
  },
}

const PRE_UPDATE_TITLE =
  'Phiếu tạo trước khi hệ thống dùng ngày nghiệp vụ; ngày giao tính theo giờ thật'

function isPreUpdateAgentRequest(req: PurchaseRequest): boolean {
  if (req.code.startsWith('PR-T-')) return false
  return Boolean(req.created_by_run_id) && !req.business_date
}

function extractSkuFromRequest(req: PurchaseRequest): string {
  if (req.lines && req.lines.length > 0 && req.lines[0].sku_code) {
    return req.lines[0].sku_code
  }
  const match = req.summary?.match(/\b(FOODS|HOBBIES|HOUSEHOLD)_[0-9]+_[0-9]+\b/i)
  if (match) return match[0].toUpperCase()
  return 'FOODS_3_795'
}

function formatDateTime(iso: string): string {
  return fmtAuditTime(iso)
}

export const Requests: React.FC = () => {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { user } = useAuthStore()

  const [activeTab, setActiveTab] = useState<string>('ALL')
  const [page, setPage] = useState<number>(1)
  const [submittingId, setSubmittingId] = useState<number | null>(null)
  const [reasonsModalOpen, setReasonsModalOpen] = useState<boolean>(false)

  const canViewAcceptanceStats = user?.role === 'ADMIN' || user?.role === 'MANAGER'

  const { data: acceptanceStats } = useQuery({
    queryKey: ['recommendation-acceptance'],
    queryFn: getRecommendationAcceptanceStats,
    enabled: canViewAcceptanceStats,
  })

  const { data: allRequests = [] } = useQuery({
    queryKey: ['requests', 'ALL'],
    queryFn: async () => {
      const res = await getRequests()
      return res.data
    },
  })

  const {
    data: requests = [],
    isLoading,
    isError,
  } = useQuery({
    queryKey: ['requests', activeTab],
    queryFn: async () => {
      const statusParam = activeTab === 'ALL' ? undefined : activeTab
      const res = await getRequests(statusParam)
      return res.data
    },
  })

  const tabCounts = useMemo(() => {
    const source = allRequests.length > 0 ? allRequests : requests
    const counts: Record<string, number> = {
      ALL: source.length,
      DRAFT: 0,
      PENDING_APPROVAL: 0,
      APPROVED: 0,
      REJECTED: 0,
    }
    source.forEach((r) => {
      if (counts[r.status] !== undefined) {
        counts[r.status] += 1
      }
    })
    if (activeTab !== 'ALL' && requests.length > 0) {
      counts[activeTab] = requests.length
    }
    return counts
  }, [allRequests, requests, activeTab])

  const totalPages = Math.max(1, Math.ceil(requests.length / PAGE_SIZE))
  const currentPage = Math.min(page, totalPages)
  const pagedRequests = useMemo(() => {
    const start = (currentPage - 1) * PAGE_SIZE
    return requests.slice(start, start + PAGE_SIZE)
  }, [requests, currentPage])

  const submitMutation = useMutation({
    mutationFn: (id: number) => submitRequest(id),
    onMutate: (id) => setSubmittingId(id),
    onSuccess: () => {
      toast.success('Đã nộp duyệt phiếu đề xuất thành công!')
      queryClient.invalidateQueries({ queryKey: ['requests'] })
    },
    onError: (err: any) => {
      const detail = err?.response?.data?.detail || 'Không thể nộp duyệt phiếu đề xuất.'
      toast.error(typeof detail === 'string' ? detail : 'Có lỗi xảy ra khi nộp duyệt!')
    },
    onSettled: () => setSubmittingId(null),
  })

  const canSubmit = user?.role === 'PURCHASER' || user?.role === 'MANAGER' || user?.role === 'ADMIN'

  const handleRowSubmit = (e: React.MouseEvent, id: number) => {
    e.stopPropagation()
    submitMutation.mutate(id)
  }

  const emptyMeta = EMPTY_TAB_MESSAGES[activeTab] || EMPTY_TAB_MESSAGES.ALL

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Sổ cái phiếu đề xuất mua hàng · Human-in-the-loop"
        title="Hồ sơ phiếu đề xuất mua hàng"
        description="Quản lý vòng đời phê duyệt phiếu từ trạng thái Nháp do AI tạo đến khi Quản lý đóng dấu Đã duyệt."
      />

      {/* F5: Tỉ lệ giữ khuyến nghị của Agent (chỉ ADMIN / MANAGER) */}
      {canViewAcceptanceStats && acceptanceStats && (
        <div className="px-4 py-2.5 card text-xs font-mono flex flex-wrap items-center justify-between gap-2">
          {acceptanceStats.total_approved_with_snapshot > 0 ? (
            <button
              type="button"
              onClick={() => setReasonsModalOpen(true)}
              className="text-left text-ink hover:text-brand underline underline-offset-2 tabular-nums"
            >
              Phiếu đã duyệt giữ khuyến nghị của Agent:{' '}
              <strong>
                {acceptanceStats.kept_count}/{acceptanceStats.total_approved_with_snapshot} (
                {fmtCleanPercent((acceptanceStats.acceptance_rate ?? 0) * 100)})
              </strong>
            </button>
          ) : (
            <span className="text-ink-2">
              Chưa có phiếu đã duyệt có ảnh chụp phương án
            </span>
          )}
          {acceptanceStats.total_approved_with_snapshot > 0 && (
            <button
              type="button"
              onClick={() => setReasonsModalOpen(true)}
              className="text-[11px] text-brand hover:underline"
            >
              Xem lý do đổi ({acceptanceStats.change_reasons.length})
            </button>
          )}
        </div>
      )}

      {/* Folder-style Tabs + Ledger Card */}
      <div>
        <div
          className="flex flex-wrap items-end gap-1.5 border-b-2 border-rule px-1"
          role="tablist"
          aria-label="Lọc phiếu theo trạng thái"
        >
          {TABS.map((tab) => {
            const active = activeTab === tab.key
            const count = tabCounts[tab.key]
            return (
              <button
                key={tab.key}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => {
                  setActiveTab(tab.key)
                  setPage(1)
                }}
                className={`px-4 py-2 text-xs font-semibold rounded-t-sm border-t border-l border-r transition-colors -mb-[2px] ${active
                  ? 'bg-card text-brand border-rule border-b-2 border-b-card font-bold'
                  : 'bg-sunk/60 text-ink-2 border-rule/70 hover:bg-sunk hover:text-ink'
                  }`}
              >
                <span>{tab.label}</span>
                {count !== undefined && (
                  <span className="font-mono text-[11px] text-ink-3 tabular-nums">
                    {' '}
                    · {count}
                  </span>
                )}
              </button>
            )
          })}
        </div>

        <section className="card rounded-tl-none border-t-0 overflow-hidden">
          {isLoading ? (
            <div className="p-6 space-y-3" aria-live="polite">
              <div className="flex items-center gap-2.5 text-xs font-mono text-ink-2">
                <Spinner size="sm" />
                <span>Đang tải hồ sơ phiếu đề xuất…</span>
              </div>
              {[1, 2, 3].map((n) => (
                <div key={n} className="h-10 rounded-sm shimmer border border-rule/60" />
              ))}
            </div>
          ) : isError ? (
            <div className="p-8 text-center space-y-2 bg-high-soft/30">
              <AlertTriangle className="w-6 h-6 text-high mx-auto" />
              <p className="text-sm font-semibold text-high">
                Không thể tải danh sách phiếu đề xuất mua hàng.
              </p>
              <p className="text-xs text-ink-2">
                Vui lòng kiểm tra kết nối tới máy chủ FastAPI và thử tải lại trang.
              </p>
            </div>
          ) : requests.length === 0 ? (
            <div className="p-10 text-center space-y-4">
              <FileStack className="w-7 h-7 text-ink-3 mx-auto" />
              <div className="space-y-1 max-w-md mx-auto">
                <p className="font-display text-base font-semibold text-ink">{emptyMeta.title}</p>
                <p className="text-xs text-ink-2 leading-relaxed">{emptyMeta.hint}</p>
              </div>
              <div className="flex flex-wrap items-center justify-center gap-2.5">
                <button
                  type="button"
                  onClick={() => navigate('/dashboard')}
                  className="btn btn-ghost btn-sm"
                >
                  <LayoutDashboard className="w-3.5 h-3.5" />
                  <span>Mở Sổ cái tồn kho</span>
                </button>
                <button
                  type="button"
                  onClick={() => navigate('/agent')}
                  className="btn btn-primary btn-sm"
                >
                  <Bot className="w-3.5 h-3.5" />
                  <span>Tới Bàn điều phối Agent</span>
                </button>
              </div>
            </div>
          ) : (
            <>
              {/* 1. Mobile Card List (< 768px) */}
              <div className="md:hidden divide-y divide-rule">
                {pagedRequests.map((req) => {
                  const sku = extractSkuFromRequest(req)
                  const isDraft = req.status === 'DRAFT'
                  const isSubmittingThis = submittingId === req.id
                  const isTestPr = req.code.startsWith('PR-T-')
                  const isPreUpdate = isPreUpdateAgentRequest(req)

                  return (
                    <div
                      key={req.id}
                      onClick={() => navigate(`/requests/${req.id}`)}
                      className="p-4 space-y-2.5 cursor-pointer hover:bg-sunk/40"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="font-mono font-semibold text-sm text-brand">
                            {req.code}
                            {isTestPr && (
                              <span className="ml-1.5 px-1.5 py-0.5 text-[10px] font-mono font-normal text-ink-3 bg-sunk border border-rule rounded-sm">
                                Thử nghiệm
                              </span>
                            )}
                            {isPreUpdate && (
                              <span
                                title={PRE_UPDATE_TITLE}
                                className="ml-1.5 px-1.5 py-0.5 text-[10px] font-mono font-normal text-ink-3 bg-sunk border border-rule rounded-sm"
                              >
                                Trước cập nhật
                              </span>
                            )}
                          </div>
                          <div className="font-mono text-[11px] text-ink-3 tabular-nums mt-0.5">
                            {formatDateTime(req.created_at)}
                          </div>
                        </div>
                        <Badge variant={req.status.toLowerCase()} title={req.status}>
                          {req.status}
                        </Badge>
                      </div>

                      <div>
                        <div className="font-mono text-xs font-semibold text-ink">{sku}</div>
                        {req.summary && (
                          <div className="text-xs text-ink-2 line-clamp-1 mt-0.5">
                            {req.summary}
                          </div>
                        )}
                      </div>

                      <div className="flex items-center justify-between gap-2 pt-1">
                        <Money
                          value={req.total_value}
                          currency={req.currency}
                          className="font-semibold text-ink"
                        />
                        <div className="flex items-center gap-2">
                          {isDraft && canSubmit && (
                            <button
                              type="button"
                              onClick={(e) => handleRowSubmit(e, req.id)}
                              disabled={isSubmittingThis}
                              className="btn btn-ghost btn-sm border-brand text-brand hover:bg-brand-soft/45"
                            >
                              {isSubmittingThis ? <Spinner size="sm" /> : <Send className="w-3 h-3" />}
                              <span>Nộp duyệt</span>
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation()
                              navigate(`/requests/${req.id}`)
                            }}
                            className="btn btn-ghost btn-sm"
                          >
                            <span>Chi tiết</span>
                          </button>
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>

              {/* 2. Compact 5-Column Table for md to <xl (768px - 1279px, no horizontal scroll at 1024px) */}
              <div className="hidden md:block xl:hidden">
                <table className="ledger">
                  <thead>
                    <tr>
                      <th className="px-2.5">Mã phiếu</th>
                      <th className="px-2.5">Mặt hàng</th>
                      <th className="px-2.5 text-right">Giá trị</th>
                      <th className="px-2.5 text-center">Trạng thái</th>
                      <th className="px-2.5 text-right">Hành động</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pagedRequests.map((req) => {
                      const sku = extractSkuFromRequest(req)
                      const isDraft = req.status === 'DRAFT'
                      const isSubmittingThis = submittingId === req.id
                      const isTestPr = req.code.startsWith('PR-T-')
                      const isPreUpdate = isPreUpdateAgentRequest(req)

                      return (
                        <tr
                          key={req.id}
                          onClick={() => navigate(`/requests/${req.id}`)}
                          className="cursor-pointer"
                        >
                          <td className="py-2.5 px-2.5 whitespace-nowrap">
                            <div className="font-mono font-semibold text-brand">{req.code}</div>
                            <div className="mt-0.5 flex flex-wrap items-center gap-1.5 font-mono text-[11px] text-ink-3 tabular-nums">
                              <span>{formatDateTime(req.created_at)}</span>
                              {isTestPr && (
                                <span className="px-1 py-0.2 text-[10px] font-mono font-normal text-ink-3 bg-sunk border border-rule rounded-sm">
                                  Thử nghiệm
                                </span>
                              )}
                              {isPreUpdate && (
                                <span
                                  title={PRE_UPDATE_TITLE}
                                  className="px-1 py-0.2 text-[10px] font-mono font-normal text-ink-3 bg-sunk border border-rule rounded-sm"
                                >
                                  Trước cập nhật
                                </span>
                              )}
                            </div>
                          </td>
                          <td className="py-2.5 px-2.5 max-w-[160px]">
                            <div className="font-mono font-semibold text-ink truncate">{sku}</div>
                            {req.summary && (
                              <div className="text-xs text-ink-2 line-clamp-1 mt-0.5">
                                {req.summary}
                              </div>
                            )}
                          </td>
                          <td className="py-2.5 px-2.5 text-right whitespace-nowrap">
                            <Money
                              value={req.total_value}
                              currency={req.currency}
                              className="font-semibold text-ink justify-end"
                            />
                          </td>
                          <td className="py-2.5 px-2.5 text-center whitespace-nowrap">
                            <Badge variant={req.status.toLowerCase()} title={req.status}>
                              {req.status}
                            </Badge>
                          </td>
                          <td className="py-2.5 px-2.5 text-right whitespace-nowrap">
                            {isDraft && canSubmit ? (
                              <button
                                type="button"
                                onClick={(e) => handleRowSubmit(e, req.id)}
                                disabled={isSubmittingThis}
                                className="btn btn-ghost btn-sm border-brand text-brand hover:bg-brand-soft/45"
                              >
                                {isSubmittingThis ? (
                                  <Spinner size="sm" />
                                ) : (
                                  <Send className="w-3 h-3" />
                                )}
                                <span>Nộp duyệt</span>
                              </button>
                            ) : (
                              <span className="font-mono text-xs text-ink-3">Chi tiết →</span>
                            )}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>

              {/* 3. Full 6-Column Desktop Table (>= 1280px xl) */}
              <div className="hidden xl:block">
                <table className="ledger">
                  <thead>
                    <tr>
                      <th>Mã phiếu</th>
                      <th>Mặt hàng (SKU) &amp; Tóm tắt</th>
                      <th className="text-right">Tổng giá trị</th>
                      <th className="text-center">Trạng thái</th>
                      <th>Lập lúc</th>
                      <th className="text-right">Hành động</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pagedRequests.map((req) => {
                      const sku = extractSkuFromRequest(req)
                      const isDraft = req.status === 'DRAFT'
                      const isSubmittingThis = submittingId === req.id
                      const isTestPr = req.code.startsWith('PR-T-')
                      const isPreUpdate = isPreUpdateAgentRequest(req)

                      return (
                        <tr
                          key={req.id}
                          onClick={() => navigate(`/requests/${req.id}`)}
                          className="cursor-pointer"
                        >
                          <td className="font-mono font-semibold text-brand whitespace-nowrap">
                            <span>{req.code}</span>
                            {isTestPr && (
                              <span className="ml-2 px-1.5 py-0.5 text-[10px] font-mono font-normal text-ink-3 bg-sunk border border-rule rounded-sm">
                                Thử nghiệm
                              </span>
                            )}
                            {isPreUpdate && (
                              <span
                                title={PRE_UPDATE_TITLE}
                                className="ml-2 px-1.5 py-0.5 text-[10px] font-mono font-normal text-ink-3 bg-sunk border border-rule rounded-sm"
                              >
                                Trước cập nhật
                              </span>
                            )}
                          </td>
                          <td>
                            <div className="font-mono font-semibold text-ink">{sku}</div>
                            {req.summary && (
                              <div className="text-xs text-ink-2 line-clamp-1 max-w-md mt-0.5">
                                {req.summary}
                              </div>
                            )}
                          </td>
                          <td className="text-right whitespace-nowrap">
                            <Money
                              value={req.total_value}
                              currency={req.currency}
                              alignCodeColumn
                              className="font-semibold text-ink justify-end"
                            />
                          </td>
                          <td className="text-center whitespace-nowrap">
                            <Badge variant={req.status.toLowerCase()} title={req.status}>
                              {req.status}
                            </Badge>
                          </td>
                          <td className="font-mono text-xs text-ink-2 whitespace-nowrap tabular-nums">
                            {formatDateTime(req.created_at)}
                          </td>
                          <td className="text-right whitespace-nowrap">
                            <div className="inline-flex items-center justify-end gap-2">
                              {isDraft && canSubmit && (
                                <button
                                  type="button"
                                  onClick={(e) => handleRowSubmit(e, req.id)}
                                  disabled={isSubmittingThis}
                                  className="btn btn-ghost btn-sm border-brand text-brand hover:bg-brand-soft/45"
                                >
                                  {isSubmittingThis ? (
                                    <Spinner size="sm" />
                                  ) : (
                                    <Send className="w-3 h-3" />
                                  )}
                                  <span>Nộp duyệt</span>
                                </button>
                              )}
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation()
                                  navigate(`/requests/${req.id}`)
                                }}
                                className="btn btn-ghost btn-sm"
                              >
                                <Eye className="w-3.5 h-3.5" />
                                <span>Chi tiết</span>
                              </button>
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>

              {/* Client-side pagination footer (15 items per page) */}
              {requests.length > PAGE_SIZE && (
                <div className="px-4 py-3 border-t border-rule bg-sunk/40 flex flex-wrap items-center justify-between gap-3 text-xs font-mono text-ink-2">
                  <span className="tabular-nums">
                    Hiển thị {(currentPage - 1) * PAGE_SIZE + 1}–
                    {Math.min(currentPage * PAGE_SIZE, requests.length)} / {requests.length} phiếu
                  </span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={currentPage <= 1}
                      onClick={() => setPage((p) => Math.max(1, p - 1))}
                      className="btn btn-ghost btn-sm"
                    >
                      Trang trước
                    </button>
                    <span className="tabular-nums px-2">
                      Trang {currentPage} / {totalPages}
                    </span>
                    <button
                      type="button"
                      disabled={currentPage >= totalPages}
                      onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                      className="btn btn-ghost btn-sm"
                    >
                      Trang sau
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </section>
      </div>

      {/* F5: Modal danh sách lý do đổi phương án trên phiếu đã duyệt */}
      <Modal
        isOpen={reasonsModalOpen}
        onClose={() => setReasonsModalOpen(false)}
        title="Lý do đổi phương án trên các phiếu đã duyệt"
        maxWidthClass="max-w-2xl"
      >
        {!acceptanceStats || acceptanceStats.change_reasons.length === 0 ? (
          <p className="text-xs text-ink-2">
            Chưa có lần đổi phương án nào trên các phiếu đã duyệt.
          </p>
        ) : (
          <div className="divide-y divide-rule border border-rule rounded-sm">
            {acceptanceStats.change_reasons.map((chg) => (
              <div key={chg.id} className="p-3.5 space-y-1 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Link
                      to={`/requests/${chg.purchase_request_id}`}
                      onClick={() => setReasonsModalOpen(false)}
                      className="font-mono font-bold text-brand underline underline-offset-2"
                    >
                      {chg.request_code || `PR-#${chg.purchase_request_id}`}
                    </Link>
                    <span className="text-ink-2">
                      {chg.from_supplier_name} →{' '}
                      <strong className="text-ink">{chg.to_supplier_name}</strong>
                    </span>
                  </div>
                  <span className="font-mono text-[11px] text-ink-3 tabular-nums">
                    {fmtAuditTime(chg.changed_at)}
                  </span>
                </div>
                <div className="text-ink-2">
                  Người đổi:{' '}
                  <span className="font-mono text-ink">{chg.changed_by_email}</span>
                </div>
                <div className="text-ink-2 break-words">
                  Lý do: <span className="text-ink">{chg.reason}</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </Modal>
    </div>
  )
}

export default Requests
