# PROMPT KIỂM CHỨNG CUỐI, PHẦN A (FRONTEND): sửa ô "Nhật ký công cụ"

> Giao **agent frontend**. Làm **trước** prompt Phần B (backend), vì Phần B sẽ commit và chốt checksum cả mã frontend.
> **Không đổi:** logic backend, quy tắc Q1–Q10, SCORE, dự báo, RAG, cấu hình, dữ liệu.
> **DB thật `procurement`:** không ghi. Không gửi câu hỏi Agent mới lên DB thật, vì mỗi câu sẽ tạo bản ghi lần chạy (run) mới, có thể cả phiếu đề xuất.
> **Bằng chứng:** `docs/evidence/CHOT_SO_LIEU/`. **Ảnh:** `docs/screenshots/v19/`.
> **Lỗi cần sửa:** ô "Nhật ký công cụ" hiện **"0/5 bước"** khi hỏi kiểm toán hoặc tra cứu hợp đồng (ảnh `docs/screenshots/v18b/06-after-viewer-chat-1440x900.png`), dù thực tế Agent đã gọi `query_purchase_requests`.

---

## A0. Nguyên nhân (Claude đã đọc code)
- `src/components/ToolTimeline.tsx`: `TOOL_STEPS` chỉ có **5 công cụ của luồng lập phiếu**: `get_stock_risk`, `get_forecasts_summary`, `get_supplier_quotes`, `evaluate_supplier_options`, `create_purchase_request`.
- `src/pages/AgentChat.tsx`:
  - dòng ~688: `calledStepsCount` chỉ đếm công cụ nằm trong `TOOL_STEPS`;
  - dòng ~1111: tiêu đề `Nhật ký công cụ: {calledStepsCount}/{TOOL_STEPS.length} bước`;
  - dòng ~1117: 5 ô vuông chỉ vẽ theo `TOOL_STEPS`.
- `ToolTimeline` ở chế độ `done` cũng chỉ duyệt `TOOL_STEPS`. Mở rộng ra vẫn thấy 5 dòng "Không gọi", còn công cụ thật đã gọi thì **không hiện**.
- Backend hiện có **4 công cụ tra cứu** nằm ngoài luồng lập phiếu (`DATA_TOOL_NAMES` trong `backend/agent/orchestrator.py`), nên câu hỏi hợp đồng cũng bị lỗi này:
  - `search_contract_clauses`;
  - `query_purchase_requests`;
  - `get_purchase_request_audit`;
  - `get_supplier_compliance`.
- `src/components/RunSlip.tsx` dòng ~320: `run.tool_calls_count ?? run.tool_calls?.length ?? 5` → khi không có dữ liệu thì tự hiện "5 bước". Đây là số bịa.
- Khối "KẾT QUẢ THỰC THI QUY TRÌNH" (AgentChat dòng ~1350–1375): với câu hỏi tra cứu thuần, khối này ghi "Agent đã dừng trước bước *Lập phiếu NHÁP*". Câu này nghe như quy trình bị dở dang, trong khi câu hỏi vốn không yêu cầu lập phiếu.

## A1. Sửa
1. **Thêm nhãn cho 4 công cụ tra cứu** (tách riêng, **không** thêm vào `TOOL_STEPS`, để giữ nguyên 5 bước của luồng lập phiếu):

   | `tool_name` | Nhãn tiếng Việt |
   |---|---|
   | `search_contract_clauses` | Tra cứu điều khoản hợp đồng |
   | `query_purchase_requests` | Tra cứu phiếu đề xuất |
   | `get_purchase_request_audit` | Lịch sử kiểm toán phiếu |
   | `get_supplier_compliance` | Tuân thủ hợp đồng của NCC |

   - Công cụ có tên lạ (không nằm trong 9 tên trên) vẫn phải hiện, dùng nguyên `tool_name` làm nhãn. **Không được bỏ qua.**
