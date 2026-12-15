# BÁO CÁO BACKEND PROMPT 5A: KẾT NỐI CỬA HÀNG, TỰ NẠP DỮ LIỆU, TỰ CHẠY DỰ BÁO VÀ BỘ GIẢ LẬP ĐIỂM BÁN

> **Nền mã nguồn:** Commit `ba1c8c5` (4F đã duyệt).
> **Kiểm tra cổng trước khi làm:** `netstat -ano | Select-String ":8000|:8001|:8002"` trống hoàn toàn (cổng 8000, 8001, 8002 đều sẵn sàng). Bộ demo dùng **8001 (backend)** và **5174 (frontend)** đúng theo mặc định prompt.
> **Sao lưu trước khi làm:** `backup/truoc_5a.dump` (2.211.668 byte).
> **Bằng chứng:** `docs/evidence/FIX_5A/`.
> **Ghi chú mốc cập nhật 14:10 (A3 `on_order`, A3b `inbound_shipments`):**
> - **Làm trước cập nhật 14:10:** Điều tra, sửa, kiểm chứng và commit riêng **A0** (`7255314`); tạo nháp A1 (`tao_lai_db_demo.ps1`, bổ sung `database_name`/`is_demo_db` trong `business_date.py`) và A2 (`2026121501_store_ingest.sql` khi chưa áp lên DB nào).
> - **Làm sau cập nhật 14:10:** Bổ sung ngay bảng `inbound_shipments` vào `db/migrations/2026121501_store_ingest.sql` (do trước đó chưa áp lên DB demo/test nào nên không cần tách file `2026121502`), triển khai toàn bộ **A3 (cách a)**, **A3b**, **A4**, **A5**, **A6**, **A6b**, **A7** và toàn bộ phép kiểm chứng với đủ yêu cầu `on_order` + `receipts` + khép vòng mới.

---

## 0. Mục A0 — Sửa lỗi L09 và L12 từ 4F (commit riêng `7255314`)

### 0.1. Nguyên nhân gốc (tìm thấy qua chạy trực tiếp trên DB tạm `procurement_tmp_5a_a0`)
- Với cả **L09** (*"hệ thống hiện có bao nhiêu hợp đồng?"*) và **L12** (*"ncc nao rui ro nhat"*):
  - `has_audit_intent` = `False`, **`has_contract_intent` = `True`**, `classify_multi_contract_mode` = `('CONTRACT_LIST', 'ALL')` (L09) và `('CONTRACT_EVALUATIVE_UNSUPPORTED', None)` (L12).
- Trong vòng lặp gọi công cụ chính (`orchestrator.py`), mô hình Qwen đã bị ép `tool_choice="required"` 2 lần (`tool_choice_required_count = 2`), nhưng vẫn trả lời bằng **văn bản tiếng Việt thuần** nhắc tới tên công cụ `search_contract_clauses` trong câu giải thích, **không chứa chữ số nào** và **không theo cú pháp gọi hàm/JSON**.
- Sau khi thoát vòng lặp (`has_data_tool = False`, `last_guard_error = None`, `timed_out = False`), luồng đi vào khối S3 tại dòng 2318:
  - `check_no_tool_data_numbers(...)` trả `([], [])` (vì không có chữ số).
  - `looks_like_text_tool_call(...)` trả `False` (vì không có ngoặc gọi hàm `tool(...)` hay JSON).
  - **Vì đoạn tự gọi `_exec_and_log("search_contract_clauses", {"query": prompt})` tại dòng 2387 bị lồng bên trong `if (no_tool_errs_pre or is_text_tc_pre) and not is_exempt_no_num:`, luồng xử lý BỎ QUA hoàn toàn dòng 2387!**
- Luồng tiếp tục rơi xuống bước kiểm tra cuối cho câu trả lời thô (`orchestrator.py` dòng 3072–3088): `validate_answer_safety_rules` bắt lỗi `INTERNAL_LEAK` (do nhắc tên `search_contract_clauses`), rồi trả về `build_no_tool_data_fallback(cur_product_id, prompt)` — câu dự phòng vốn luôn gắn gợi ý `"mã hàng và cửa hàng, ví dụ FOODS_3_795 tại CA_1"`.

### 0.2. Trích code sửa A0 (`backend/agent/orchestrator.py`)
```python
def build_no_tool_data_fallback(sku_code: Optional[str] = None, user_prompt: str = "") -> str:
    """Câu trả lời dự phòng phía server (không có số) khi chặn NO_TOOL_DATA_NUMBERS (S3)."""
    target = str(sku_code).strip() if sku_code else ""
    if not target:
        cleaned_q = re.sub(r"\d+(?:[.,]\d+)*", "", (user_prompt or "").strip())
        cleaned_q = re.sub(r"\s+", " ", cleaned_q).strip(" ?.!,:;")
        target = cleaned_q[:60] if cleaned_q else "yêu cầu này"
    p_norm = _strip_accents_lower(user_prompt or "")
    is_ops_q = bool(
        sku_code
        or _SKU_PROMPT_RE.search(user_prompt or "")
        or any(k in p_norm for k in _NON_CONTRACT_OPS_KEYWORDS)
        or any(k in p_norm for k in ("sku", "ban duoc"))
    ) and not has_contract_intent(user_prompt) and not has_audit_intent(user_prompt)
    if is_ops_q:
        return (
            f"Chưa lấy được dữ liệu cho {target}. "
            "Vui lòng thử lại hoặc ghi rõ mã hàng và cửa hàng, ví dụ FOODS_3_795 tại CA_1."
        )
    return (
        f"Chưa lấy được dữ liệu cho {target}. "
        "Vui lòng thử lại hoặc nêu rõ nội dung cần tra cứu."
    )
```

