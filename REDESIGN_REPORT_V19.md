# REDESIGN REPORT V19 — Sửa ô "Nhật ký công cụ" & `RunSlip` (Kiểm chứng cuối Phần A)

**Phạm vi:** chỉ chỉnh mã frontend (`frontend/src/components/ToolTimeline.tsx`, `frontend/src/pages/AgentChat.tsx`, `frontend/src/components/RunSlip.tsx`, `frontend/verify.mjs`). Không thay đổi backend, quy tắc Q1–Q10, SCORE, dự báo, RAG, cấu hình hay dữ liệu. Không ghi bản ghi mới vào DB thật `procurement` (`MAX(agent_runs.id) = 1408`, `MAX(purchase_requests.id) = 2067` giữ nguyên trước và sau kiểm chứng).

---

## 1. Trích phần code đã sửa

### 1.1 `frontend/src/components/ToolTimeline.tsx`
- Giữ nguyên 5 bước trong `TOOL_STEPS` (cùng chế độ `idle` và `pending`).
- Tách riêng bảng nhãn `LOOKUP_TOOL_LABELS` cho 4 công cụ tra cứu, hàm `getToolLabel` giữ nguyên `tool_name` với công cụ lạ (không bỏ qua), và hàm dùng chung `classifyToolCalls` phân loại lần chạy thành `pr_flow` / `lookup` / `none`.
- Chế độ `done`:
  - `pr_flow`: giữ nguyên 5 dòng `01`–`05`, nối thêm các dòng tra cứu `T1`, `T2`, … bên dưới nếu có.
  - `lookup`: chỉ hiện các dòng công cụ đã gọi theo đúng thứ tự (`T1`, `T2`, …), không gộp khi gọi lặp, hiện đủ nhãn, `tool_name`, trạng thái `Thành công` / `Lỗi` và thời gian chạy (kèm hộp lỗi như hiện tại).
  - `none`: hiện 1 dòng "Phiên này không gọi công cụ nào."

```tsx
export const LOOKUP_TOOL_LABELS: Record<string, string> = {
  search_contract_clauses: 'Tra cứu điều khoản hợp đồng',
  query_purchase_requests: 'Tra cứu phiếu đề xuất',
  get_purchase_request_audit: 'Lịch sử kiểm toán phiếu',
  get_supplier_compliance: 'Tuân thủ hợp đồng của NCC',
}

const TOOL_STEP_BY_NAME = new Map(TOOL_STEPS.map((s) => [s.name, s]))

export function getToolLabel(toolName: string): string {
  return TOOL_STEP_BY_NAME.get(toolName)?.title ?? LOOKUP_TOOL_LABELS[toolName] ?? toolName
}

export function classifyToolCalls(toolCalls: AgentToolCall[] = []): ToolRunClassification {
  const prCallsByName = new Map<string, AgentToolCall>()
  const lookupCalls: AgentToolCall[] = []

  for (const tc of toolCalls) {
    if (!tc) continue
    if (TOOL_STEP_BY_NAME.has(tc.tool_name)) {
      if (!prCallsByName.has(tc.tool_name)) {
        prCallsByName.set(tc.tool_name, tc)
      }
    } else {
      lookupCalls.push(tc)
    }
  }

  const prStepCount = TOOL_STEPS.filter((s) => prCallsByName.has(s.name)).length
  const kind: ToolRunKind =
    prStepCount > 0 ? 'pr_flow' : lookupCalls.length > 0 ? 'lookup' : 'none'

  return { kind, prCallsByName, prStepCount, lookupCalls, totalCalls: toolCalls.length }
}
```

### 1.2 `frontend/src/pages/AgentChat.tsx`
- Dùng `classifyToolCalls(toolCalls)` thay cho bộ đếm chỉ duyệt `TOOL_STEPS`:
  - `pr_flow`: `Nhật ký công cụ: x/5 bước` (+ `· +n tra cứu` nếu có gọi thêm công cụ tra cứu, ngăn cách bằng `·` sau 5 ô).
  - `lookup`: `Nhật ký công cụ: n công cụ tra cứu · t s`, chỉ vẽ các ô `✓`/`✕` của công cụ đã gọi, không vẽ 5 ô `—`.
  - `none`: `Nhật ký công cụ: không gọi công cụ`.
- Khối "Kết quả thực thi quy trình": khi `toolClass.kind === 'lookup'`, thay khối lớn bằng 1 dòng nhỏ màu chữ phụ.

