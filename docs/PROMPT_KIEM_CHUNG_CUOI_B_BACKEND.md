# PROMPT KIỂM CHỨNG CUỐI, PHẦN B (BACKEND): chốt mã, chạy kiểm chứng đầy đủ, chốt số liệu luận văn

> Giao **agent backend**. **Chỉ bắt đầu khi Phần A (frontend, `REDESIGN_REPORT_V19.md`) đã xong**, vì bước B1 commit và chốt checksum cả mã frontend.
> Chỉ được sửa code ở **bước B00** (2 câu chữ trong câu trả lời kiểm toán). Từ B1 trở đi **không sửa code**, chỉ commit, chạy kiểm chứng và tổng hợp số liệu.
> **Không đổi:** quy tắc Q1–Q10, SCORE, dự báo, RAG, validator, cấu hình, dữ liệu.
> **DB thật `procurement`:** không ghi. Không gửi câu hỏi Agent mới lên DB thật.
> **`backup/` chỉ chứa `.dump`.** **Bằng chứng:** `docs/evidence/CHOT_SO_LIEU/`.

---

## 0. Claude đối chiếu 4C (08/12/2026)
- **Đạt:**
  - bộ kiểm toán 30/30, các bộ đếm lỗi đều bằng 0;
  - A13–A15 khớp SQL, tách nguồn đúng, phiếu lập qua hệ thống luôn đứng đầu danh sách;
  - G 30/30, P 5/5; `pytest` 341 test không gọi mô hình và 28 test có gọi mô hình đều đạt;
  - mã được chốt trước rồi mới chạy một lượt, kiểm chứng mất khoảng 27 phút.
- **Còn lại:**
  1. `git_dirty = True`: số liệu chưa gắn với một commit sạch.
  2. Ô "Nhật ký công cụ" hiện "0/5 bước" khi hỏi tra cứu: đã giao riêng cho frontend ở Phần A.
