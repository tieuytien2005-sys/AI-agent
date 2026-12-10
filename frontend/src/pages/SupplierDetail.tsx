import React, { useMemo } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import * as contractsApi from '../api/contracts'
import { getSupplierCompliance } from '../api/suppliers'
import { getBusinessDate } from '../api/system'
import Badge from '../components/Badge'
import PageHeader from '../components/PageHeader'
import Spinner from '../components/Spinner'
import { formatAmount } from '../components/money.ts'
import {
  fmtBizDate,
  fmtBizDateRange,
  getComplianceCheckMeta,
  getComplianceStatusMeta,
} from '../components/format'

const ON_TIME_SOURCE_LABELS: Record<string, string> = {
  purchase_orders: 'Đơn mua hàng đã nhận',
  supplier_evaluations_quarter: 'Đánh giá nhà cung cấp theo kỳ',
  supplier_evaluations_aggregate: 'Đánh giá nhà cung cấp tổng hợp',
  none: 'Chưa có dữ liệu',
}

export const SupplierDetail: React.FC = () => {
  const { id } = useParams<{ id: string }>()
  const supplierId = Number(id)
  const navigate = useNavigate()

  const { data: bizCtx } = useQuery({
    queryKey: ['business-date'],
    queryFn: getBusinessDate,
    staleTime: 5 * 60_000,
  })

  const asOfDate = bizCtx?.business_date

  const {
    data: summary,
    isLoading,
    isError,
  } = useQuery({
    queryKey: ['supplier-compliance', supplierId, asOfDate],
    queryFn: () => getSupplierCompliance(supplierId, asOfDate),
    enabled: Number.isFinite(supplierId) && supplierId > 0,
  })

  const { data: contractsData } = useQuery({
    queryKey: ['contracts-map'],
    queryFn: () => contractsApi.list({ include_archived: true }),
    staleTime: 5 * 60_000,
  })

  const contractNoMap = useMemo(
    () => contractsApi.buildContractNoMap(contractsData?.items ?? []),
    [contractsData]
  )

  const renderContractSource = (
    contractNo?: string | null,
    clauseNo?: string | null,
    chunkId?: number | null
  ) => {
    const label = [clauseNo, contractNo].filter(Boolean).join(' · ')
    if (!label) return <span className="font-mono text-xs text-ink-3">—</span>
    const cid = contractNo ? contractNoMap[contractNo] : undefined
    if (cid) {
      const target = chunkId ? `/contracts/${cid}#chunk-${chunkId}` : `/contracts/${cid}`
      return (
        <Link
          to={target}
          className="font-mono text-xs font-semibold text-brand underline underline-offset-2 hover:text-brand-hi break-words"
        >
          {label}
        </Link>
      )
    }
    return <span className="font-mono text-xs text-ink-3 break-words">{label}</span>
  }

  if (isLoading) {
    return (
      <div className="p-12 flex items-center justify-center gap-2.5 text-xs font-mono text-ink-2">
        <Spinner size="md" />
        <span>Đang tải hồ sơ tuân thủ nhà cung cấp…</span>
      </div>
    )
  }

  if (isError || !summary) {
    return (
      <div className="card p-8 text-center space-y-3">
        <p className="font-display text-base font-semibold text-high">
          Không tìm thấy nhà cung cấp #{id}.
        </p>
        <button
          type="button"
          onClick={() => navigate('/suppliers')}
          className="btn btn-ghost btn-sm"
        >
          Quay lại danh sách nhà cung cấp
        </button>
      </div>
    )
  }

  const { supplier, active_contract, terms_summary, on_time_performance } = summary
  const otMeta = getComplianceStatusMeta(on_time_performance.status)
  const otSourceLabel =
    ON_TIME_SOURCE_LABELS[on_time_performance.source] || on_time_performance.source
  const otPeriodText =
    on_time_performance.period_start || on_time_performance.period_end
      ? fmtBizDateRange(on_time_performance.period_start, on_time_performance.period_end)
      : '—'

  return (
    <div className="space-y-6">
      <div>
        <button
          type="button"
          onClick={() => navigate('/suppliers')}
          className="btn btn-ghost btn-sm"
        >
          ← Quay lại danh sách nhà cung cấp
        </button>
      </div>

      <PageHeader
        eyebrow={`Hồ sơ tuân thủ hợp đồng · Ngày đối chiếu ${fmtBizDate(summary.as_of)}`}
        title={supplier.name}
        description={`Mã ${supplier.code} · Nhóm ${supplier.category || '—'} · Thời gian giao ${supplier.lead_time_days} ngày · MOQ ${supplier.moq} đv`}
      />

      {/* Cờ tuân thủ tổng hợp */}
      <div className="flex flex-wrap items-center gap-2">
        {summary.compliance_flags.length === 0 ? (
          <Badge variant="ok">Hợp lệ</Badge>
        ) : (
          summary.compliance_flags.map((code) => {
            const meta = getComplianceCheckMeta(code)
            return (
              <Badge key={code} variant={meta.variant} title={code}>
                {meta.label}
              </Badge>
            )
          })
        )}
        {summary.no_history && <Badge variant="unchecked">Chưa có lịch sử</Badge>}
      </div>

      {/* Khối tổng quan: Hợp đồng hiệu lực, Điều khoản, Đúng hạn */}
      <section className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <div className="card p-4 space-y-1.5 min-w-0">
          <span className="eyebrow block">Hợp đồng hiệu lực</span>
          {active_contract ? (
            <>
              <div>
                <Link
                  to={`/contracts/${active_contract.id}`}
                  className="font-mono text-base font-bold text-brand underline underline-offset-2 hover:text-brand-hi break-words"
                >
                  {active_contract.contract_no}
                </Link>
              </div>
              <div className="font-mono text-xs text-ink-2 tabular-nums">
                Hiệu lực: {fmtBizDate(active_contract.effective_from)} –{' '}
                {active_contract.effective_to
                  ? fmtBizDate(active_contract.effective_to)
                  : 'Không thời hạn'}
              </div>
            </>
          ) : (
            <div className="font-mono text-base font-semibold text-high">Không có</div>
          )}
        </div>

        <div className="card p-4 space-y-1.5 min-w-0">
          <span className="eyebrow block">Điều khoản hợp đồng</span>
          <div className="font-mono text-base font-bold text-ink tabular-nums">
            {terms_summary.confirmed_count} đã xác nhận / {terms_summary.pending_count} chờ
          </div>
          {active_contract ? (
            <Link
              to={`/contracts/${active_contract.id}`}
              className="font-mono text-xs text-brand underline underline-offset-2 hover:text-brand-hi inline-block"
            >
              Mở hợp đồng để xem điều khoản →
            </Link>
          ) : (
            <div className="font-mono text-xs text-ink-3">Chưa có hợp đồng hiệu lực</div>
          )}
        </div>

        <div className="card p-4 space-y-1.5 min-w-0">
          <div className="flex items-center justify-between gap-2">
            <span className="eyebrow">Tỉ lệ giao đúng hạn</span>
            <Badge variant={otMeta.variant} title={on_time_performance.status}>
              {otMeta.label}
            </Badge>
          </div>
          <p className="text-xs text-ink leading-relaxed break-words">
            {on_time_performance.message_vi}
          </p>
          <div className="font-mono text-[11px] text-ink-3 tabular-nums">
            Kỳ số liệu: {otPeriodText} · Nguồn: {otSourceLabel}
          </div>
        </div>
      </section>

      {/* Bảng 1: Lệch MOQ */}
      <section className="card overflow-hidden">
        <div className="card-head">
          <h2 className="card-title">Lệch số lượng đặt tối thiểu (MOQ)</h2>
          <span className="font-mono text-xs text-ink-3 tabular-nums">
            {summary.moq_mismatches.length} dòng
          </span>
        </div>
        {summary.moq_mismatches.length === 0 ? (
          <div className="p-4 text-xs text-ink-3">Không phát hiện lệch MOQ so với hợp đồng.</div>
        ) : (
          <table className="ledger table-fixed w-full text-xs">
            <thead>
              <tr>
                <th className="w-[30%]">Phạm vi</th>
                <th className="w-[14%] text-right">Dữ liệu</th>
                <th className="w-[14%] text-right">Hợp đồng</th>
                <th className="w-[14%] text-right">Áp dụng</th>
                <th className="w-[28%]">Nguồn hợp đồng</th>
              </tr>
            </thead>
            <tbody>
              {summary.moq_mismatches.map((m, idx) => (
                <tr key={idx}>
                  <td className="font-mono text-ink break-words">
                    {m.scope === 'supplier'
                      ? 'Hồ sơ nhà cung cấp'
                      : `${m.sku_code || '—'}${m.store_code ? ` · ${m.store_code}` : ''}`}
                  </td>
                  <td className="text-right font-mono tabular-nums text-ink">{m.data_moq}</td>
                  <td className="text-right font-mono tabular-nums text-ink">{m.contract_moq}</td>
                  <td className="text-right font-mono tabular-nums font-bold text-med">
                    {m.moq_used}
                  </td>
                  <td>{renderContractSource(m.contract_no, m.clause_no)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {/* Bảng 2: Lệch thời gian giao */}
      <section className="card overflow-hidden">
        <div className="card-head">
          <h2 className="card-title">Lệch thời gian giao hàng</h2>
          <span className="font-mono text-xs text-ink-3 tabular-nums">
            {summary.lead_time_mismatches.length} dòng
          </span>
        </div>
        {summary.lead_time_mismatches.length === 0 ? (
          <div className="p-4 text-xs text-ink-3">
            Không phát hiện lệch thời gian giao so với hợp đồng.
          </div>
        ) : (
          <table className="ledger table-fixed w-full text-xs">
            <thead>
              <tr>
                <th className="w-[30%]">Phạm vi</th>
                <th className="w-[14%] text-right">Dữ liệu</th>
                <th className="w-[14%] text-right">Hợp đồng</th>
                <th className="w-[14%] text-right">Áp dụng</th>
                <th className="w-[28%]">Nguồn hợp đồng</th>
              </tr>
            </thead>
            <tbody>
              {summary.lead_time_mismatches.map((m, idx) => (
                <tr key={idx}>
                  <td className="font-mono text-ink break-words">
                    {m.scope === 'supplier'
                      ? 'Hồ sơ nhà cung cấp'
                      : `${m.sku_code || '—'}${m.store_code ? ` · ${m.store_code}` : ''}`}
                  </td>
                  <td className="text-right font-mono tabular-nums text-ink">
                    {m.data_lead_time_days} ngày
                  </td>
                  <td className="text-right font-mono tabular-nums text-ink">
                    {m.contract_lead_time_days} ngày
                  </td>
                  <td className="text-right font-mono tabular-nums font-bold text-med">
                    {m.lead_time_used} ngày
                  </td>
                  <td>{renderContractSource(m.contract_no, m.clause_no)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {/* Bảng 3: SKU có báo giá vượt giá trần */}
      <section className="card overflow-hidden">
        <div className="card-head">
          <h2 className="card-title">SKU có báo giá vượt giá trần</h2>
          <span className="font-mono text-xs text-ink-3 tabular-nums">
            {summary.price_ceiling_violations.length} dòng
          </span>
        </div>
        {summary.price_ceiling_violations.length === 0 ? (
          <div className="p-4 text-xs text-ink-3">
            Không có báo giá hiện hành nào vượt giá trần hợp đồng.
          </div>
        ) : (
          <table className="ledger table-fixed w-full text-xs">
            <thead>
              <tr>
                <th className="w-[24%]">SKU · Cửa hàng</th>
                <th className="w-[16%] text-right">Giá báo</th>
                <th className="w-[16%] text-right">Giá trần</th>
                <th className="w-[22%]">Nguồn hợp đồng</th>
                <th className="w-[22%]">Chi tiết</th>
              </tr>
            </thead>
            <tbody>
              {summary.price_ceiling_violations.map((v, idx) => (
                <tr key={idx}>
                  <td className="font-mono font-semibold text-ink break-words">
                    {v.sku_code}
                    {v.store_code ? ` · ${v.store_code}` : ''}
                  </td>
                  <td className="text-right font-mono tabular-nums font-bold text-high whitespace-nowrap">
                    {formatAmount(v.quote_price, v.unit)} {v.unit}
                  </td>
                  <td className="text-right font-mono tabular-nums text-ink whitespace-nowrap">
                    {formatAmount(v.ceiling_price, v.unit)} {v.unit}
                  </td>
                  <td>{renderContractSource(v.contract_no, v.clause_no, v.source_chunk_id)}</td>
                  <td className="text-ink-2 break-words">{v.message_vi}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <p className="font-mono text-xs text-ink-3">
        Thêm hoặc cập nhật nhà cung cấp qua trang Nạp dữ liệu (chỉ Quản trị).
      </p>
    </div>
  )
}

export default SupplierDetail
