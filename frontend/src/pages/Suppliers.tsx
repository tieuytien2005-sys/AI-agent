import React, { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import * as contractsApi from '../api/contracts'
import { listSuppliers } from '../api/suppliers'
import Badge from '../components/Badge'
import PageHeader from '../components/PageHeader'
import Spinner from '../components/Spinner'
import { getComplianceCheckMeta } from '../components/format'
import type { SupplierListItem } from '../types'

const CATEGORY_OPTIONS = ['ALL', 'FOODS', 'HOUSEHOLD', 'HOBBIES'] as const

export const Suppliers: React.FC = () => {
  const navigate = useNavigate()
  const [categoryFilter, setCategoryFilter] = useState<string>('ALL')

  const {
    data: suppliers = [],
    isLoading,
    isError,
  } = useQuery({
    queryKey: ['suppliers-list', categoryFilter],
    queryFn: () => listSuppliers(categoryFilter),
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

  const renderContractCell = (s: SupplierListItem) => {
    if (!s.active_contract_no) {
      return <span className="font-mono text-xs text-ink-3">Không có</span>
    }
    const cid = contractNoMap[s.active_contract_no]
    if (cid) {
      return (
        <Link
          to={`/contracts/${cid}`}
          onClick={(e) => e.stopPropagation()}
          className="font-mono text-xs font-semibold text-brand underline underline-offset-2 hover:text-brand-hi break-words"
        >
          {s.active_contract_no}
        </Link>
      )
    }
    return <span className="font-mono text-xs text-ink break-words">{s.active_contract_no}</span>
  }

  const renderFlags = (s: SupplierListItem) => {
    const flags = s.compliance_flags || []
    if (flags.length === 0 && !s.no_history) {
      return <Badge variant="ok">Hợp lệ</Badge>
    }
    return (
      <div className="flex flex-wrap gap-1.5">
        {flags.map((code) => {
          const meta = getComplianceCheckMeta(code)
          return (
            <Badge key={code} variant={meta.variant} title={code}>
              {meta.label}
            </Badge>
          )
        })}
        {s.no_history && (
          <Badge variant="unchecked" title="Chưa có lịch sử giao hàng">
            Chưa có lịch sử
          </Badge>
        )}
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Danh bạ nhà cung cấp · Đối chiếu hợp đồng"
        title="Nhà cung cấp"
        description="Theo dõi hợp đồng hiệu lực, thông số giao hàng và cờ cảnh báo tuân thủ điều khoản của từng nhà cung cấp."
      />

      {/* Bộ lọc nhóm hàng */}
      <div
        className="flex flex-wrap items-center gap-2"
        role="group"
        aria-label="Lọc theo nhóm hàng"
      >
        <span className="font-mono text-xs text-ink-2 mr-1">Nhóm hàng:</span>
        {CATEGORY_OPTIONS.map((cat) => {
          const active = categoryFilter === cat
          const label = cat === 'ALL' ? 'Tất cả' : cat
          return (
            <button
              key={cat}
              type="button"
              onClick={() => setCategoryFilter(cat)}
              aria-pressed={active}
              className={`px-3 py-1.5 text-xs font-mono font-semibold rounded-sm border transition-colors ${
                active
                  ? 'bg-brand text-card border-ink'
                  : 'bg-card text-ink-2 border-rule hover:bg-sunk hover:text-ink'
              }`}
            >
              {label}
            </button>
          )
        })}
      </div>

      <section className="card overflow-hidden">
        {isLoading ? (
          <div className="p-8 flex items-center justify-center gap-2.5 text-xs font-mono text-ink-2">
            <Spinner size="sm" />
            <span>Đang tải danh sách nhà cung cấp…</span>
          </div>
        ) : isError ? (
          <div className="p-8 text-center text-xs text-high bg-high-soft/30">
            Không thể tải danh sách nhà cung cấp. Vui lòng thử lại.
          </div>
        ) : suppliers.length === 0 ? (
          <div className="p-8 text-center text-xs text-ink-2">
            Không có nhà cung cấp nào trong nhóm hàng đã chọn.
          </div>
        ) : (
          <>
            {/* Compact cards below xl (< 1280px, including 1024px) */}
            <div className="xl:hidden divide-y divide-rule">
              {suppliers.map((s) => (
                <div
                  key={s.id}
                  onClick={() => navigate(`/suppliers/${s.id}`)}
                  className="p-4 space-y-2.5 cursor-pointer hover:bg-sunk/40 transition-colors"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                      <Link
                        to={`/suppliers/${s.id}`}
                        onClick={(e) => e.stopPropagation()}
                        className="font-semibold text-sm text-brand hover:underline break-words"
                      >
                        {s.name}
                      </Link>
                      <div className="font-mono text-[11px] text-ink-3 mt-0.5">
                        {s.code} · {s.category || '—'}
                      </div>
                    </div>
                    <span className="font-mono text-xs text-ink-3 shrink-0">Chi tiết →</span>
                  </div>

                  <div className="grid grid-cols-3 gap-2 text-xs font-mono tabular-nums pt-1 border-t border-rule/60">
                    <div>
                      <span className="text-[10px] text-ink-3 uppercase block">Giao hàng</span>
                      <span className="font-semibold text-ink">{s.lead_time_days} ngày</span>
                    </div>
                    <div>
                      <span className="text-[10px] text-ink-3 uppercase block">MOQ</span>
                      <span className="font-semibold text-ink">{s.moq} đv</span>
                    </div>
                    <div className="min-w-0">
                      <span className="text-[10px] text-ink-3 uppercase block">Hợp đồng</span>
                      {renderContractCell(s)}
                    </div>
                  </div>

                  <div className="pt-1">{renderFlags(s)}</div>
                </div>
              ))}
            </div>

            {/* Full ledger table (>= xl) */}
            <div className="hidden xl:block">
              <table className="ledger table-fixed w-full">
                <thead>
                  <tr>
                    <th className="w-[22%]">Nhà cung cấp</th>
                    <th className="w-[10%]">Nhóm hàng</th>
                    <th className="w-[11%] text-right">Giao hàng</th>
                    <th className="w-[9%] text-right">MOQ</th>
                    <th className="w-[18%]">Hợp đồng hiệu lực</th>
                    <th className="w-[30%]">Cờ cảnh báo</th>
                  </tr>
                </thead>
                <tbody>
                  {suppliers.map((s) => (
                    <tr
                      key={s.id}
                      onClick={() => navigate(`/suppliers/${s.id}`)}
                      className="cursor-pointer"
                    >
                      <td className="align-top">
                        <Link
                          to={`/suppliers/${s.id}`}
                          onClick={(e) => e.stopPropagation()}
                          className="font-semibold text-brand hover:underline block break-words"
                        >
                          {s.name}
                        </Link>
                        <div className="font-mono text-[11px] text-ink-3 mt-0.5 break-all">
                          {s.code}
                        </div>
                      </td>
                      <td className="align-top font-mono text-xs text-ink-2">
                        {s.category || '—'}
                      </td>
                      <td className="align-top text-right font-mono text-xs tabular-nums text-ink whitespace-nowrap">
                        {s.lead_time_days} ngày
                      </td>
                      <td className="align-top text-right font-mono text-xs tabular-nums text-ink whitespace-nowrap">
                        {s.moq} đv
                      </td>
                      <td className="align-top">{renderContractCell(s)}</td>
                      <td className="align-top">{renderFlags(s)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>

      <p className="font-mono text-xs text-ink-3">
        Thêm hoặc cập nhật nhà cung cấp qua trang Nạp dữ liệu (chỉ Quản trị).
      </p>
    </div>
  )
}

export default Suppliers