- **Phần A (V19) đã đạt** (09/12/2026). Hai phiên #1409, #1410 lúc 19:38–19:39 ngày 09/12 là người dùng tự hỏi, không phải lỗi. Từ B0 trở đi người dùng sẽ không hỏi Agent trên ứng dụng.
- **Lỗi câu chữ phát hiện trên DB thật** (ảnh `docs/screenshots/v19/01-audit-collapsed-1440x900.png`, phiên #1407). NCC giao chậm (FOODS) trên DB thật **chỉ có phiếu lịch sử mô phỏng** (chưa có phiếu nào lập qua hệ thống và đã duyệt), nhưng câu trả lời viết:
  > "…là 156 phiếu, tổng 18.506,00 USD, **gồm 156 phiếu lịch sử mô phỏng** (2011–2016, 18.506,00 USD)."
  > "Có 156 phiếu; hiển thị 10 phiếu, **ưu tiên phiếu lập qua hệ thống**:"
  - Câu "gồm…" chỉ lặp lại tổng. Câu "ưu tiên phiếu lập qua hệ thống" sai, vì không có phiếu nào như vậy.
  - Bộ kiểm toán không bắt được lỗi này: DB mẫu dùng cho bộ đo (template DB) có sẵn 1 phiếu lập qua hệ thống cho A13, A14, A15, nên luôn rơi vào trường hợp có hai nguồn.

---

## B00. Sửa câu chữ kiểm toán khi chỉ có một nguồn phiếu (bước duy nhất được sửa code)
**File:** `backend/agent/answer_slots.py`.
1. **Ô `kiem_toan.tong_hop`** (nhánh `if sim_cnt > 0 or non_zero_groups > 1`, khoảng dòng 197–232 theo báo cáo 4C). Khi **chỉ có nhóm `SIMULATED_HISTORY`** (`sim_cnt > 0`, `ag_cnt == 0`, `oth_cnt == 0`), viết:
   > "156 phiếu, tổng 18.506,00 USD, tất cả là phiếu lịch sử mô phỏng (2011–2016), không qua kiểm tra hợp đồng"
   - Không lặp lại số phiếu và tổng tiền trong ngoặc.
   - Chỉ có 1 năm thì ghi "(2016)". Không có năm thì bỏ phần ngoặc.
   - Trường hợp có từ 2 nhóm trở lên: **giữ nguyên câu hiện tại** (A13, A14, A15 không đổi chữ nào).
2. **Ô `kiem_toan.danh_sach`** (khoảng dòng 3539–3540). Khi `total_cnt > 10`:
   - có ít nhất 1 phiếu `AGENT` hoặc `OTHER` trong **toàn bộ kết quả lọc** (xét theo `by_origin`, không chỉ 10 dòng): giữ nguyên "Có N phiếu; hiển thị 10 phiếu, ưu tiên phiếu lập qua hệ thống:";
   - **không có** phiếu `AGENT` hay `OTHER`: viết "Có N phiếu; hiển thị 10 phiếu gần nhất:";
   - không có `by_origin` (dữ liệu cũ): viết "Có N phiếu; hiển thị 10 phiếu gần nhất:".
   - Sửa `desc` của ô cho khớp, bỏ cụm "ưu tiên phiếu lập qua hệ thống" khỏi mô tả chung.
3. **Đối chiếu validator `TOTAL_SCOPE_MISMATCH`** (nhánh không dùng ô, khoảng dòng 319 trở đi): kiểm tra validator vẫn đúng khi câu không còn lặp số tổng của nhóm mô phỏng. Nếu validator đang đòi tổng của nhóm mô phỏng xuất hiện riêng thì chấp nhận trường hợp tổng nhóm bằng tổng `all`. **Không nới** các trường hợp có từ 2 nhóm trở lên.
4. **Test mới** `backend/tests/test_kiem_chung_cuoi.py` (không gọi mô hình):
   - chỉ có nhóm mô phỏng, 156 phiếu, 2011–2016: ô tổng hợp đúng câu ở mục 1, **không** chứa "gồm";
   - chỉ có nhóm mô phỏng, `total_cnt > 10`: dòng đầu danh sách là "Có 156 phiếu; hiển thị 10 phiếu gần nhất:", **không** chứa "ưu tiên phiếu lập qua hệ thống";
   - có 2 nhóm (dữ liệu như A15): cả hai ô **giống hệt** câu hiện tại;
   - chỉ 1 năm: có "(2016)".
5. **Chỉ chạy test bị ảnh hưởng:**
   ```bash
   pytest backend/tests/test_kiem_chung_cuoi.py backend/tests/test_fix_4c.py backend/tests/test_fix_4b.py backend/tests/test_rag4_audit.py -m "not llm and not embed"
   ```
6. **Xem câu thật trên DB thật, chỉ đọc, không tạo lần chạy.**
   - Gọi **trực tiếp** hàm công cụ `query_purchase_requests` (supplier "NCC giao chậm (FOODS)", status `APPROVED`), rồi gọi hàm dựng ô kiểm toán.
   - **Không** đi qua orchestrator, API `/api/agent/run` hay mô hình.
   - Trước khi chạy, xác nhận hàm công cụ chỉ `SELECT`.
   - Lưu giá trị 2 ô `kiem_toan.tong_hop` và `kiem_toan.danh_sach` (5 dòng đầu) vào `docs/evidence/CHOT_SO_LIEU/b00_real_db_slots.json`.
7. Sang B0. Bộ kiểm toán ở B2 bước 11 sẽ kiểm chứng A13–A15 không đổi.

## B0. Chuẩn bị
0. **Kiểm tra Phần A đã xong:** có `REDESIGN_REPORT_V19.md`, có `docs/evidence/CHOT_SO_LIEU/frontend_v19_dom.json`, và `npm run build` của Phần A đạt. Thiếu một trong ba thì **dừng lại và báo cáo**.
1. **Sao lưu:**
   ```bash
   docker compose exec db pg_dump -U app -d procurement -Fc -f /tmp/truoc_kiem_chung_cuoi.dump
   docker compose cp db:/tmp/truoc_kiem_chung_cuoi.dump ./backup/
   ```
2. **Cấu hình:** kiểm tra `settings_version = 1`, `is_default = True`. Nếu khác thì **dừng lại và báo cáo**, không tự sửa.
3. **Ảnh chụp trạng thái DB thật trước khi chạy** (chỉ `SELECT`), lưu vào `db_state_before.json`:
   - số phiếu đề xuất theo trạng thái;
   - số `purchase_request_options`;
   - số điều khoản hợp đồng theo trạng thái (đang là 101 CONFIRMED / 115 PENDING);
   - số dòng `system_settings` và `settings_versions`;
   - số cảnh báo đang mở;
   - số `agent_runs`;
   - `MAX(id)` của `purchase_requests` và `agent_runs`.
4. **Môi trường thí nghiệm** (dùng cho chương thực nghiệm), lưu vào `environment.json`:
   - hệ điều hành; CPU; RAM; GPU và VRAM (nếu có);
   - phiên bản Python, Node, PostgreSQL, pgvector;
   - phiên bản Ollama, tên và kích thước các mô hình (`qwen2.5-7b-8k`, `bge-m3`), độ dài ngữ cảnh;
   - phiên bản LightGBM.

## B1. Commit sạch và chốt mã
1. Kiểm tra `git status`. Bảo đảm **không** commit:
   - `backup/`, `.env`, mật khẩu hoặc khóa;
   - dữ liệu lớn (`data_months/`, file CSV gốc M5), `node_modules/`, `dist/`;
   - `__pycache__/`, kết quả đo tạm.
   - Cần thì bổ sung `.gitignore`.
2. **Commit** toàn bộ mã nguồn (backend, frontend, `ml/`, `db/`, `backend/eval/`, `backend/scripts/`, `docs/`) trên nhánh hiện tại, nội dung commit: `Chốt mã nguồn kiểm chứng cuối – số liệu luận văn`. **Không push.**
3. Ghi `docs/evidence/CHOT_SO_LIEU/code_version_frozen.json`:
   - `git_commit`; `git_dirty` (bắt buộc phải là `false`);
   - thời điểm chốt;
   - `all_code_sha256` của **toàn bộ** `.py`, `.sql`, `.ts`, `.tsx` (ghi số tệp);
   - sha256 riêng của `orchestrator.py`, `answer_slots.py`, `contract_compliance.py`, `lead_time.py`, `tools/audit.py`, `AgentChat.tsx`, `ToolTimeline.tsx`;
   - `settings_hash`.
4. **Từ đây không sửa code.** Bất kỳ thay đổi nào cũng làm mất hiệu lực toàn bộ số liệu ở B2.

## B2. Chạy kiểm chứng đầy đủ, **một lượt duy nhất**
Ghi giờ **bắt đầu và kết thúc** của từng bước (múi giờ +07:00).

| # | Bước | Lệnh (đặt `--out`/`--json-out` vào thư mục bằng chứng) | File bằng chứng |
|---|---|---|---|
| 1 | Test không gọi mô hình | `pytest -m "not llm and not embed"` | `pytest_nonllm.txt` |
| 2 | Test có gọi mô hình | `pytest -m llm` | `pytest_llm.txt` |
| 3 | Test nhúng (embedding) | `pytest -m embed` | `pytest_embed.txt` |
| 4 | Frontend | `npm run build` | `frontend_build.txt` |
| 5 | G + P lượt 1 | `bench_agent.py --phase after --only all --warmup` | `bench_gp_run1.json` |
| 6 | G lượt 2 | `bench_agent.py --phase after --only g --warmup` | `bench_g_run2.json` |
| 7 | Bộ K (kiểm tra hợp đồng khi lập phiếu) | `eval_contract_check.py` | `eval_k.json` |
| 8 | Bộ hỏi đáp hợp đồng 40 câu | `eval_contract_qa.py --qa-file eval/contract_qa_v1.json` | `eval_v1.json` + CSV |
| 9 | Holdout v1 (20 câu) | `eval_contract_qa.py --qa-file eval/contract_qa_holdout_v1.json` | `eval_holdout_v1.json` + CSV |
| 10 | Holdout v2 (20 câu) | `eval_contract_qa.py --qa-file eval/contract_qa_holdout_v2.json` | `eval_holdout_v2.json` + CSV |
| 11 | Bộ kiểm toán 15 câu × 2 lượt | `eval_audit_qa.py --runs 2` | `eval_audit_2x.json` |
| 12 | Trích xuất điều khoản (chỉ quy tắc) | `eval_term_extraction.py --rule-only` (**không** `--save`) | `eval_terms_rule.json` |
| 13 | Trích xuất điều khoản (có mô hình) | `eval_term_extraction.py` (**không** `--save`) | `eval_terms_llm.json` |
| 14 | Chỉ số dự báo | Chỉ `SELECT metrics, params, interval_calibration FROM forecast_runs WHERE id = 16`, cộng kết quả đánh giá đã có trong `ml/eval/` (ghi rõ tên file). **Không huấn luyện lại.** | `forecast_metrics.json` |

**Quy tắc khi chạy:**
- **Không dùng `--allow-nondefault-settings`.**
- **Kết quả thế nào ghi đúng thế ấy.** Câu trượt **không** được sửa code rồi chạy lại. Câu trượt là dữ liệu cho mục "phân tích lỗi" của luận văn.
- **Chỉ được chạy lại một bước khi lỗi do hạ tầng** (Ollama sập, mất kết nối DB, hết bộ nhớ):
  - chạy lại **đúng bước đó, 1 lần**;
  - giữ file của lần hỏng (đặt hậu tố `_hong`);
  - ghi lý do vào báo cáo.
- Không chạy song song hai bước có gọi mô hình.

## B3. Thời gian trả lời
Tổng hợp từ các file JSON ở B2. **Không chạy thêm câu nào.** Theo từng loại câu, tính:
- số lần chạy; p50, p95, lớn nhất;
- tỉ lệ câu trả lời dựng bằng mẫu từ máy chủ (`SERVER_TEMPLATE`) thay cho câu do mô hình viết.

Các loại câu:
- tra cứu tồn kho và dự báo (G);
- lập phiếu đầy đủ (P);
- kiểm tra hợp đồng khi lập phiếu (K);
- hỏi đáp điều khoản (40 câu và holdout);
- kiểm toán.

Lưu vào `latency_summary.json`.

## B4. Kiểm tra DB thật sau khi chạy
- Chụp lại đúng các số ở B0.3 vào `db_state_after.json`, rồi so với `db_state_before.json`.
- Mọi số phải **giống hệt**. Nếu có số thay đổi:
  - ghi rõ bảng nào, tăng bao nhiêu, do bước nào gây ra;
  - **không tự xóa hay sửa** dữ liệu.

## B5. Bảng số liệu chính thức
Xuất `docs/evidence/CHOT_SO_LIEU/BANG_SO_LIEU_CHINH_THUC.md` và bản `.json` cùng nội dung.

**Cột của bảng:**
- Nhóm;
- Chỉ số;
- Bộ đo (số câu × số lượt);
- **Loại số đo;**
- Kết quả (ví dụ `38/40` kèm %);
- Thời gian p50/p95;
- File bằng chứng.

**Loại số đo**, ghi đúng một trong bốn nhãn sau:

| Nhãn | Áp dụng cho |
|---|---|
| **Tập phát triển** | G, P, K, bộ 40 câu, bộ kiểm toán: đã dùng để sửa lỗi trong quá trình làm |
| **Holdout đã xem** | holdout v1: đã đọc kết quả trong quá trình làm |
| **Số đo độc lập** | holdout v2: chưa dùng để sửa code |
| **Kiểm thử tự động** | `pytest`, `npm run build` |

**Các nhóm bắt buộc có:**
1. **Dự báo nhu cầu:** các chỉ số trong `forecast_runs #16` (ví dụ WAPE/MAE so với mô hình cơ sở, độ phủ khoảng dự báo), kèm số chuỗi và kỳ dự báo.
2. **Agent tra cứu và lập phiếu:** G (2 lượt), P, K; ghi kèm `strict_pass` và `fabricated_suspect_count`.
3. **Hỏi đáp hợp đồng (RAG):** 40 câu, holdout v1, holdout v2; ghi kèm số câu sai có trích dẫn (N14) và số liệu bịa.
4. **Kiểm toán:** 15 câu × 2 lượt; ghi kèm các bộ đếm `unknown_pr`, `overclaim`, `fab`.
5. **Trích xuất điều khoản:** độ chính xác khi chỉ dùng quy tắc và khi có mô hình.
6. **Kiểm thử tự động:** số test đạt/tổng theo 3 loại, và kết quả build.
7. **Dữ liệu hệ thống** (chỉ `SELECT`): số chuỗi (cửa hàng × SKU), số SKU, số cửa hàng, số NCC, số hợp đồng và phụ lục, số điều khoản theo trạng thái, số phiếu theo nguồn (`SIMULATED_HISTORY` / `AGENT` / `OTHER`), ngày nghiệp vụ.

**Phụ lục ngay dưới bảng:**
- **Danh sách mọi câu trượt** ở mọi bộ: mã câu, câu hỏi, đáp án đúng, **toàn văn câu trả lời**, mã lỗi validator.
- **So sánh với lần đo gần nhất** trong `docs/evidence/` cho từng bộ (ví dụ 40 câu: FIX_4B 38/40 → nay ?/40). Ghi rõ đó là file nào.

**Mọi con số phải chép tự động từ file JSON/TXT bằng script**, không gõ tay. Ghi tên script đã dùng vào báo cáo.

## B6. Báo cáo backend `BACKEND_REPORT_CHOT_SO_LIEU.md`
0. B00: trích phần code đã sửa, kết quả các test bị ảnh hưởng, và nội dung `b00_real_db_slots.json`.
1. Commit, `git_dirty = false`, `all_code_sha256`, giờ chốt.
2. Bảng B2: mỗi bước có giờ bắt đầu, giờ kết thúc, thời lượng, kết quả thực đo, file bằng chứng. Ghi rõ có bước nào phải chạy lại do hạ tầng không.
3. Toàn văn `BANG_SO_LIEU_CHINH_THUC.md`.
4. Kết quả so sánh DB thật trước và sau.
5. `environment.json` dạng bảng.
6. Mục "Những gì chưa đạt hoặc làm khác prompt".