2. **Phân loại lần chạy theo các công cụ đã gọi thật** (`activeRun.tool_calls`), không đoán theo câu hỏi:
   - **Luồng lập phiếu:** có ít nhất 1 công cụ trong `TOOL_STEPS` → giữ nguyên tiêu đề `x/5 bước` và 5 ô.
     - Nếu có gọi thêm công cụ tra cứu: hiện thêm sau 5 ô, ngăn bằng dấu `·`. Mỗi công cụ tra cứu là 1 ô ✓/✕ có `title` là nhãn. Tiêu đề thành `x/5 bước · +n tra cứu`.
   - **Lần chạy tra cứu:** chỉ gọi công cụ ngoài `TOOL_STEPS` → tiêu đề `Nhật ký công cụ: n công cụ tra cứu · t s`, các ô ✓/✕ là các công cụ đã gọi. **Không** hiện 5 ô "—" của luồng lập phiếu.
   - **Không gọi công cụ nào:** `Nhật ký công cụ: không gọi công cụ`.
   - **Quy tắc bắt buộc:** khi `tool_calls` khác rỗng, số hiện ra **không bao giờ được là 0**.
3. **`ToolTimeline` chế độ `done`:**
   - **Luồng lập phiếu:** vẫn hiện 5 dòng như cũ, thêm các dòng tra cứu (nếu có) ở dưới.
   - **Lần chạy tra cứu:** chỉ hiện các dòng công cụ đã gọi, theo thứ tự gọi. Mỗi dòng có:
     - số thứ tự `T1`, `T2`, …;
     - nhãn và `tool_name`;
     - thời gian chạy;
     - trạng thái Thành công hoặc Lỗi (kèm nội dung lỗi như hiện tại).
   - Gọi cùng một công cụ nhiều lần thì hiện đủ số lần gọi, không gộp.
4. **`RunSlip.tsx`:** bỏ giá trị mặc định `?? 5`. Lấy `tool_calls.length` hoặc `tool_calls_count`; nếu cả hai đều không có thì hiện `—`.
5. **Khối "Kết quả thực thi quy trình":**
   - Với **lần chạy tra cứu**, thay khối lớn bằng **1 dòng nhỏ** màu chữ phụ: "Phiên tra cứu: Agent chỉ trả lời, không lập phiếu."
   - Lần chạy của luồng lập phiếu mà không tạo phiếu thì **giữ nguyên** khối hiện tại.
6. **Giữ nguyên:**
   - chế độ `idle` (màn hình chào) và `pending` (đang chờ);
   - giao diện "Ledger & Slip", không dùng icon mới;
   - các breakpoint `xl`.

## A2. Nghiệm thu frontend
- **Không gửi câu hỏi mới lên DB thật.** Mở lại các phiên **đã có trong lịch sử**:
  - phiên kiểm toán (ví dụ phiên #1176, câu A15);
  - một phiên hỏi điều khoản hợp đồng;
  - một phiên lập phiếu đầy đủ.
  - Nếu tài khoản đang dùng không có phiên hỏi hợp đồng, dùng DB test hoặc dữ liệu giả của frontend, và ghi rõ điều đó trong báo cáo.
- **Ảnh chụp** (`docs/screenshots/v19/`, 1440×900; chụp thêm 1024×768 cho ảnh 01):

  | Ảnh | Trường hợp | Cần thấy |
  |---|---|---|
  | `01-audit-collapsed` | Phiên kiểm toán, ô thu gọn | "1 công cụ tra cứu" và 1 ô ✓ |
  | `02-audit-expanded` | Phiên kiểm toán, ô mở rộng | Dòng T1 "Tra cứu phiếu đề xuất", `query_purchase_requests`, thời gian chạy |
  | `03-contract-collapsed` | Phiên hỏi hợp đồng | `search_contract_clauses` |
  | `04-pr-flow-collapsed` | Phiên lập phiếu | Vẫn `5/5 bước`, giống trước khi sửa |
  | `05-runslip` | Thẻ lần chạy | Số công cụ đúng, không còn "5 bước" mặc định |

- **Kiểm tra tự động trên trang (ghi ra JSON `docs/evidence/CHOT_SO_LIEU/frontend_v19_dom.json`):**
  - với mọi phiên đã mở: số công cụ hiện trên tiêu đề bằng `tool_calls.length` lấy từ API;
  - không phiên nào có `tool_calls` khác rỗng mà lại hiện số 0.
- `npm run build` đạt.
- **Báo cáo** `REDESIGN_REPORT_V19.md`:
  - trích phần code đã sửa;
  - bảng ảnh;
  - JSON kiểm tra tự động;
  - dòng cuối của `npm run build`;
  - mục "Những gì chưa đạt hoặc làm khác prompt".