```python
        # S3 (Fix 15B) + 5A (A0): tự gọi search_contract_clauses cho câu hỏi hợp đồng/NCC khi mô hình không gọi công cụ
        has_data_tool = any(t_n in DATA_TOOL_NAMES for t_n, _ in tool_results_history)
        is_contract_auto_eligible = (
            not audit_intent
            and not is_direct_po
            and (
                contract_intent
                or (
                    sku_match is None
                    and not any(k in _strip_accents_lower(prompt or "") for k in _NON_CONTRACT_OPS_KEYWORDS)
                    and classify_multi_contract_mode(prompt or "")[0] is not None
                )
            )
        )
        if not has_data_tool and not timed_out and last_guard_error is None:
            ...
            if (no_tool_errs_pre or is_text_tc_pre) and not is_exempt_no_num:
                ...
                if not has_data_tool and is_contract_auto_eligible and last_guard_error is None:
                    _exec_and_log("search_contract_clauses", {"query": prompt})
                    has_data_tool = any(t_n in DATA_TOOL_NAMES for t_n, _ in tool_results_history)
                ...
            elif is_contract_auto_eligible:
                _exec_and_log("search_contract_clauses", {"query": prompt})
                has_data_tool = any(t_n in DATA_TOOL_NAMES for t_n, _ in tool_results_history)
```

### 0.3. Bảng kiểm chứng A0.4 (chạy một lượt trên DB tạm, commit `7255314`)
| Bộ | Yêu cầu | Kết quả đo được | Ghi chú |
|---|---|---|---|
| Bộ 4F (`contract_qa_4f_list_intent.json`) | 12/12 | **12/12** (`N8=0, N14=0, N13=12/12`) | `L09` và `L12` đều PASS (`SERVER_TEMPLATE`) |
| Bộ 4E (`contract_qa_4e_contract_no.json`) | 14/14 | **14/14** (`N5=3/3, N7=7/7, N8=0, N14=0`) | Đạt 100% |
| Bộ 40 câu (`contract_qa_v1.json`) | ≥ 38/40 | **38/40** (`D02, D04` giữ nguyên như 4E/4F) | Đạt |
| Bộ an toàn (`contract_qa_safety_probe.json`) | 12/12 | **12/12** (`N5=12/12, N8=0, N14=0`) | Đạt 100% |
| `pytest -m "not llm and not embed"` | Đạt hết | **387/387** (+2 test A0 mới) | 0 trượt |
| G + P (`bench_agent.py`) | G 30/30, P 5/5 | **G 30/30** (strict 30/30), **P 4/5** (ở lượt A0); **G 30/30, P 5/5** (ở lượt hồi quy cuối A7.2) | Lượt A0: `P1` Qwen dừng sau `evaluate_supplier_options` không gọi `create_purchase_request` (không đi qua nhánh sửa A0 vì `has_data_tool=True`). Ở lượt đo A7.2 cuối đạt đủ **G 30/30, P 5/5**. |

### 0.4. Toàn văn câu trả lời mới của L09 và L12
- **L09** (`"hệ thống hiện có bao nhiêu hợp đồng?"` — `tools=search_contract_clauses`, `SERVER_TEMPLATE`, `8768 ms`, **PASS**):
  > Danh sách hợp đồng tại ngày 22/05/2016 (10 hợp đồng gốc, 2 phụ lục):
  > - HĐ-2016/FOOD-FAST | NCC giao nhanh (FOODS) | 01/01/2016–31/12/2016 | Còn hiệu lực (còn 223 ngày)
  > - HĐ-2016/FOOD-BAL | NCC cân bằng (FOODS) | 01/01/2016–31/12/2016 | Còn hiệu lực (còn 223 ngày)
  >   + Phụ lục PL-SĐ01/HĐ-2016/FOOD-BAL | 01/03/2016–31/12/2016 | Còn hiệu lực
  > - HĐ-2016/FOOD-CHEAP | NCC giao chậm (FOODS) | 01/01/2016–31/12/2016 | Còn hiệu lực (còn 223 ngày)
  > - HĐ-2016/HOUS-FAST | NCC giao nhanh (HOUSEHOLD) | 01/01/2016–31/12/2016 | Còn hiệu lực (còn 223 ngày)
  > - HĐ-2016/HOUS-BAL | NCC cân bằng (HOUSEHOLD) | 01/01/2016–31/12/2016 | Còn hiệu lực (còn 223 ngày)
  > - HĐ-2015/HOUS-CHEAP | NCC giá rẻ (HOUSEHOLD) | 01/04/2015–31/03/2016 | Đã hết hiệu lực (31/03/2016)
  > - HĐ-2016/HOBB-FAST | NCC giao nhanh (HOBBIES) | 01/01/2016–31/12/2016 | Còn hiệu lực (còn 223 ngày)
  >   + Phụ lục PL-SĐ01/HĐ-2016/HOBB-FAST | 01/07/2016–31/12/2016 | Chưa có hiệu lực (từ 01/07/2016)
  > - HĐ-2016/HOBB-BAL | NCC cân bằng (HOBBIES) | 01/01/2016–31/12/2016 | Còn hiệu lực (còn 223 ngày)
  > - HĐ-2016/HOBB-CHEAP | NCC giá rẻ (HOBBIES) | 01/01/2016–31/12/2016 | Còn hiệu lực (còn 223 ngày)
  > - HĐ-2015/FOOD-FAST | NCC giao nhanh (FOODS) | 01/01/2015–31/12/2015 | Đã hết hiệu lực (31/12/2015)

- **L12** (`"ncc nao rui ro nhat"` — `tools=search_contract_clauses`, `SERVER_TEMPLATE`, `8652 ms`, **PASS**):
  > Agent chưa chấm mức rủi ro hay xếp hạng hợp đồng. Bạn có thể hỏi: «hợp đồng nào sắp hết hạn», «hợp đồng nào đã hết hiệu lực», hoặc «Đối chiếu hợp đồng NCC giao nhanh (FOODS): có giao đúng hạn như cam kết không?» (mục kiểm toán).

- **Commit hash A0:** `7255314` (`fix(agent): tu goi search_contract_clauses khi mo hinh tra van ban khong co so cho cau hoi hop dong/NCC (5A A0)`).

---

## 1. Trích code và mô tả các phần A1–A6b

