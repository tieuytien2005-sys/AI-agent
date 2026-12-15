import React, { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import {
  createOrRotateStoreKey,
  listIngestBatches,
  listPipelineRuns,
  listStoreConnections,
  revokeStoreKey,
  sumStepTimingsMs,
  type IngestBatchItem,
  type PipelineRunItem,
  type StoreConnectionItem,
  type StoreKeyResult,
} from '../api/ingest'
import Badge from '../components/Badge'
import Modal from '../components/Modal'
import PageHeader from '../components/PageHeader'
import Spinner from '../components/Spinner'
import { fmtBizDate, fmtNumber, fmtVnTime } from '../components/format'

const STEP_LABELS: Record<string, string> = {
  refresh_before_ms: 'Cập nhật trạng thái chuỗi (trước)',
  evaluate_ms: 'Đánh giá điều kiện dự báo',
  forecast_ms: 'Chạy mô hình dự báo',
  refresh_after_ms: 'Cập nhật trạng thái chuỗi (sau)',
  alert_scan_ms: 'Quét cảnh báo tồn kho',
}

const SECTION_LABELS: Record<string, string> = {
  sales: 'Bán hàng',
  inventory: 'Tồn kho',
  receipts: 'Nhận hàng',
  header: 'Tiêu đề lô',
}

function renderStoreStatusBadge(store: StoreConnectionItem) {
  switch (store.status) {
    case 'ACTIVE':
      return (
        <Badge variant="ok" title="ACTIVE">
          Đang kết nối
        </Badge>
      )
    case 'LAGGING':
      return (
        <Badge variant="warn" title="LAGGING">
          Chậm dữ liệu {store.lag_days ?? 0} ngày
        </Badge>
      )
    case 'REVOKED':
      return (
        <Badge variant="blocked" title="REVOKED">
          Đã thu hồi
        </Badge>
      )
    default:
      return (
        <Badge variant="draft" title="NO_KEY">
          Chưa có khóa
        </Badge>
      )
  }
}

function renderDecisionBadge(decision: PipelineRunItem['forecast_decision']) {
  const key = String(decision || '').toUpperCase()
  if (key === 'RETRAIN') {
    return (
      <Badge variant="info" title="RETRAIN">
        Huấn luyện lại
      </Badge>
    )
  }
  if (key === 'SUPPLEMENT') {
    return (
      <Badge variant="ok" title="SUPPLEMENT">
        Dự báo bổ sung
      </Badge>
    )
  }
  if (key === 'SKIPPED') {
    return (
      <Badge variant="unchecked" title="SKIPPED">
        Bỏ qua
      </Badge>
    )
  }
  return <span className="font-mono text-xs text-ink-3">—</span>
}

function renderBatchStatusBadge(status: IngestBatchItem['status']) {
  const key = String(status || '').toUpperCase()
  if (key === 'ACCEPTED') {
    return (
      <Badge variant="ok" title="ACCEPTED">
        Đã nhận
      </Badge>
    )
  }
  if (key === 'DUPLICATE') {
    return (
      <Badge variant="unchecked" title="DUPLICATE">
        Gửi trùng, bỏ qua
      </Badge>
    )
  }
  if (key === 'REJECTED') {
    return (
      <Badge variant="rejected" title="REJECTED">
        Bị từ chối
      </Badge>
    )
  }
  return <Badge variant="draft">{status}</Badge>
}

function extractApiError(err: any, fallback: string): string {
  const detail = err?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail
  if (detail && typeof detail.message === 'string') return detail.message
  if (typeof err?.message === 'string' && err.message.trim()) return err.message
  return fallback
}

export const StoreConnections: React.FC = () => {
  const queryClient = useQueryClient()
  const [storeFilter, setStoreFilter] = useState<string>('')
  const [createdKey, setCreatedKey] = useState<StoreKeyResult | null>(null)
  const [revokeTarget, setRevokeTarget] = useState<string | null>(null)
  const [expandedRunId, setExpandedRunId] = useState<number | null>(null)
  const [expandedBatchId, setExpandedBatchId] = useState<number | null>(null)

  const storesQuery = useQuery({
    queryKey: ['ingest-stores'],
    queryFn: listStoreConnections,
    refetchInterval: (query) => (query.state.data?.enabled === false ? false : 10_000),
    refetchIntervalInBackground: false,
  })

  const isDisabled = storesQuery.data?.enabled === false
  const isEnabled = storesQuery.data?.enabled === true

  const runsQuery = useQuery({
    queryKey: ['ingest-pipeline-runs', 20],
    queryFn: () => listPipelineRuns(20),
    enabled: isEnabled,
    refetchInterval: 10_000,
    refetchIntervalInBackground: false,
  })

  const batchesQuery = useQuery({
    queryKey: ['ingest-batches', storeFilter, 50],
    queryFn: () => listIngestBatches({ store: storeFilter || undefined, limit: 50 }),
    enabled: isEnabled,
    refetchInterval: 10_000,
    refetchIntervalInBackground: false,
  })

  const keyMutation = useMutation({
    mutationFn: (storeCode: string) => createOrRotateStoreKey(storeCode),
    onSuccess: (data) => {
      setCreatedKey(data)
      queryClient.invalidateQueries({ queryKey: ['ingest-stores'] })
      toast.success(
        data.rotated
          ? `Đã đổi khóa API cho cửa hàng ${data.store_code}.`
          : `Đã tạo khóa API cho cửa hàng ${data.store_code}.`
      )
    },
    onError: (err: any) => {
      toast.error(extractApiError(err, 'Không thể tạo khóa cho cửa hàng.'))
    },
  })

  const revokeMutation = useMutation({
    mutationFn: (storeCode: string) => revokeStoreKey(storeCode),
    onSuccess: (data) => {
      setRevokeTarget(null)
      queryClient.invalidateQueries({ queryKey: ['ingest-stores'] })
      toast.success(`Đã thu hồi khóa của cửa hàng ${data.store_code}.`)
    },
    onError: (err: any) => {
      toast.error(extractApiError(err, 'Không thể thu hồi khóa cửa hàng.'))
    },
  })

  const stores = storesQuery.data?.items ?? []
  const runs = runsQuery.data?.items ?? []
  const batches = batchesQuery.data?.items ?? []

  const storeOptions = useMemo(() => stores.map((s) => s.store_code), [stores])

  const handleCopyKey = async () => {
    if (!createdKey?.api_key) return
    try {
      await navigator.clipboard.writeText(createdKey.api_key)
      toast.success('Đã sao chép khóa API vào bộ nhớ tạm.')
    } catch {
      toast.error('Trình duyệt không cho phép sao chép tự động; hãy chọn và copy thủ công.')
    }
  }

  const handleCloseKeyModal = () => {
    setCreatedKey(null)
  }

  const handleRefreshAll = () => {
    queryClient.invalidateQueries({ queryKey: ['ingest-stores'] })
    queryClient.invalidateQueries({ queryKey: ['ingest-pipeline-runs'] })
    queryClient.invalidateQueries({ queryKey: ['ingest-batches'] })
  }

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Quản trị tích hợp điểm bán · Chỉ ADMIN"
        title="Kết nối cửa hàng"
        description="Quản lý khóa API từng cửa hàng, theo dõi lượt xử lý dự báo tự động và nhật ký lô dữ liệu nhận về (tự làm mới mỗi 10 giây)."
        actions={
          !isDisabled ? (
            <button
              type="button"
              onClick={handleRefreshAll}
              disabled={storesQuery.isFetching || runsQuery.isFetching || batchesQuery.isFetching}
              className="btn btn-ghost"
            >
              <span>Làm mới</span>
            </button>
          ) : undefined
        }
      />

      {storesQuery.isLoading ? (
        <div className="card p-10 flex items-center justify-center gap-2.5 text-xs font-mono text-ink-2">
          <Spinner size="sm" />
          <span>Đang kiểm tra trạng thái kết nối cửa hàng…</span>
        </div>
      ) : storesQuery.isError ? (
        <div
          role="alert"
          className="card p-5 border-high/40 bg-high-soft/50 text-ink flex flex-wrap items-center justify-between gap-3"
        >
          <div className="text-sm">
            {extractApiError(storesQuery.error, 'Không thể tải dữ liệu kết nối cửa hàng.')}
          </div>
          <button
            type="button"
            onClick={() => storesQuery.refetch()}
            className="btn btn-ghost btn-sm"
          >
            Thử lại
          </button>
        </div>
      ) : isDisabled ? (
        <section
          data-testid="ingest-not-enabled-notice"
          className="card p-6 bg-sunk/40 border border-rule space-y-2"
        >
          <div className="eyebrow">Trạng thái cơ sở dữ liệu</div>
          <p className="text-sm text-ink leading-relaxed max-w-3xl">
            Tính năng kết nối cửa hàng chưa bật trên DB này. DB chính được giữ ở mốc 22/05/2016 để
            đối chiếu số liệu; phần kết nối cửa hàng chạy trên bộ demo (DB{' '}
            <code className="font-mono text-xs px-1.5 py-0.5 bg-paper border border-rule rounded-sm">
              procurement_demo
            </code>
            ). Xem hướng dẫn trong README, mục «Chạy demo kết nối cửa hàng».
          </p>
        </section>
      ) : (
        <>
          {/* Khối 1: Cửa hàng */}
          <section className="card overflow-hidden">
            <div className="card-head">
              <div>
                <h2 className="card-title">Cửa hàng</h2>
                <p className="text-xs text-ink-2">
                  Trạng thái khóa xác thực và độ trễ dữ liệu của từng điểm bán.
                </p>
              </div>
              <span className="font-mono text-xs text-ink-3 tabular-nums">
                {stores.length} cửa hàng
              </span>
            </div>

            <div className="overflow-x-auto">
              <table className="ledger" data-testid="stores-table">
                <thead>
                  <tr>
                    <th>Cửa hàng</th>
                    <th>Trạng thái</th>
                    <th>Lần gửi cuối</th>
                    <th>Ngày dữ liệu cuối</th>
                    <th className="text-right">Số ngày chậm</th>
                    <th className="text-right">Thao tác</th>
                  </tr>
                </thead>
                <tbody>
                  {stores.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="text-center text-xs font-mono text-ink-3 py-8">
                        Chưa có cửa hàng nào trong hệ thống.
                      </td>
                    </tr>
                  ) : (
                    stores.map((st) => {
                      const isMutatingThis =
                        (keyMutation.isPending && keyMutation.variables === st.store_code) ||
                        (revokeMutation.isPending && revokeMutation.variables === st.store_code)
                      return (
                        <tr key={st.location_id} data-testid={`store-row-${st.store_code}`}>
                          <td>
                            <div className="font-mono text-xs font-bold text-ink">
                              {st.store_code}
                            </div>
                            <div className="text-xs text-ink-3">
                              {st.name}
                              {st.region ? ` · ${st.region}` : ''}
                            </div>
                          </td>
                          <td>{renderStoreStatusBadge(st)}</td>
                          <td className="font-mono text-xs text-ink-2 tabular-nums whitespace-nowrap">
                            {fmtVnTime(st.last_push_at)}
                          </td>
                          <td className="font-mono text-xs text-ink tabular-nums whitespace-nowrap">
                            {fmtBizDate(st.last_data_date)}
                          </td>
                          <td
                            className={`font-mono text-xs text-right tabular-nums whitespace-nowrap ${
                              st.status === 'LAGGING'
                                ? 'text-med font-semibold'
                                : 'text-ink-2'
                            }`}
                          >
                            {st.lag_days !== null && st.lag_days !== undefined
                              ? `${st.lag_days} ngày`
                              : '—'}
                          </td>
                          <td className="text-right whitespace-nowrap">
                            <div className="inline-flex items-center justify-end gap-2">
                              <button
                                type="button"
                                data-testid={`store-key-btn-${st.store_code}`}
                                disabled={isMutatingThis}
                                onClick={() => keyMutation.mutate(st.store_code)}
                                className="btn btn-primary btn-sm"
                              >
                                {st.is_active ? 'Đổi khóa' : 'Tạo khóa'}
                              </button>
                              {st.is_active && (
                                <button
                                  type="button"
                                  data-testid={`store-revoke-btn-${st.store_code}`}
                                  disabled={isMutatingThis}
                                  onClick={() => setRevokeTarget(st.store_code)}
                                  className="btn btn-ghost btn-sm text-high hover:border-high/50"
                                >
                                  Thu hồi
                                </button>
                              )}
                            </div>
                          </td>
                        </tr>
                      )
                    })
                  )}
                </tbody>
              </table>
            </div>
          </section>

          {/* Khối 2: Lượt xử lý tự động */}
          <section className="card overflow-hidden">
            <div className="card-head">
              <div>
                <h2 className="card-title">Lượt xử lý tự động</h2>
                <p className="text-xs text-ink-2">
                  20 lượt điều phối mới nhất; bấm vào một dòng để xem thời gian từng bước.
                </p>
              </div>
              <span className="font-mono text-xs text-ink-3 tabular-nums">
                {runs.length} lượt
              </span>
            </div>

            {runsQuery.isError ? (
              <div className="p-4 text-xs text-high bg-high-soft/40">
                {extractApiError(runsQuery.error, 'Không thể tải danh sách lượt xử lý tự động.')}
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="ledger" data-testid="pipeline-runs-table">
                  <thead>
                    <tr>
                      <th>Thời điểm</th>
                      <th className="text-right">Số lô gộp</th>
                      <th>Quyết định</th>
                      <th>Ngày nghiệp vụ</th>
                      <th className="text-right">Cảnh báo</th>
                      <th className="text-right">Thời gian xử lý</th>
                      <th>Trạng thái</th>
                    </tr>
                  </thead>
                  <tbody>
                    {runsQuery.isLoading ? (
                      <tr>
                        <td colSpan={7} className="text-center text-xs font-mono text-ink-3 py-8">
                          Đang tải lượt xử lý tự động…
                        </td>
                      </tr>
                    ) : runs.length === 0 ? (
                      <tr>
                        <td colSpan={7} className="text-center text-xs font-mono text-ink-3 py-8">
                          Chưa có lượt xử lý tự động nào.
                        </td>
                      </tr>
                    ) : (
                      runs.map((run) => {
                        const isExpanded = expandedRunId === run.id
                        const totalMs = sumStepTimingsMs(run.step_timings)
                        const dateChanged =
                          Boolean(run.business_date_before || run.business_date_after) &&
                          run.business_date_before !== run.business_date_after
                        const timingEntries = run.step_timings
                          ? Object.entries(run.step_timings)
                          : []

                        return (
                          <React.Fragment key={run.id}>
                            <tr
                              data-testid={`pipeline-run-row-${run.id}`}
                              onClick={() => setExpandedRunId(isExpanded ? null : run.id)}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter' || e.key === ' ') {
                                  e.preventDefault()
                                  setExpandedRunId(isExpanded ? null : run.id)
                                }
                              }}
                              tabIndex={0}
                              aria-expanded={isExpanded}
                              className="cursor-pointer"
                            >
                              <td className="font-mono text-xs text-ink-2 tabular-nums whitespace-nowrap">
                                {fmtVnTime(run.started_at)}
                              </td>
                              <td className="font-mono text-xs text-right text-ink tabular-nums whitespace-nowrap">
                                {run.trigger_batch_ids.length} lô
                              </td>
                              <td>
                                <div>{renderDecisionBadge(run.forecast_decision)}</div>
                                {run.forecast_reason && (
                                  <div className="text-xs text-ink-2 mt-1 max-w-sm leading-snug">
                                    {run.forecast_reason}
                                  </div>
                                )}
                              </td>
                              <td
                                className={`font-mono text-xs tabular-nums whitespace-nowrap ${
                                  dateChanged ? 'font-semibold text-ink' : 'text-ink-2'
                                }`}
                              >
                                {fmtBizDate(run.business_date_before)} →{' '}
                                {fmtBizDate(run.business_date_after)}
                              </td>
                              <td className="font-mono text-xs text-right tabular-nums whitespace-nowrap">
                                <span className="text-high">+{run.alerts_opened}</span>
                                <span className="text-ink-3"> / </span>
                                <span className="text-low">−{run.alerts_closed}</span>
                              </td>
                              <td className="font-mono text-xs text-right text-ink-2 tabular-nums whitespace-nowrap">
                                {totalMs !== null ? `${fmtNumber(totalMs / 1000, 2)} s` : '—'}
                              </td>
                              <td>
                                <Badge variant={String(run.status || '').toLowerCase()}>
                                  {run.status}
                                </Badge>
                                {String(run.status).toUpperCase() === 'FAILED' && run.error && (
                                  <div className="text-xs text-high mt-1 max-w-xs break-words">
                                    {run.error}
                                  </div>
                                )}
                              </td>
                            </tr>
                            {isExpanded && (
                              <tr
                                data-testid={`pipeline-run-detail-${run.id}`}
                                className="bg-sunk/40 hover:bg-sunk/40"
                              >
                                <td colSpan={7} className="px-4 py-3">
                                  <div className="space-y-2">
                                    <div className="font-mono text-[11px] font-semibold uppercase tracking-wider text-ink-3">
                                      Chi tiết thời gian từng bước · Lượt #{run.id} (Lô:{' '}
                                      {run.trigger_batch_ids.length > 0
                                        ? run.trigger_batch_ids.map((id) => `#${id}`).join(', ')
                                        : '—'}
                                      )
                                    </div>
                                    {timingEntries.length === 0 ? (
                                      <div className="text-xs font-mono text-ink-3">
                                        Chưa có chi tiết thời gian từng bước.
                                      </div>
                                    ) : (
                                      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-5 gap-2">
                                        {timingEntries.map(([stepKey, ms]) => (
                                          <div
                                            key={stepKey}
                                            className="px-3 py-2 bg-card border border-rule rounded-sm"
                                          >
                                            <div className="text-[11px] text-ink-2">
                                              {STEP_LABELS[stepKey] ?? stepKey}
                                            </div>
                                            <div className="font-mono text-xs font-semibold text-ink tabular-nums mt-0.5">
                                              {fmtNumber(ms, 0)} ms (
                                              {fmtNumber(Number(ms) / 1000, 2)} s)
                                            </div>
                                          </div>
                                        ))}
                                      </div>
                                    )}
                                  </div>
                                </td>
                              </tr>
                            )}
                          </React.Fragment>
                        )
                      })
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {/* Khối 3: Nhật ký lô dữ liệu */}
          <section className="card overflow-hidden">
            <div className="card-head">
              <div>
                <h2 className="card-title">Nhật ký lô dữ liệu</h2>
                <p className="text-xs text-ink-2">
                  50 lô mới nhất; bấm vào lô «Bị từ chối» để xem chi tiết lỗi theo dòng.
                </p>
              </div>
              <div className="flex items-center gap-2.5">
                <label
                  htmlFor="batch-store-filter"
                  className="font-mono text-xs text-ink-2 whitespace-nowrap"
                >
                  Cửa hàng:
                </label>
                <select
                  id="batch-store-filter"
                  data-testid="batches-store-filter"
                  value={storeFilter}
                  onChange={(e) => {
                    setStoreFilter(e.target.value)
                    setExpandedBatchId(null)
                  }}
                  className="field !w-auto !py-1 !px-2.5 text-xs font-mono"
                >
                  <option value="">Tất cả cửa hàng</option>
                  {storeOptions.map((code) => (
                    <option key={code} value={code}>
                      {code}
                    </option>
                  ))}
                </select>
                <span className="font-mono text-xs text-ink-3 tabular-nums">
                  {batches.length} lô
                </span>
              </div>
            </div>

            {batchesQuery.isError ? (
              <div className="p-4 text-xs text-high bg-high-soft/40">
                {extractApiError(batchesQuery.error, 'Không thể tải nhật ký lô dữ liệu.')}
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="ledger" data-testid="batches-table">
                  <thead>
                    <tr>
                      <th>Thời điểm nhận</th>
                      <th>Cửa hàng</th>
                      <th>Mã lô</th>
                      <th>Ngày dữ liệu</th>
                      <th className="text-right">Bán hàng / Tồn kho</th>
                      <th>Trạng thái</th>
                    </tr>
                  </thead>
                  <tbody>
                    {batchesQuery.isLoading ? (
                      <tr>
                        <td colSpan={6} className="text-center text-xs font-mono text-ink-3 py-8">
                          Đang tải nhật ký lô dữ liệu…
                        </td>
                      </tr>
                    ) : batches.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="text-center text-xs font-mono text-ink-3 py-8">
                          Chưa có lô dữ liệu nào.
                        </td>
                      </tr>
                    ) : (
                      batches.map((batch) => {
                        const isRejected = String(batch.status).toUpperCase() === 'REJECTED'
                        const isExpanded = isRejected && expandedBatchId === batch.id
                        const errList = Array.isArray(batch.errors) ? batch.errors : []

                        return (
                          <React.Fragment key={batch.id}>
                            <tr
                              data-testid={`batch-row-${batch.id}`}
                              onClick={
                                isRejected
                                  ? () => setExpandedBatchId(isExpanded ? null : batch.id)
                                  : undefined
                              }
                              onKeyDown={
                                isRejected
                                  ? (e) => {
                                      if (e.key === 'Enter' || e.key === ' ') {
                                        e.preventDefault()
                                        setExpandedBatchId(isExpanded ? null : batch.id)
                                      }
                                    }
                                  : undefined
                              }
                              tabIndex={isRejected ? 0 : undefined}
                              aria-expanded={isRejected ? isExpanded : undefined}
                              className={isRejected ? 'cursor-pointer' : undefined}
                            >
                              <td className="font-mono text-xs text-ink-2 tabular-nums whitespace-nowrap">
                                {fmtVnTime(batch.received_at)}
                              </td>
                              <td className="font-mono text-xs font-bold text-ink whitespace-nowrap">
                                {batch.store_code}
                              </td>
                              <td className="font-mono text-xs text-ink">{batch.batch_id}</td>
                              <td className="font-mono text-xs text-ink-2 tabular-nums whitespace-nowrap">
                                {fmtBizDate(batch.data_date)}
                              </td>
                              <td className="font-mono text-xs text-right text-ink tabular-nums whitespace-nowrap">
                                {batch.sales_rows} / {batch.inventory_rows}
                              </td>
                              <td className="whitespace-nowrap">
                                <div className="inline-flex items-center gap-2">
                                  {renderBatchStatusBadge(batch.status)}
                                  {isRejected && (
                                    <span className="font-mono text-[11px] text-brand underline underline-offset-2">
                                      {isExpanded ? 'Ẩn lỗi' : `Xem lỗi (${errList.length})`}
                                    </span>
                                  )}
                                </div>
                              </td>
                            </tr>
                            {isExpanded && (
                              <tr
                                data-testid={`batch-errors-detail-${batch.id}`}
                                className="bg-high-soft/30 hover:bg-high-soft/30"
                              >
                                <td colSpan={6} className="px-4 py-3">
                                  <div className="space-y-2">
                                    <div className="font-mono text-[11px] font-semibold uppercase tracking-wider text-high">
                                      Chi tiết lỗi lô {batch.batch_id} ({errList.length} lỗi)
                                    </div>
                                    {errList.length === 0 ? (
                                      <div className="text-xs font-mono text-ink-3">
                                        Không có chi tiết lỗi kèm theo.
                                      </div>
                                    ) : (
                                      <div className="overflow-x-auto bg-card border border-rule rounded-sm">
                                        <table className="ledger text-xs">
                                          <thead>
                                            <tr>
                                              <th>Mục</th>
                                              <th className="text-right">Dòng</th>
                                              <th>Cột</th>
                                              <th>Giá trị</th>
                                              <th>Thông báo</th>
                                            </tr>
                                          </thead>
                                          <tbody>
                                            {errList.map((err, idx) => (
                                              <tr key={idx}>
                                                <td className="font-mono text-xs whitespace-nowrap">
                                                  {err.section
                                                    ? SECTION_LABELS[err.section] ?? err.section
                                                    : '—'}
                                                </td>
                                                <td className="font-mono text-xs text-right tabular-nums">
                                                  {err.row ?? '—'}
                                                </td>
                                                <td className="font-mono text-xs whitespace-nowrap">
                                                  {err.column ?? '—'}
                                                </td>
                                                <td className="font-mono text-xs text-high break-all">
                                                  {err.value !== null && err.value !== undefined
                                                    ? String(err.value)
                                                    : '—'}
                                                </td>
                                                <td className="text-xs text-ink">
                                                  <div>{err.message}</div>
                                                  {err.hint && (
                                                    <div className="text-[11px] text-ink-3 mt-0.5">
                                                      Gợi ý: {err.hint}
                                                    </div>
                                                  )}
                                                </td>
                                              </tr>
                                            ))}
                                          </tbody>
                                        </table>
                                      </div>
                                    )}
                                  </div>
                                </td>
                              </tr>
                            )}
                          </React.Fragment>
                        )
                      })
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}

      {/* Modal hiển thị khóa API một lần duy nhất */}
      <Modal
        isOpen={Boolean(createdKey)}
        onClose={handleCloseKeyModal}
        title={
          createdKey?.rotated
            ? `Đổi khóa API — ${createdKey.store_code}`
            : `Khóa API mới — ${createdKey?.store_code ?? ''}`
        }
      >
        {createdKey && (
          <div className="space-y-4" data-testid="store-key-modal">
            <div className="px-3.5 py-2.5 rounded-sm border border-med bg-med-soft/70 text-xs text-ink space-y-1">
              <p className="font-semibold">
                Khóa chỉ hiển thị một lần; hãy lưu lại an toàn.
              </p>
              {createdKey.rotated && (
                <p>Khóa cũ không còn dùng được. Hãy cập nhật khóa mới cho cửa hàng ngay.</p>
              )}
            </div>

            <div>
              <label htmlFor="generated-store-api-key" className="label">
                Khóa X-Store-Key ({createdKey.store_code})
              </label>
              <div className="flex items-stretch gap-2">
                <input
                  id="generated-store-api-key"
                  data-testid="store-key-value"
                  type="text"
                  readOnly
                  value={createdKey.api_key}
                  onFocus={(e) => e.currentTarget.select()}
                  className="field font-mono text-xs bg-sunk/60 select-all"
                />
                <button
                  type="button"
                  onClick={handleCopyKey}
                  className="btn btn-primary shrink-0"
                >
                  Sao chép
                </button>
              </div>
            </div>

            <div className="flex justify-end pt-2 border-t border-rule">
              <button
                type="button"
                onClick={handleCloseKeyModal}
                className="btn btn-ghost"
              >
                Đã lưu, đóng
              </button>
            </div>
          </div>
        )}
      </Modal>

      {/* Modal xác nhận thu hồi khóa */}
      <Modal
        isOpen={Boolean(revokeTarget)}
        onClose={() => {
          if (!revokeMutation.isPending) setRevokeTarget(null)
        }}
        title={`Thu hồi khóa cửa hàng ${revokeTarget ?? ''}`}
      >
        {revokeTarget && (
          <div className="space-y-4" data-testid="store-revoke-modal">
            <p className="text-sm text-ink leading-relaxed">
              Bạn có chắc muốn thu hồi khóa API của cửa hàng{' '}
              <strong className="font-mono">{revokeTarget}</strong>? Cửa hàng sẽ không thể gửi dữ
              liệu mới cho đến khi bạn tạo khóa khác.
            </p>
            <div className="flex items-center justify-end gap-2 pt-2 border-t border-rule">
              <button
                type="button"
                disabled={revokeMutation.isPending}
                onClick={() => setRevokeTarget(null)}
                className="btn btn-ghost"
              >
                Hủy
              </button>
              <button
                type="button"
                disabled={revokeMutation.isPending}
                onClick={() => revokeMutation.mutate(revokeTarget)}
                className="btn btn-danger"
              >
                {revokeMutation.isPending ? 'Đang thu hồi…' : 'Xác nhận thu hồi'}
              </button>
            </div>
          </div>
        )}
      </Modal>
    </div>
  )
}

export default StoreConnections
