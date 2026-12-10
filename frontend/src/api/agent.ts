import client from './client'
import type { AgentRun, AgentRunsPage } from '../types'

function normalizeAgentRun(raw: Record<string, any>): AgentRun {
  const id = Number(raw.id ?? raw.run_id ?? 0)
  let outputText = String(raw.output_text ?? raw.response ?? '')
  let prCode: string | undefined = raw.purchase_request_code ?? undefined
  let toolCallsCount: number | undefined =
    raw.tool_calls_count !== undefined
      ? Number(raw.tool_calls_count)
      : Array.isArray(raw.tool_calls)
        ? raw.tool_calls.length
        : undefined

  const summary =
    typeof raw.output_summary === 'string'
      ? (() => {
          try {
            return JSON.parse(raw.output_summary)
          } catch {
            return null
          }
        })()
      : raw.output_summary

  if (summary && typeof summary === 'object') {
    if (!prCode && summary.summary?.purchase_request_code) {
      prCode = String(summary.summary.purchase_request_code)
    }
    if (toolCallsCount === undefined && summary.tool_calls_count !== undefined) {
      toolCallsCount = Number(summary.tool_calls_count)
    }
    if (!outputText && summary.summary?.action_taken) {
      outputText = String(summary.summary.action_taken)
    }
  }

  const promptSource =
    raw.prompt ?? raw.input_snapshot?.prompt ?? summary?.assumptions_and_inputs?.user_prompt

  return {
    id,
    status: String(raw.status ?? 'SUCCEEDED'),
    output_text: outputText,
    error_message:
      raw.error_message ??
      (raw.status === 'FAILED' ? summary?.error_message ?? summary?.error ?? null : null),
    started_at: String(raw.started_at ?? new Date().toISOString()),
    finished_at: String(raw.finished_at ?? new Date().toISOString()),
    tokens_in: Number(raw.tokens_in ?? 0),
    tokens_out: Number(raw.tokens_out ?? 0),
    request_id: raw.request_id ? Number(raw.request_id) : undefined,
    purchase_request_code: prCode,
    tool_calls_count: toolCallsCount,
    model_name: raw.model_name ? String(raw.model_name) : undefined,
    tool_calls: Array.isArray(raw.tool_calls) ? raw.tool_calls : undefined,
    prompt: promptSource ? String(promptSource) : undefined,
    business_date: raw.business_date ?? null,
    final_answer: raw.final_answer ?? null,
    final_answer_raw: raw.final_answer_raw ?? null,
    final_answer_slots_used: Array.isArray(raw.final_answer_slots_used)
      ? raw.final_answer_slots_used
      : null,
    final_answer_rewrites:
      raw.final_answer_rewrites !== undefined && raw.final_answer_rewrites !== null
        ? Number(raw.final_answer_rewrites)
        : null,
    final_answer_validation_errors: Array.isArray(raw.final_answer_validation_errors)
      ? raw.final_answer_validation_errors
      : null,
    final_answer_source: raw.final_answer_source ?? null,
    final_answer_unverified_numbers: Array.isArray(raw.final_answer_unverified_numbers)
      ? raw.final_answer_unverified_numbers
      : null,
    final_answer_preview:
      raw.final_answer_preview ??
      (typeof raw.final_answer === 'string' && raw.final_answer.trim()
        ? raw.final_answer.trim().slice(0, 160)
        : null),
    citations: Array.isArray(raw.citations)
      ? raw.citations
      : Array.isArray(summary?.citations)
        ? summary.citations
        : [],
    purchase_request_skipped_reason:
      raw.purchase_request_skipped_reason ??
      summary?.purchase_request_skipped_reason ??
      summary?.summary?.purchase_request_skipped_reason ??
      null,
    timed_out: Boolean(raw.timed_out ?? summary?.timed_out ?? false),
    timeout_stage: raw.timeout_stage ?? summary?.timeout_stage ?? null,
    duration_ms:
      raw.duration_ms !== undefined && raw.duration_ms !== null
        ? Number(raw.duration_ms)
        : summary?.duration_ms !== undefined && summary?.duration_ms !== null
          ? Number(summary.duration_ms)
          : null,
  }
}