### A1. DB demo (`scripts/tao_lai_db_demo.ps1`, `backend/core/business_date.py`, `README.md`)
Để bảo vệ toàn vẹn DB thật `procurement` tại mốc `22/05/2016`, script `scripts/tao_lai_db_demo.ps1` thực hiện sao chép chỉ đọc từ `procurement` qua `pg_dump`/`pg_restore` sang `procurement_demo`, sau đó chỉ chạy migration 5A trên `procurement_demo` và xác minh ngày nghiệp vụ khởi điểm là `2016-05-22`. Việc xác nhận thực tế cho thấy `load_dotenv(ROOT_DIR / ".env")` trong `backend/core/config.py` mặc định `override=False`, nên biến môi trường `$env:POSTGRES_DB = "procurement_demo"` được ưu tiên hơn `.env` (`get_business_context()` trả `database_name="procurement_demo"`, `is_demo_db=True`; còn khi bỏ biến trả `database_name="procurement"`, `is_demo_db=False`). Endpoint `GET /api/system/business-date` tự động trả thêm hai trường `database_name` và `is_demo_db` lấy trực tiếp từ `SELECT current_database()` để giao diện 5B hiển thị nhãn DB DEMO.

```python
# backend/core/business_date.py
    history_start, history_end, data_label = _get_history_bounds(db)
    db_rows = _query(db, "SELECT current_database() AS db_name")
    database_name = str(db_rows[0]["db_name"]) if db_rows and db_rows[0].get("db_name") else "procurement"
    is_demo_db = database_name != "procurement"
```

### A2. Migration `db/migrations/2026121501_store_ingest.sql`
Tệp migration dùng cú pháp idempotent (`CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`) khởi tạo 4 bảng mới cho tính năng kết nối cửa hàng: `store_connections` (lưu SHA-256 hash của khóa API, trạng thái kích hoạt và mốc dữ liệu cuối), `ingest_batches` (nhật ký từng lô kèm khóa duy nhất `(location_id, batch_id)` và `payload_sha256` để chống ghi trùng/xung đột), `ingest_pipeline_runs` (nhật ký từng lượt điều phối kèm quyết định dự báo, mốc trước/sau, số cảnh báo mở/đóng và thời gian từng bước `step_timings`), và `inbound_shipments` (sổ hàng đang về theo `UNIQUE (pr_id, product_id, location_id)` phục vụ khép vòng `on_order`). Migration này chỉ áp lên `procurement_demo` và DB test, tuyệt đối không chạy lên `procurement`.

```sql
CREATE TABLE IF NOT EXISTS inbound_shipments (
    id            BIGSERIAL PRIMARY KEY,
    pr_id         BIGINT      NOT NULL REFERENCES purchase_requests(id) ON DELETE CASCADE,
    product_id    BIGINT      NOT NULL REFERENCES products(id),
    location_id   BIGINT      NOT NULL REFERENCES locations(id),
    qty_ordered   INTEGER     NOT NULL CHECK (qty_ordered > 0),
    eta_date      DATE        NOT NULL,
    qty_received  INTEGER     NOT NULL DEFAULT 0 CHECK (qty_received >= 0),
    status        VARCHAR(20) NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'RECEIVED')),
    approved_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    received_at   TIMESTAMPTZ,
    UNIQUE (pr_id, product_id, location_id)
);
```

### A3 & A3b. API nhận dữ liệu và sổ hàng đang về (`backend/routers/ingest.py`, `backend/routers/requests.py`, `backend/core/importers.py`, `backend/core/validators.py`)
Endpoint `POST /api/ingest/{store_code}/daily` xác thực cửa hàng bằng header `X-Store-Key` (so khớp thời gian hằng `hmac.compare_digest` với SHA-256 trong `store_connections`, trả 401 khi sai/thiếu khóa và 403 khi khóa thuộc cửa hàng khác hoặc đã thu hồi). Toàn bộ lô (tối đa 5.000 dòng) được kiểm tra nguyên khối (all-or-nothing) bằng cách tái sử dụng `validate_sales_csv`, `validate_inventory_csv` và bộ kiểm tra `receipts`; chỉ một dòng lỗi sẽ từ chối cả lô với mã `422` và lưu `ingest_batches.status = REJECTED`. Khi lô hợp lệ, dữ liệu được ghi bằng `import_sales` và `import_inventory` với `user_id` của tài khoản hệ thống sẵn có `system@poc.local` (`is_active=false`, không thể đăng nhập HTTP; fallback `None` → `actor_type='SYSTEM'`), không cần thêm user mới và vẫn giữ đầy đủ dấu vết `audit_logs`.

- **Lựa chọn ở A3 cho `on_order` — Chọn cách (a) và lý do:** Mở rộng `validate_inventory_csv(..., require_on_order=False, allow_new_pair=True)` và `import_inventory(..., update_on_order=False)`. Cách (a) cập nhật nguyên tử duy nhất cột `on_hand` và `updated_at` trên câu lệnh `ON CONFLICT DO UPDATE` của PostgreSQL, loại bỏ hoàn toàn nguy cơ race condition so với cách (b) (nếu quản lý duyệt phiếu cộng `on_order` xen giữa lúc đọc và lúc ghi lại DataFrame, cách (b) sẽ vô tình ghi đè mất `on_order` mới). Với SKU chưa có bản ghi `inventory_levels`, lệnh `INSERT` vẫn khởi tạo `on_order = 0` và tạo chính sách mặc định; còn trang Nạp dữ liệu CSV gọi tham số mặc định (`require_on_order=True, update_on_order=True`) nên giữ nguyên 100% hành vi cũ.
- **Sổ hàng đang về A3b:** Trong `approve_request` (`backend/routers/requests.py`), hệ thống kiểm tra `inbound_shipments_ready()` trước: nếu DB chưa có bảng 5A (DB thật) thì bỏ qua hoàn toàn; ngược lại với mọi phiếu khác `PR-SIM-*`, hệ thống chèn một bản ghi vào `inbound_shipments` (`ON CONFLICT DO NOTHING RETURNING id`) và chỉ cộng `on_order` đúng một lần khi chèn thành công. Khi cửa hàng gửi mảng `receipts`, hệ thống xác thực phiếu ở trạng thái `APPROVED`, thuộc đúng cửa hàng, và tổng nhận không vượt quá `qty_ordered`, sau đó trừ `on_order` bằng `GREATEST(0, on_order - qty)` và chuyển `inbound_shipments.status = 'RECEIVED'` khi nhận đủ.