```tsx
const toolLogTitle = useMemo(() => {
  const durSuffix = toolTotalMs > 0 ? ` · ${fmtNumber(toolTotalSec, 2)} s` : ''
  if (toolClass.kind === 'pr_flow') {
    const extra =
      toolClass.lookupCalls.length > 0 ? ` · +${toolClass.lookupCalls.length} tra cứu` : ''
    return `Nhật ký công cụ: ${toolClass.prStepCount}/${TOOL_STEPS.length} bước${extra}${durSuffix}`
  }
  if (toolClass.kind === 'lookup') {
    return `Nhật ký công cụ: ${toolClass.lookupCalls.length} công cụ tra cứu${durSuffix}`
  }
  if (
    activeRun?.tool_calls === undefined &&
    typeof activeRun?.tool_calls_count === 'number' &&
    activeRun.tool_calls_count > 0
  ) {
    return `Nhật ký công cụ: ${activeRun.tool_calls_count} công cụ`
  }
  return 'Nhật ký công cụ: không gọi công cụ'
}, [toolClass, toolTotalMs, toolTotalSec, activeRun?.tool_calls, activeRun?.tool_calls_count])
```

```tsx
) : toolClass.kind === 'lookup' ? (
  <p className="text-xs text-ink-3">
    Phiên tra cứu: Agent chỉ trả lời, không lập phiếu.
  </p>
) : (
  <div className="slip bg-card/85 opacity-85 border border-rule p-5 space-y-3">
    {/* Giữ nguyên khối hiện tại cho luồng lập phiếu không tạo phiếu */}
  </div>
)}
```

### 1.3 `frontend/src/components/RunSlip.tsx`
- Bỏ mặc định `?? 5`, ưu tiên `run.tool_calls.length`, sau đó `run.tool_calls_count`, không có cả hai thì hiện `—`.

```tsx
const toolCallsCount = Array.isArray(run.tool_calls)
  ? run.tool_calls.length
  : typeof run.tool_calls_count === 'number' && Number.isFinite(run.tool_calls_count)
    ? run.tool_calls_count
    : null
```

```tsx
<div>
  <span className="text-[11px] text-ink-3 block">Công cụ đã gọi</span>
  <span className="font-semibold text-ink">
    {toolCallsCount === null ? '—' : `${toolCallsCount} công cụ`}
  </span>
</div>
```

### 1.4 `frontend/verify.mjs`
- Bổ sung kiểm tra tĩnh (`RunSlip.tsx` không còn `?? 5`) và assert runtime cho `TOOL_STEPS`, `LOOKUP_TOOL_LABELS`, `getToolLabel` (kể cả công cụ tên lạ), và `classifyToolCalls` (rỗng, tra cứu gọi lặp + tên lạ, luồng lập phiếu kèm công cụ tra cứu). `node verify.mjs` đạt (`All frontend self-check assertions passed.`).

---

## 2. Bảng ảnh chụp (`docs/screenshots/v19/`)

| Ảnh | Kích thước | Trường hợp (Phiên / Tài khoản) | Kết quả quan sát |
|---|---|---|---|
| `docs/screenshots/v19/01-audit-collapsed-1440x900.png` | 1440×900 | Phiên kiểm toán `#1407` (`admin@poc.local`), ô thu gọn | Hiện `Nhật ký công cụ: 1 công cụ tra cứu · 0,22 s` và 1 ô `✓`, không còn 5 ô `—` |
| `docs/screenshots/v19/01-audit-collapsed-1024x768.png` | 1024×768 | Phiên kiểm toán `#1407` (`admin@poc.local`), ô thu gọn | Giữ nguyên breakpoint `xl` (nút `Lịch sử`), hiện đúng `1 công cụ tra cứu · 0,22 s` và 1 ô `✓` |
| `docs/screenshots/v19/02-audit-expanded-1440x900.png` | 1440×900 | Phiên kiểm toán `#1407` (`admin@poc.local`), ô mở rộng | Hiện dòng `T1`, nhãn `Tra cứu phiếu đề xuất`, `query_purchase_requests`, `Thành công · 218 ms` |
| `docs/screenshots/v19/03-contract-collapsed-1440x900.png` | 1440×900 | Phiên hỏi hợp đồng `#1404` (`manager@poc.local`, `search_contract_clauses`) | Hiện `1 công cụ tra cứu · 0,24 s`, 1 ô `✓`, câu trả lời có link trích dẫn, 1 dòng nhỏ "Phiên tra cứu: Agent chỉ trả lời, không lập phiếu." |
| `docs/screenshots/v19/04-pr-flow-collapsed-1440x900.png` | 1440×900 | Phiên lập phiếu `#1171` (`admin@poc.local`, `PR-20261205-0001`) | Vẫn `Nhật ký công cụ: 5/5 bước · 1,66 s`, 5 ô `✓`, giữ nguyên khối phiếu đề xuất nháp |
| `docs/screenshots/v19/05-runslip-1440x900.png` | 1440×900 | Thẻ `RunSlip` trên hộp thoại Dashboard (dữ liệu stub từ `#1407`, không ghi DB) | Hiện `Công cụ đã gọi: 1 công cụ` (không còn `5 bước`), bên dưới `ToolTimeline` hiện `T1 Tra cứu phiếu đề xuất` |

