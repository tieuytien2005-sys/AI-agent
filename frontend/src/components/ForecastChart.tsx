import React from 'react'
import {
  ResponsiveContainer,
  ComposedChart,
  Area,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
} from 'recharts'
import { fmtBizDate, fmtQty } from './format'

export interface ForecastChartPoint {
  date: string
  p10: number
  p50: number
  p90: number
  mean?: number | null
}

interface ForecastChartProps {
  data: ForecastChartPoint[]
}

export const ForecastChart: React.FC<ForecastChartProps> = ({ data }) => {
  if (!data || data.length === 0) {
    return (
      <div className="p-6 text-sm text-ink-2 border border-dashed border-rule rounded-sm bg-sunk/40 text-center">
        Chưa có chuỗi dữ liệu dự báo cho mặt hàng này.
      </div>
    )
  }

  const hasMean = data.some(
    (d) => d.mean !== null && d.mean !== undefined && Number.isFinite(Number(d.mean))
  )

  const chartData = data.map((d) => {
    const p10 = Number(d.p10) || 0
    const p50 = Number(d.p50) || 0
    const p90 = Number(d.p90) || 0
    const meanVal =
      d.mean !== null && d.mean !== undefined && Number.isFinite(Number(d.mean))
        ? Math.round(Number(d.mean) * 100) / 100
        : null
    const fullDate = fmtBizDate(d.date)
    const shortDate =
      fullDate.length >= 5 && fullDate.includes('/') ? fullDate.slice(0, 5) : fullDate
    return {
      ...d,
      p10: Math.round(p10 * 100) / 100,
      p50: Math.round(p50 * 100) / 100,
      p90: Math.round(p90 * 100) / 100,
      mean: meanVal,
      band: Math.round(Math.max(0, p90 - p10) * 100) / 100,
      fullDate,
      shortDate,
    }
  })

  const xInterval = Math.max(0, Math.ceil(chartData.length / 8) - 1)

  return (
    <div className="space-y-2">
      <div className="w-full h-[240px] xl:h-72">
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={chartData} margin={{ top: 10, right: 18, left: 0, bottom: 5 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#D8CFBA" />
            <XAxis
              dataKey="shortDate"
              interval={xInterval}
              tick={{ fontSize: 11, fill: '#4A544E', fontFamily: '"IBM Plex Mono", monospace' }}
              stroke="#D8CFBA"
            />
            <YAxis
              tick={{ fontSize: 11, fill: '#4A544E', fontFamily: '"IBM Plex Mono", monospace' }}
              stroke="#D8CFBA"
              width={46}
            />
            {hasMean ? (
              <Tooltip
                offset={20}
                content={({ active, payload }) => {
                  if (!active || !payload || payload.length === 0) return null
                  const pt = payload[0]?.payload
                  if (!pt) return null
                  return (
                    <div
                      className="p-2.5 border border-ink bg-card text-ink text-xs font-mono tabular-nums space-y-1"
                      style={{ boxShadow: '2px 2px 0 #17201C', borderRadius: '2px' }}
                    >
                      <div className="font-semibold pb-1 border-b border-rule">
                        Ngày dự báo: {pt.fullDate}
                      </div>
                      <div className="flex items-center justify-between gap-4">
                        <span className="text-brand font-semibold">Trung bình:</span>
                        <span className="font-semibold">{fmtQty(pt.mean)} đv</span>
                      </div>
                      <div className="flex items-center justify-between gap-4">
                        <span className="text-ink-2">P50:</span>
                        <span>{fmtQty(pt.p50)} đv</span>
                      </div>
                      <div className="flex items-center justify-between gap-4">
                        <span className="text-ink-2">P10–P90:</span>
                        <span>
                          {fmtQty(pt.p10)}–{fmtQty(pt.p90)} đv
                        </span>
                      </div>
                    </div>
                  )
                }}
              />
            ) : (
              <Tooltip
                offset={20}
                contentStyle={{
                  backgroundColor: '#FBF8F1',
                  borderColor: '#17201C',
                  borderRadius: '2px',
                  boxShadow: '2px 2px 0 #17201C',
                  fontSize: '12px',
                  fontFamily: '"IBM Plex Mono", monospace',
                  color: '#17201C',
                }}
                formatter={(value: any, name: string, item: any) => {
                  if (name === 'p10_base') return [null, null]
                  if (name === 'Dải biến động P10–P90' && item?.payload) {
                    return [`${fmtQty(item.payload.p10)}–${fmtQty(item.payload.p90)} đv`, name]
                  }
                  return [`${fmtQty(Number(value))} đv`, name]
                }}
                labelFormatter={(_, payload) =>
                  `Ngày dự báo: ${payload?.[0]?.payload?.fullDate ?? ''}`
                }
              />
            )}
            <Legend
              wrapperStyle={{
                fontSize: '12px',
                paddingTop: '10px',
                fontFamily: '"IBM Plex Mono", monospace',
                opacity: 1,
              }}
              formatter={(value: string) => (
                <span className="text-ink-2 font-medium" style={{ color: '#4A544E', opacity: 1 }}>
                  {value}
                </span>
              )}
            />
            <Area
              type="monotone"
              stackId="band"
              dataKey="p10"
              name="p10_base"
              legendType="none"
              stroke="none"
              fill="transparent"
              fillOpacity={0}
              isAnimationActive={false}
            />
            {hasMean ? (
              <>
                <Area
                  type="monotone"
                  stackId="band"
                  dataKey="band"
                  name="Khoảng P10–P90 theo ngày"
                  stroke="#1F4D3F"
                  strokeOpacity={0.22}
                  fill="#8DB6A3"
                  fillOpacity={0.38}
                  isAnimationActive={false}
                />
                <Line
                  type="monotone"
                  dataKey="mean"
                  name="Dự báo trung bình"
                  stroke="#1F4D3F"
                  strokeWidth={2}
                  dot={{ r: 2.5, fill: '#1F4D3F' }}
                  isAnimationActive={false}
                />
                <Line
                  type="monotone"
                  dataKey="p50"
                  name="Trung vị (P50)"
                  stroke="#5F665F"
                  strokeWidth={1}
                  strokeDasharray="2 2"
                  dot={false}
                  isAnimationActive={false}
                />
              </>
            ) : (
              <>
                <Area
                  type="monotone"
                  stackId="band"
                  dataKey="band"
                  name="Dải biến động P10–P90"
                  stroke="#1F4D3F"
                  strokeOpacity={0.25}
                  fill="#8DB6A3"
                  fillOpacity={0.38}
                  isAnimationActive={false}
                />
                <Line
                  type="monotone"
                  dataKey="p10"
                  name="P10 (Cầu thấp)"
                  stroke="#5F665F"
                  strokeWidth={1}
                  strokeDasharray="2 2"
                  dot={false}
                  isAnimationActive={false}
                />
                <Line
                  type="monotone"
                  dataKey="p50"
                  name="P50 (Trung vị)"
                  stroke="#1F4D3F"
                  strokeWidth={2}
                  dot={{ r: 2.5, fill: '#1F4D3F' }}
                  isAnimationActive={false}
                />
                <Line
                  type="monotone"
                  dataKey="p90"
                  name="P90 (Đỉnh cầu)"
                  stroke="#B3261E"
                  strokeWidth={1.75}
                  strokeDasharray="5 3"
                  dot={false}
                  isAnimationActive={false}
                />
              </>
            )}
          </ComposedChart>
        </ResponsiveContainer>
      </div>

      {!hasMean && (
        <p className="font-mono text-xs text-ink-3">
          Lần chạy dự báo cũ, chưa có dự báo trung bình.
        </p>
      )}
    </div>
  )
}

export default ForecastChart