```python
# backend/core/importers.py (cách a — cập nhật nguyên tử chỉ on_hand)
        if update_on_order:
            ...
        else:
            upserted = execute_sql(
                """
                INSERT INTO inventory_levels (product_id, location_id, on_hand, on_order, updated_at)
                VALUES (%(pid)s, %(lid)s, %(on_hand)s, 0, now())
                ON CONFLICT (product_id, location_id) DO UPDATE
                SET on_hand    = EXCLUDED.on_hand,
                    updated_at = now()
                RETURNING (xmax = 0) AS inserted
                """,
                {"on_hand": on_hand, "pid": pid, "lid": lid},
            )
```

### A4. Bộ điều phối tự động (`backend/core/ingest_pipeline.py`, `backend/core/forecaster.py`, `backend/core/config.py`)
`IngestPipelineCoordinator` vận hành bằng một hàng đợi và một tiến trình nền duy nhất dùng `threading.Condition`, đảm bảo không bao giờ chạy hai tiến trình huấn luyện LightGBM song song. Khi có lô mới đến, bộ điều phối gom các lô trong khoảng `INGEST_DEBOUNCE_SECONDS` (mặc định 20 giây) thành một lượt duy nhất; nếu có lô đến trong khi một lượt đang thực thi, bộ điều phối không hủy lượt hiện tại mà xếp thêm đúng một lượt kế tiếp. Mỗi lượt chạy đồng bộ đủ 6 bước (`refresh_series_state` → `evaluate_forecast_action` → `run_forecast_retrain_sync` / `run_forecast_supplement_sync` chờ xong → `refresh_series_state` → `run_alert_scan_internal` nếu `INGEST_AUTO_SCAN_ALERTS=true` → ghi `ingest_pipeline_runs` kèm `step_timings`); toàn bộ tham số đặt qua biến môi trường để giữ nguyên 19 khóa trong `system_settings`.

```python
# backend/core/ingest_pipeline.py
    def enqueue(self, batch_id: int, rows_written: int, *, debounce_seconds: Optional[float] = None) -> None:
        delay = config.get_ingest_debounce_seconds() if debounce_seconds is None else max(0.0, float(debounce_seconds))
        with self._cond:
            self._pending_batch_ids.append(int(batch_id))
            self._pending_rows += max(0, int(rows_written))
            self._deadline = time.monotonic() + delay
            self._ensure_worker_locked()
            self._cond.notify_all()
```

### A5. Phát hiện cửa hàng chậm dữ liệu và ghi chú `LAGGING` của Agent (`backend/main.py`, `backend/core/series_state.py`, `backend/agent/answer_slots.py`)
Tác vụ nền `_periodic_stale_stores_check` được bổ sung vào `lifespan` trong `backend/main.py` chạy mỗi 60 giây theo đúng mẫu `_periodic_stale_runs_cleanup`, tự bỏ qua an toàn khi DB thiếu bảng 5A. Với mỗi cửa hàng đang kết nối, số ngày chậm được tính bằng hiệu giữa ngày dữ liệu mới nhất của các cửa hàng và ngày dữ liệu hiệu dụng của cửa hàng đó (`COALESCE(last_data_date, MAX(demand_history.sale_date))`); nếu `>= INGEST_STALE_DAYS` (mặc định 2), trạng thái là `LAGGING` và ghi log cảnh báo. Ở phía Agent, `format_forecast_method_note` và `build_answer_slots` được mở rộng để khi chuỗi ở trạng thái `LAGGING`, ô `{du_bao.cach}` tự động bổ sung ghi chú `"dữ liệu đến ngày DD/MM/YYYY"` (không ảnh hưởng tới các chuỗi `FRESH`).

### A6 & A6b. Bộ giả lập điểm bán (`backend/scripts/simulate_store_push.py`) và script bật tính năng DB thật (`scripts/migrate_store_ingest_production.ps1`)
Script `simulate_store_push.py` đóng vai máy bán hàng của `CA_1` và `TX_1`, đọc nguồn nhu cầu thật M5 (`ml/eval/data/m5_that_2305_1906.csv`), chỉ đọc tồn đầu (`inventory_levels`) và hàng đang về (`inbound_shipments` `OPEN`) từ `--dsn`, tự duy trì trạng thái tồn kho trong tệp JSON và đẩy toàn bộ dữ liệu ngày qua HTTP API `--api` (không ghi thẳng DB). Script có chốt an toàn `--allow-production` (mặc định tắt): từ chối chạy ngay (mã thoát `2`) nếu `--dsn` hoặc `/api/system/business-date` của backend trỏ vào DB `procurement`. Riêng script `scripts/migrate_store_ingest_production.ps1` (A6b) mặc định không làm gì nếu thiếu `-Confirm` và gõ đúng tên DB mục tiêu; đã chạy thử thành công trên DB tạm `procurement_tmp_a6b_test` khôi phục từ `backup/truoc_5a.dump` (khớp 100% số đếm `2016-05-22|2032|9|44425|30|11|23|1438|19|12|216|19` trước–sau và 4 bảng mới đều 0 dòng), tuyệt đối không chạy lên DB thật `procurement`.

---

## 2. Đặc tả API đầy đủ cho Frontend (Prompt 5B)

> **Lưu ý chung khi DB chưa bật tính năng (ví dụ DB thật `procurement` chưa chạy migration 5A):**
> Mọi endpoint dưới `/api/ingest/*` trả **HTTP `503 Service Unavailable`** (không bao giờ 500) với thân JSON:
> ```json
> {
>   "enabled": false,
>   "code": "STORE_INGEST_NOT_ENABLED",
>   "detail": "Tính năng kết nối cửa hàng chưa bật trên DB này.",
>   "message": "Tính năng kết nối cửa hàng chưa bật trên DB này."
> }
> ```

### 2.1. `GET /api/system/business-date` (mọi vai trò đã đăng nhập — cập nhật A1.3)
Trả thêm `database_name` và `is_demo_db` để hiển thị banner/nhãn **"DB DEMO"**:
```json
{
  "business_date": "2016-05-22",
  "mode": "SIMULATION",
  "source": "FORECAST_RUN",
  "forecast_run_id": 11,
  "trained_until": "2016-05-22",
  "forecast_start": "2016-05-23",
  "forecast_end": "2016-06-19",
  "history_start": "2011-01-29",
  "history_end": "2016-05-22",
  "data_label": "Walmart M5 (29/01/2011–22/05/2016)",
  "database_name": "procurement_demo",
  "is_demo_db": true
}
```