---

## 3. JSON kiểm tra tự động trên trang (`docs/evidence/CHOT_SO_LIEU/frontend_v19_dom.json`)

```json
{
  "checked_at": "2026-12-09T12:34:27.994Z",
  "db_writes_performed": 0,
  "runs": [
    {
      "case": "audit_1407_collapsed",
      "run_id": 1407,
      "api_tool_names": ["query_purchase_requests"],
      "api_tool_calls_length": 1,
      "dom_heading": "Nhật ký công cụ: 1 công cụ tra cứu · 0,22 s",
      "dom_displayed_count": 1,
      "dom_badges": [{ "symbol": "✓", "title": "Tra cứu phiếu đề xuất" }],
      "has_lookup_one_liner": true,
      "has_stopped_before_draft": false,
      "count_matches_api": true,
      "nonempty_not_zero": true
    },
    {
      "case": "audit_1407_expanded",
      "run_id": 1407,
      "api_tool_names": ["query_purchase_requests"],
      "api_tool_calls_length": 1,
      "dom_heading": "Nhật ký công cụ: 1 công cụ tra cứu · 0,22 s",
      "dom_displayed_count": 1,
      "dom_expanded": true,
      "dom_timeline_rows": [
        {
          "text": "T1 Tra cứu phiếu đề xuấtquery_purchase_requests Thành công · 218 ms",
          "code": "query_purchase_requests"
        }
      ],
      "count_matches_api": true,
      "nonempty_not_zero": true
    },
    {
      "case": "zero_tools_1405",
      "run_id": 1405,
      "api_tool_names": [],
      "api_tool_calls_length": 0,
      "dom_heading": "Nhật ký công cụ: không gọi công cụ",
      "dom_displayed_count": 0,
      "count_matches_api": true,
      "nonempty_not_zero": true
    },
    {
      "case": "pr_flow_1171_collapsed",
      "run_id": 1171,
      "api_tool_names": [
        "get_stock_risk",
        "get_forecasts_summary",
        "get_supplier_quotes",
        "evaluate_supplier_options",
        "create_purchase_request"
      ],
      "api_tool_calls_length": 5,
      "dom_heading": "Nhật ký công cụ: 5/5 bước · 1,66 s",
      "dom_displayed_count": 5,
      "count_matches_api": true,
      "nonempty_not_zero": true
    },
    {
      "case": "contract_1404_collapsed",
      "run_id": 1404,
      "api_tool_names": ["search_contract_clauses"],
      "api_tool_calls_length": 1,
      "dom_heading": "Nhật ký công cụ: 1 công cụ tra cứu · 0,24 s",
      "dom_displayed_count": 1,
      "dom_badges": [{ "symbol": "✓", "title": "Tra cứu điều khoản hợp đồng" }],
      "has_lookup_one_liner": true,
      "count_matches_api": true,
      "nonempty_not_zero": true
    },
    {
      "case": "contract_1404_expanded",
      "run_id": 1404,
      "api_tool_names": ["search_contract_clauses"],
      "api_tool_calls_length": 1,
      "dom_expanded": true,
      "dom_timeline_rows": [
        {
          "text": "T1 Tra cứu điều khoản hợp đồngsearch_contract_clauses Thành công · 240 ms",
          "code": "search_contract_clauses"
        }
      ],
      "count_matches_api": true,
      "nonempty_not_zero": true
    },
    {
      "case": "audit_1408_expanded",
      "run_id": 1408,
      "api_tool_names": ["get_purchase_request_audit"],
      "api_tool_calls_length": 1,
      "dom_heading": "Nhật ký công cụ: 1 công cụ tra cứu · 0,18 s",
      "dom_displayed_count": 1,
      "dom_timeline_rows": [
        {
          "text": "T1 Lịch sử kiểm toán phiếuget_purchase_request_audit Thành công · 180 ms",
          "code": "get_purchase_request_audit"
        }
      ],
      "count_matches_api": true,
      "nonempty_not_zero": true
    },
    {
      "case": "contract_1373_duplicate_expanded",
      "run_id": 1373,
      "api_tool_names": ["search_contract_clauses", "search_contract_clauses"],
      "api_tool_calls_length": 2,
      "dom_heading": "Nhật ký công cụ: 2 công cụ tra cứu · 0,21 s",
      "dom_displayed_count": 2,
      "dom_badges": [
        { "symbol": "✕", "title": "Tra cứu điều khoản hợp đồng: Lỗi" },
        { "symbol": "✓", "title": "Tra cứu điều khoản hợp đồng" }
      ],
      "dom_timeline_rows": [
        {
          "text": "T1 Tra cứu điều khoản hợp đồngsearch_contract_clauses Lỗi · 1 ms Lỗi: Lỗi thực thi tool 'search_contract_clauses': search_contract_clauses() got an unexpected keyword argument 'product_id'",
          "code": "search_contract_clauses"
        },
        {
          "text": "T2 Tra cứu điều khoản hợp đồngsearch_contract_clauses Thành công · 207 ms",
          "code": "search_contract_clauses"
        }
      ],
      "count_matches_api": true,
      "nonempty_not_zero": true
    }
  ],
  "runslip_checks": [
    {
      "case": "runslip_missing_tool_data_mock",
      "expected": "—",
      "actual": "—",
      "no_fake_5_steps": true
    },
    {
      "case": "runslip_1_lookup_tool_from_1407_mock",
      "expected": "1 công cụ",
      "actual": "1 công cụ",
      "no_fake_5_steps": true
    }
  ],
  "summary": {
    "total_run_checks": 8,
    "all_counts_match_api": true,
    "no_nonempty_shows_zero": true,
    "all_runslip_checks_passed": true
  }
}
```