export const runAgent = async (prompt: string) => {
  const startedIso = new Date().toISOString()
  const res = await client.post<any>('/agent/run', { prompt }, { timeout: 200_000 })
  const base = normalizeAgentRun({
    ...res.data,
    started_at: res.data?.started_at ?? startedIso,
    finished_at: res.data?.finished_at ?? new Date().toISOString(),
  })

  if (base.id) {
    try {
      const detailRes = await client.get<any>(`/agent/runs/${base.id}`)
      const detail = normalizeAgentRun(detailRes.data || {})
      base.started_at = detail.started_at || base.started_at
      base.finished_at = detail.finished_at || base.finished_at
      base.tokens_in = detail.tokens_in
      base.tokens_out = detail.tokens_out
      base.model_name = detail.model_name
      base.tool_calls = detail.tool_calls
      base.business_date = detail.business_date ?? base.business_date
      base.final_answer = detail.final_answer ?? base.final_answer
      base.final_answer_source = detail.final_answer_source ?? base.final_answer_source
      base.final_answer_unverified_numbers =
        detail.final_answer_unverified_numbers ?? base.final_answer_unverified_numbers
      base.citations =
        detail.citations && detail.citations.length > 0 ? detail.citations : base.citations
      base.purchase_request_skipped_reason =
        detail.purchase_request_skipped_reason ?? base.purchase_request_skipped_reason
      base.error_message = detail.error_message ?? base.error_message
      base.timed_out = detail.timed_out || base.timed_out
      base.timeout_stage = detail.timeout_stage ?? base.timeout_stage
      base.duration_ms = detail.duration_ms ?? base.duration_ms
      base.request_id = detail.request_id ?? base.request_id
      if (!base.purchase_request_code && detail.purchase_request_code) {
        base.purchase_request_code = detail.purchase_request_code
      }
    } catch {
      // Bỏ qua nếu không lấy được chi tiết bổ sung
    }
  }

  if (!base.request_id && base.purchase_request_code) {
    try {
      const reqsRes = await client.get<any>('/requests', { params: { limit: 10 } })
      const items: any[] = Array.isArray(reqsRes.data?.items)
        ? reqsRes.data.items
        : Array.isArray(reqsRes.data)
          ? reqsRes.data
          : []
      const matched = items.find((r) => r.code === base.purchase_request_code)
      if (matched?.id) {
        base.request_id = Number(matched.id)
      }
    } catch {
      // Bỏ qua nếu không tra cứu được
    }
  }

  return { ...res, data: base }
}

export const getAgentRuns = async (params?: { limit?: number; offset?: number }) => {
  const limit = params?.limit ?? 20
  const offset = params?.offset ?? 0
  const res = await client.get<any>('/agent/runs', { params: { limit, offset } })
  const rawList: any[] = Array.isArray(res.data?.items)
    ? res.data.items
    : Array.isArray(res.data?.runs)
      ? res.data.runs
      : Array.isArray(res.data)
        ? res.data
        : []

  const items = rawList.map(normalizeAgentRun)
  const total =
    res.data?.total !== undefined && res.data?.total !== null
      ? Number(res.data.total)
      : items.length

  const page: AgentRunsPage = { total, items }
  return { ...res, data: page }
}

export const getAgentRunDetail = async (runId: number) => {
  const res = await client.get<any>(`/agent/runs/${runId}`)
  return { ...res, data: normalizeAgentRun(res.data || {}) }
}

export const hideAgentRun = (id: number) => client.delete(`/agent/runs/${id}`)

export const hideAllAgentRuns = () => client.delete<{ hidden: number }>('/agent/runs')

export const restoreAgentRun = (id: number) =>
  client.post<{ id: number; restored: boolean }>(`/agent/runs/${id}/restore`)