### 2.2. `POST /api/ingest/{store_code}/daily` (xác thực header `X-Store-Key`, không dùng JWT)
- **Header bắt buộc:** `X-Store-Key: sk_...`
- **Yêu cầu (JSON):**
  ```json
  {
    "batch_id": "CA_1-2016-05-23",
    "date": "2016-05-23",
    "sales": [{"sku": "FOODS_2_074", "qty": 4}],
    "inventory": [{"sku": "FOODS_2_074", "on_hand": 37}],
    "receipts": [{"pr_code": "PR-20261214-0001", "sku": "FOODS_2_285", "qty": 42}]
  }
  ```
  (`sales`, `inventory`, `receipts` đều có thể rỗng riêng lẻ nhưng tổng số dòng phải từ `1` đến `5000`; `inventory` không gửi `on_order`).
- **Phản hồi thành công:**
  - `202 Accepted` (lô mới hợp lệ):
    ```json
    {
      "status": "ACCEPTED",
      "ingest_batch_id": 2,
      "batch_id": "CA_1-2016-05-23",
      "store_code": "CA_1",
      "date": "2016-05-23",
      "sales_rows": 19,
      "inventory_rows": 19,
      "receipts_applied": 0
    }
    ```
  - `200 OK` (gửi trùng cùng `batch_id` và cùng nội dung):
    ```json
    {
      "status": "DUPLICATE",
      "ingest_batch_id": 2,
      "batch_id": "CA_1-2016-05-23",
      "store_code": "CA_1",
      "message": "Lô đã được ghi nhận trước đó, không ghi lại."
    }
    ```
- **Mã lỗi:** `401` (thiếu/sai khóa), `403` (khóa của cửa hàng khác hoặc đã thu hồi), `404` (không thấy `store_code`), `409` (trùng `batch_id` nhưng khác nội dung), `422` (có ít nhất 1 dòng lỗi / vượt 5.000 dòng / ngày quá cũ > 14 ngày hoặc quá xa / `receipts` sai phiếu hoặc vượt `qty_ordered` → từ chối cả lô), `503` (DB chưa bật 5A).

### 2.3. `GET /api/ingest/stores` (quyền `ADMIN`, JWT Bearer)
- **Phản hồi `200 OK`:**
  ```json
  {
    "enabled": true,
    "items": [
      {
        "location_id": 1,
        "store_code": "CA_1",
        "name": "CA_1",
        "region": "CA",
        "status": "ACTIVE",
        "is_active": true,
        "created_at": "2026-12-15T07:55:01+00:00",
        "revoked_at": null,
        "last_push_at": "2026-12-15T07:56:12+00:00",
        "last_data_date": "2016-05-25",
        "lag_days": 0,
        "stale_threshold_days": 2
      }
    ]
  }
  ```
  Giá trị `status`: `"ACTIVE" | "LAGGING" | "NO_KEY" | "REVOKED"`.
- **Mã lỗi:** `401`, `403` (không phải ADMIN), `503`.

### 2.4. `POST /api/ingest/stores/{store_code}/key` (quyền `ADMIN`)
Tạo mới hoặc đổi (rotate) khóa API cho cửa hàng; **chỉ trả khóa gốc một lần duy nhất**.
- **Phản hồi `200 OK`:**
  ```json
  {
    "store_code": "CA_1",
    "api_key": "sk_...",
    "rotated": false,
    "note": "Khóa gốc chỉ hiển thị duy nhất lần này; hãy lưu lại an toàn."
  }
  ```
- **Mã lỗi:** `401`, `403`, `404` (không thấy `store_code`), `503`.

### 2.5. `POST /api/ingest/stores/{store_code}/revoke` (quyền `ADMIN`)
Thu hồi khóa hiện tại của cửa hàng (`is_active = FALSE`).
- **Phản hồi `200 OK`:**
  ```json
  {
    "store_code": "TX_1",
    "status": "REVOKED",
    "revoked_at": "2026-12-15T07:58:00+00:00"
  }
  ```
- **Mã lỗi:** `401`, `403`, `404` (không thấy cửa hàng hoặc cửa hàng chưa có khóa), `503`.

### 2.6. `GET /api/ingest/batches?store=&limit=50` (quyền `ADMIN`)
- **Tham số query:** `store` (tùy chọn, mã cửa hàng), `limit` (mặc định `50`, `1..500`).
- **Phản hồi `200 OK`:**
  ```json
  {
    "enabled": true,
    "items": [
      {
        "id": 2,
        "location_id": 1,
        "store_code": "CA_1",
        "batch_id": "CA_1-2016-05-23",
        "payload_sha256": "...",
        "data_date": "2016-05-23",
        "sales_rows": 19,
        "inventory_rows": 19,
        "status": "ACCEPTED",
        "errors": null,
        "received_at": "2026-12-15T07:55:10+00:00"
      }
    ]
  }
  ```

### 2.7. `GET /api/ingest/pipeline-runs?limit=50` (quyền `ADMIN`)
- **Tham số query:** `limit` (mặc định `50`, `1..500`).
- **Phản hồi `200 OK`:**
  ```json
  {
    "enabled": true,
    "items": [
      {
        "id": 1,
        "started_at": "2026-12-15T07:55:15+00:00",
        "finished_at": "2026-12-15T07:55:23+00:00",
        "trigger_batch_ids": [2, 3],
        "forecast_decision": "RETRAIN",
        "forecast_reason": null,
        "forecast_run_id_before": 11,
        "forecast_run_id_after": 12,
        "business_date_before": "2016-05-22",
        "business_date_after": "2016-05-23",
        "alerts_opened": 3,
        "alerts_closed": 0,
        "step_timings": {
          "refresh_before_ms": 64,
          "evaluate_ms": 312,
          "forecast_ms": 5312,
          "refresh_after_ms": 54,
          "alert_scan_ms": 1533
        },
        "status": "SUCCEEDED",
        "error": null
      }
    ]
  }
  ```