---

## 4. Dòng cuối của `npm run build`

```text
✓ 2320 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                     1.10 kB │ gzip:   0.58 kB
dist/assets/index-qGSo0TyL.css     52.49 kB │ gzip:   9.54 kB
dist/assets/index-CTBpDxDt.js   1,065.83 kB │ gzip: 295.95 kB
✓ built in 14.00s
```

---

## 5. Những gì chưa đạt hoặc làm khác prompt

- **Mã phiên kiểm toán:** trong DB thật `procurement`, phiên `#1176` thuộc `manager@poc.local` (câu hỏi hợp đồng `search_contract_clauses`), không phải phiên kiểm toán `viewer@poc.local` như ảnh v18b. Vì vậy ảnh `01-audit-collapsed` và `02-audit-expanded` mở lại phiên kiểm toán thật `#1407` của `admin@poc.local` (`query_purchase_requests`), còn `03-contract-collapsed` mở lại phiên hỏi hợp đồng thật `#1404` của `manager@poc.local` (`search_contract_clauses`).
- **Ảnh `03-contract-collapsed`:** ở trạng thái thu gọn chỉ hiển thị `1 công cụ tra cứu · 0,24 s` và 1 ô `✓` (tooltip `Tra cứu điều khoản hợp đồng`), còn chuỗi `search_contract_clauses` chỉ hiện khi mở rộng và đã được xác nhận trong `frontend_v19_dom.json` (`contract_1404_expanded` và `contract_1373_duplicate_expanded`).
- **Ảnh `05-runslip`:** `RunSlip` chỉ được render trong hộp thoại chạy Agent trên trang `Dashboard` sau khi gọi `POST /api/agent/run`. Để không ghi bất kỳ bản ghi nào vào DB thật, kịch bản kiểm chứng đã chặn `POST /api/agent/run` ở tầng trình duyệt (CDP Fetch) để trả dữ liệu giả (kiểm chứng cả trường hợp thiếu dữ liệu → `—` và trường hợp 1 công cụ từ `#1407` → `1 công cụ`).
- **Kịch bản chưa có phiên lịch sử trong DB thật:** trường hợp luồng lập phiếu gọi kèm công cụ tra cứu (`x/5 bước · +n tra cứu`) và công cụ tên lạ (giữ nguyên `tool_name`) chưa có phiên thật trong lịch sử để chụp ảnh trực tiếp, nhưng đã được kiểm chứng bằng assert runtime trong `frontend/verify.mjs`.