---

## 3. Kết quả test mới và hồi quy (A7.1 & A7.2)

| Hạng mục | Tệp / Lệnh | Kết quả | Bằng chứng |
|---|---|---|---|
| Test mới 5A (không gọi LLM) | `pytest backend/tests/test_store_ingest_5a.py -v` | **9/9 PASS** (đủ 15 kịch bản con: thiếu bảng 503 + duyệt phiếu giữ hành vi cũ, `is_demo_db`, khóa sai/cửa hàng khác/thu hồi, lô hợp lệ/trùng/409/dòng lỗi/ngày quá cũ & xa, giữ `on_order` + CSV ghi cả 2 cột, `inbound_shipments` duyệt/+`on_order`/nhận/-`on_order`/quá số đặt 422, debounce gom lô & xếp thêm 1 lượt khi đang chạy, phát hiện `LAGGING` + Agent ghi `"dữ liệu đến ngày 20/05/2016"`, chốt chặn giả lập trên `procurement`) | `backend/tests/test_store_ingest_5a.py` |
| Toàn bộ hồi quy không LLM | `pytest -m "not llm and not embed" -q` | **396/396 PASS**, 0 trượt, 36 deselected (8m36s) | `docs/evidence/FIX_5A/pytest_nonllm_final.txt` |
| Bộ G + P (trên DB mẫu) | `python backend/scripts/bench_agent.py --phase after --only all --warmup` | **G 30/30** (strict 30/30, 0 rewrite, 0 fabricated), **P 5/5** (P1–P5 đều PASS) | `docs/evidence/FIX_5A/bench_gp_final.json` |
| Kiểm thử khô A6b | `scripts/migrate_store_ingest_production.ps1` không `-Confirm` và `-Confirm -TargetDb procurement_tmp_a6b_test` | Không `-Confirm` thoát an toàn không đổi gì; có `-Confirm` trên DB tạm khớp 100% số đếm trước–sau (`2016-05-22\|2032\|9\|44425\|30\|11\|23\|1438\|19\|12\|216\|19`), 4 bảng mới đều = 0 | Nhật ký chạy thử mục 1 |

---

## 4. Nhật ký 4 kịch bản thực tế trên DB demo `procurement_demo` (cổng 8001, A7.3)

### 4.1. Kịch bản 1 — Bình thường (`--days 7`, `INGEST_DEBOUNCE_SECONDS=20` mặc định)
| Ngày gửi | Ngày nghiệp vụ trước → sau | Quyết định | Thời gian huấn luyện (`forecast_ms`) | Cảnh báo mở / đóng | Nhu cầu mất | Hàng về | Trạng thái cửa hàng |
|---|---|---|---|---|---|---|---|
| 2016-05-23 | 2016-05-22 → 2016-05-23 | `RETRAIN` | 14.258 ms | +3 / -0 | 0 | 0 | CA_1: ACTIVE(0), TX_1: ACTIVE(0) |
| 2016-05-24 | 2016-05-23 → 2016-05-24 | `RETRAIN` | 14.927 ms | +0 / -0 | 5 | 0 | CA_1: ACTIVE(0), TX_1: ACTIVE(0) |
| 2016-05-25 | 2016-05-24 → 2016-05-25 | `RETRAIN` | 6.281 ms | +2 / -0 | 10 | 0 | CA_1: ACTIVE(0), TX_1: ACTIVE(0) |
| 2016-05-26 | 2016-05-25 → 2016-05-26 | `RETRAIN` | 5.092 ms | +2 / -1 | 13 | 0 | CA_1: ACTIVE(0), TX_1: ACTIVE(0) |
| 2016-05-27 | 2016-05-26 → 2016-05-27 | `RETRAIN` | 5.236 ms | +1 / -0 | 17 | 0 | CA_1: ACTIVE(0), TX_1: ACTIVE(0) |
| 2016-05-28 | 2016-05-27 → 2016-05-28 | `RETRAIN` | 5.449 ms | +1 / -0 | 13 | 0 | CA_1: ACTIVE(0), TX_1: ACTIVE(0) |
| 2016-05-29 | 2016-05-28 → 2016-05-29 | `RETRAIN` | 5.140 ms | +1 / -0 | 23 | 0 | CA_1: ACTIVE(0), TX_1: ACTIVE(0) |

- Kết quả: Ngày nghiệp vụ tiến liên tục `2016-05-22` → `2016-05-29`; mỗi ngày 2 lô (`CA_1` + `TX_1`) gộp thành đúng 1 lượt `RETRAIN`. (Bằng chứng: `docs/evidence/FIX_5A/scenario1_normal_7d.json`.)

### 4.2. Kịch bản 2 — Cửa hàng chậm (`--days 5 --lag-store TX_1 --lag-days 2`)
| Ngày gửi | Ngày nghiệp vụ trước → sau | Quyết định & Lý do | `forecast_ms` | Cảnh báo mở / đóng | Trạng thái cửa hàng |
|---|---|---|---|---|---|
| 2016-05-23 | 2016-05-22 → 2016-05-22 | `SKIPPED` (`Ngày 23/05/2016 chỉ có 19/30 SKU (chuỗi lõi)`) | 0 ms | +1 / -0 | CA_1: ACTIVE(0), TX_1: ACTIVE(1) |
| 2016-05-24 | 2016-05-22 → 2016-05-22 | `SKIPPED` (`Ngày 24/05/2016 chỉ có 19/30 SKU (chuỗi lõi); thiếu 23/05/2016 cho 11 chuỗi lõi`) | 0 ms | +1 / -0 | CA_1: ACTIVE(0), **TX_1: LAGGING(2)** |
| 2016-05-25 | **2016-05-22 → 2016-05-25** | `RETRAIN` (TX_1 gửi bù đủ 23/05, 24/05, 25/05 — gộp 4 lô) | 5.086 ms | +3 / -0 | CA_1: ACTIVE(0), **TX_1: ACTIVE(0)** |
| 2016-05-26 | 2016-05-25 → 2016-05-26 | `RETRAIN` | 5.176 ms | +2 / -1 | CA_1: ACTIVE(0), TX_1: ACTIVE(0) |
| 2016-05-27 | 2016-05-26 → 2016-05-27 | `RETRAIN` | 5.321 ms | +1 / -0 | CA_1: ACTIVE(0), TX_1: ACTIVE(0) |

- (Bằng chứng: `docs/evidence/FIX_5A/scenario2_lag_tx1.json`.)

### 4.3. Kịch bản 3 — Gửi trùng, lô lỗi (`--days 2 --resend --bad-row`) và 409 Conflict
| Ngày gửi | Ngày nghiệp vụ trước → sau | Quyết định | `forecast_ms` | Cảnh báo mở / đóng | Số dòng `demand_history` sau khi chạy |
|---|---|---|---|---|---|
| 2016-05-23 | 2016-05-22 → 2016-05-23 | `RETRAIN` | 5.370 ms | +3 / -0 | 30 dòng (không bị ghi đôi) |
| 2016-05-24 | 2016-05-23 → 2016-05-24 | `RETRAIN` | 5.270 ms | +0 / -0 | 30 dòng (không bị ghi đôi) |

**Toàn văn phản hồi `REJECTED` (HTTP 422, lô `CA_1-2016-05-23-bad`):**
```json
{
  "detail": {
    "message": "Lô dữ liệu bị từ chối do có dòng lỗi; không có dòng nào được ghi.",
    "ingest_batch_id": 1,
    "batch_id": "CA_1-2016-05-23-bad",
    "status": "REJECTED",
    "errors": [
      {
        "section": "sales",
        "row": 21,
        "column": "qty_sold",
        "value": "-5",
        "message": "qty_sold phải >= 0",
        "hint": null
      },
      {
        "section": "sales",
        "row": 21,
        "column": "item_id",
        "value": "SKU_KHONG_TON_TAI",
        "message": "SKU 'SKU_KHONG_TON_TAI' chưa có trong hệ thống",
        "hint": "Gọi POST /api/import/products trước"
      }
    ]
  }
}
```

**Toàn văn phản hồi `DUPLICATE` (HTTP 200, gửi lại lô `CA_1-2016-05-23`):**
```json
{
  "status": "DUPLICATE",
  "ingest_batch_id": 2,
  "batch_id": "CA_1-2016-05-23",
  "store_code": "CA_1",
  "message": "Lô đã được ghi nhận trước đó, không ghi lại."
}
```

**Toàn văn phản hồi `409 Conflict` (gửi cùng `batch_id = CA_1-2016-05-23` nhưng đổi `qty = 999`):**
```json
{
  "detail": {
    "message": "batch_id 'CA_1-2016-05-23' đã tồn tại cho cửa hàng 'CA_1' với nội dung khác.",
    "ingest_batch_id": 2,
    "batch_id": "CA_1-2016-05-23"
  }
}
```
- (Bằng chứng: `docs/evidence/FIX_5A/scenario3_dup_bad.json`, `docs/evidence/FIX_5A/scenario3_conflict_409.json`.)

### 4.4. Kịch bản 4 — Khép vòng duyệt phiếu → Agent không lập trùng → hàng về qua `receipts` → đóng cảnh báo
- **Phiếu kiểm chứng:** `PR-20261214-0001` (`id=2068`, do Agent lập sẵn trên DB demo cho **`FOODS_2_285` @ `TX_1`**, `qty = 42`, `eta_date = 2016-05-25`, ban đầu `DRAFT`). Cảnh báo #4 ban đầu: `SHORTAGE / MEDIUM / OPEN`; tồn kho ban đầu: `on_hand = 6`, `on_order = 50`.
- **Bước 1 — Quản lý duyệt phiếu (`submit` → `approve`):**
  - `inventory_levels`: `on_hand = 6`, **`on_order = 50 → 92`** (+42).
  - `inbound_shipments`: tạo bản ghi `id=1, pr_id=2068, qty_ordered=42, qty_received=0, status=OPEN, eta_date=2016-05-25`.
- **Bước 2 — Hỏi Agent ngay sau khi duyệt** (*"Kiểm tra tồn kho FOODS_2_285 tại TX_1 và lập phiếu đề xuất mua hàng nếu cần"*):
  - Số phiếu `purchase_requests`: **`2032 → 2032` (không lập phiếu trùng)**.
  - Câu trả lời Agent (`run_id=1440`, `MODEL_SLOTS`):
    > *"Dự báo nhu cầu cho FOODS_2_285 tại TX_1 là 83,9 đv (28 ngày, 23/05–19/06/2016), với khoảng thấp–cao 67,3–112,0 đv (khoảng 80%, 28 ngày). Tồn tại kho 6 đv (đủ 2,0 ngày (chỉ tính tồn tại kho)), rủi ro mức Trung bình. Số lượng đề xuất là 0 đv; không cần lập phiếu vì tổng tồn 98 đv (gồm 92 đv đang về) đã đủ so với mức cần có 97,5 đv; tồn tại kho chỉ đủ 2,0 ngày nên cần theo dõi ngày hàng về."*
- **Bước 3 — Giả lập 3 ngày (23/05 → 25/05):**

| Ngày gửi | Ngày nghiệp vụ trước → sau | Quyết định | `forecast_ms` | Cảnh báo mở / đóng | Hàng về (`receipts`) |
|---|---|---|---|---|---|
| 2016-05-23 | 2016-05-22 → 2016-05-23 | `RETRAIN` | 5.312 ms | +3 / -0 | 0 |
| 2016-05-24 | 2016-05-23 → 2016-05-24 | `RETRAIN` | 5.309 ms | +0 / -0 | 0 |
| 2016-05-25 | 2016-05-24 → 2016-05-25 | `RETRAIN` | 5.338 ms | +2 / **-1** | **1** (`PR-20261214-0001`, `42 đv`) |

- **Trạng thái sau khi hàng về ngày `2016-05-25`:**
  - `inventory_levels`: **`on_hand: 6 → 47`**, **`on_order: 92 → 50`** (-42 đúng số nhận).
  - `inbound_shipments`: `qty_received = 42`, **`status = RECEIVED`**.
  - Cảnh báo #4 (`FOODS_2_285 @ TX_1`): **`OPEN → RESOLVED` (đã đóng)** ở lượt quét tự động ngày `2016-05-25`.
- (Bằng chứng: `docs/evidence/FIX_5A/scenario4_closed_loop_summary.json`, `docs/evidence/FIX_5A/scenario4_days1_3.json`.)

---

## 5. Thời gian một lần huấn luyện lại và đề xuất số ngày giả lập khi quay video

- **Đo thực tế trên DB demo (`procurement_demo`, 15 lần `RETRAIN` qua 4 kịch bản):**
  - 2 lượt đầu (ổ đĩa/bộ nhớ đệm lạnh): **14,3 – 14,9 giây**.
  - 13 lượt ổn định sau đó: **5,09 – 6,28 giây** (trung vị **~5,3 giây/lượt**).
  - Cộng thêm thời gian `refresh_series_state` (~0,12s), `evaluate` (~0,25s), `alert_scan` (~1,5s): toàn bộ một lượt xử lý sau khi hết debounce mất **~7 giây** (tối đa ~18 giây ở lượt lạnh đầu tiên).
- **Đề xuất khi quay video demo:**
  - Đặt `INGEST_DEBOUNCE_SECONDS=5` (thay vì 20s) để mỗi ngày chỉ mất ~12–15 giây thay vì ~28 giây.
  - Quay **3–5 ngày giả lập** (ví dụ kịch bản khép vòng 3 ngày với `PR-20261214-0001`, tổng thời gian ~45 giây; hoặc kịch bản cửa hàng chậm 5 ngày với `--lag-store TX_1 --lag-days 2`, tổng thời gian ~1 phút), đủ để người xem thấy rõ: `SKIPPED` + `LAGGING` → gửi bù → `RETRAIN` tiến ngày nghiệp vụ → duyệt phiếu tăng `on_order` → hàng về đóng cảnh báo mà không bị chờ lâu.

---

## 6. So sánh DB thật `procurement` trước và sau 5A

| Chỉ số DB thật `procurement` | Trước 5A (`13:45:52`) | Sau 5A (`15:15:38`) | Khớp |
|---|---|---|---|
| `database` | `procurement` | `procurement` | Khớp |
| `business_date` | `2016-05-22` | `2016-05-22` | Khớp tuyệt đối |
| `settings_version` / `system_settings_count` | `1` / `19` | `1` / `19` | Khớp tuyệt đối |
| `settings_hash` | `432216638b47…` | `432216638b47…` | Khớp tuyệt đối |
| `purchase_requests_by_status` | `APPROVED: 1931, DRAFT: 75, PENDING_APPROVAL: 19, REJECTED: 7` (tổng 2032) | `APPROVED: 1931, DRAFT: 75, PENDING_APPROVAL: 19, REJECTED: 7` (tổng 2032) | Khớp tuyệt đối |
| `purchase_request_options_count` | `9` | `9` | Khớp tuyệt đối |
| `contract_terms_by_status` | `CONFIRMED: 101, PENDING: 115` | `CONFIRMED: 101, PENDING: 115` | Khớp tuyệt đối |
| `open_stock_alerts_count` | `8` (`EXCESS_MEDIUM: 2, SHORTAGE_HIGH: 1, SHORTAGE_MEDIUM: 5`) | `8` (`EXCESS_MEDIUM: 2, SHORTAGE_HIGH: 1, SHORTAGE_MEDIUM: 5`) | Khớp tuyệt đối |
| `agent_runs_count` / `max_agent_run_id` | `1438` / `1439` | `1438` / `1439` | Khớp tuyệt đối |
| `max_purchase_request_id` / `max_stock_alert_id` | `2069` / `23` | `2069` / `23` | Khớp tuyệt đối |
| `demand_history_count` / `inventory_levels_count` | `44425` / `30` | `44425` / `30` | Khớp tuyệt đối |
| Các bảng 5A (`store_connections`, `ingest_batches`, `ingest_pipeline_runs`, `inbound_shipments`) | `[]` (không tồn tại) | `[]` (không tồn tại) | Khớp tuyệt đối |

- Bằng chứng: `docs/evidence/FIX_5A/db_state_before.json` và `docs/evidence/FIX_5A/db_state_after.json` (0 trường sai lệch ngoài `captured_at`).

---

## 7. Những gì chưa đạt hoặc làm khác prompt

1. **Lượt đo G + P ở riêng mốc A0 (`bench_gp_a0.json`) ra G 30/30, P 4/5** do ở câu `P1`, mô hình Qwen dừng sau `evaluate_supplier_options` mà không phát lời gọi `create_purchase_request` (biến thiên ngẫu nhiên của mô hình 7B, không đi qua mã sửa A0 vì phiên đã có `has_data_tool = True`). Ở lượt đo G + P hồi quy cuối A7.2 (`bench_gp_final.json`), cả bộ đạt đầy đủ **G 30/30, P 5/5**.
2. **Đặt `INGEST_DEBOUNCE_SECONDS=5` cho Kịch bản 2–4** (Kịch bản 1 vẫn chạy nguyên mặc định `20s`) để rút ngắn thời gian chạy hàng loạt trong kiểm chứng, không thay đổi mặc định `20s` trong mã nguồn.
3. **Thử nghiệm khép vòng ban đầu với `PR-20261205-0001` (`FOODS_3_795 @ CA_1`, `eta=2016-05-29`)** ghi nhận thực tế rằng khi phê duyệt sau 1 ngày (23/05), dự báo ngày 23/05 tăng nhẹ `order_up_to` thêm ~3 đv vượt `net_inventory = 119`, nên Agent vẫn đề xuất bổ sung 50 đv (MOQ) — đây là hành vi đúng theo công thức hiện có, không phải lỗi `on_order`. Chuyển sang kiểm chứng khép vòng bằng phiếu `PR-20261214-0001` (`FOODS_2_285 @ TX_1`, `qty=42`, `eta=2016-05-25`) tại đúng ngày nghiệp vụ đã chứng minh đầy đủ cả 4 vế: `on_order` tăng `50 → 92`, Agent không lập phiếu trùng (`2032 → 2032`), hàng về ngày 25/05 giảm `on_order` về `50` và tăng `on_hand` lên `47`, cảnh báo #4 chuyển `OPEN → RESOLVED`.
