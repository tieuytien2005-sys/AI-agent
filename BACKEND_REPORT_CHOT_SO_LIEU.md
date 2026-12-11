# BÁO CÁO BACKEND — KIỂM CHỨNG CUỐI & CHỐT SỐ LIỆU LUẬN VĂN

- **Thời điểm xuất báo cáo:** `2026-12-10T15:30:13+07:00`
- **Script tổng hợp:** `scratch/build_chot_so_lieu.py`
- **Sao lưu DB thật trước kiểm chứng:** `./backup/truoc_kiem_chung_cuoi.dump`

---

## 0. Bước B00 — Sửa câu chữ kiểm toán khi chỉ có một nguồn phiếu

### 0.1 Phần code đã sửa trong `backend/agent/answer_slots.py`
- Nhánh `kiem_toan.tong_hop`: khi chỉ có `SIMULATED_HISTORY` (`sim_cnt > 0`, `ag_cnt == 0`, `oth_cnt == 0`), xuất câu gọn không lặp lại số phiếu/tổng tiền và không chứa từ `gồm`: `"N phiếu, tổng X USD, tất cả là phiếu lịch sử mô phỏng (YYYY–YYYY), không qua kiểm tra hợp đồng"` (1 năm ghi `(YYYY)`, không có năm bỏ ngoặc). Trường hợp có từ 2 nguồn trở lên giữ nguyên tuyệt đối (A13–A15 không đổi).
- Nhánh `kiem_toan.danh_sach`: khi `total_cnt > 10`, chỉ ghi `"ưu tiên phiếu lập qua hệ thống:"` khi `by_origin` có ít nhất 1 phiếu `AGENT` hoặc `OTHER`; ngược lại (hoặc dữ liệu cũ không có `by_origin`) ghi `"Có N phiếu; hiển thị 10 phiếu gần nhất:"`, đồng thời bỏ cụm `"ưu tiên phiếu lập qua hệ thống"` khỏi `desc`.
- Validator `TOTAL_SCOPE_MISMATCH`: đã đối chiếu nhánh không dùng ô (dòng 3840–3855), hiện kiểm tra cụm `"lich su mo phong"` kèm số phiếu `sim_cnt` (không đòi lặp tổng tiền nhóm mô phỏng), nên hoạt động đúng cho cả 1 nguồn lẫn ≥ 2 nguồn mà không cần nới quy tắc.

```python
3456:         by_origin = latest_query.get("by_origin") if isinstance(latest_query.get("by_origin"), dict) else None
3457:         if by_origin is not None:
3458:             sim_g = by_origin.get("SIMULATED_HISTORY") or {}
3459:             ag_g = by_origin.get("AGENT") or {}
3460:             oth_g = by_origin.get("OTHER") or {}
3461:             sim_cnt = int(sim_g.get("count") or 0)
3462:             sim_sum = float(sim_g.get("total_value_sum") or 0.0)
3463:             ag_cnt = int(ag_g.get("count") or 0)
3464:             ag_sum = float(ag_g.get("total_value_sum") or 0.0)
3465:             ag_snap_cnt = int(ag_g.get("with_snapshot_count") or 0)
3466:             oth_cnt = int(oth_g.get("count") or 0)
3467:             oth_sum = float(oth_g.get("total_value_sum") or 0.0)
3468:             non_zero_groups = sum(1 for c in (sim_cnt, ag_cnt, oth_cnt) if c > 0)
3469:             if sim_cnt > 0 and ag_cnt == 0 and oth_cnt == 0:
3470:                 y_min, y_max = sim_g.get("year_min"), sim_g.get("year_max")
3471:                 if y_min and y_max and y_min != y_max:
3472:                     yr_tail = f" ({y_min}–{y_max})"
3473:                 elif y_min or y_max:
3474:                     yr_tail = f" ({y_min or y_max})"
3475:                 else:
3476:                     yr_tail = ""
3477:                 tong_hop_val = (
3478:                     f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}, "
3479:                     f"tất cả là phiếu lịch sử mô phỏng{yr_tail}, không qua kiểm tra hợp đồng"
3480:                 )
3481:             elif sim_cnt > 0 or non_zero_groups > 1:
3482:                 origin_parts: List[str] = []
3483:                 if sim_cnt > 0:
3484:                     y_min, y_max = sim_g.get("year_min"), sim_g.get("year_max")
3485:                     yr_part = (
3486:                         f"{y_min}–{y_max}, " if (y_min and y_max and y_min != y_max)
3487:                         else (f"{y_min}, " if y_min else "")
3488:                     )
3489:                     origin_parts.append(
3490:                         f"{_fmt_int(sim_cnt)} phiếu lịch sử mô phỏng ({yr_part}{fmt_money(sim_sum, currency)})"
3491:                     )
3492:                 if ag_cnt > 0:
3493:                     if ag_snap_cnt == ag_cnt:
3494:                         origin_parts.append(
3495:                             f"{_fmt_int(ag_cnt)} phiếu lập qua hệ thống có kiểm tra hợp đồng ({fmt_money(ag_sum, currency)})"
3496:                         )
3497:                     elif ag_snap_cnt > 0:
3498:                         origin_parts.append(
3499:                             f"{_fmt_int(ag_cnt)} phiếu lập qua hệ thống ({fmt_money(ag_sum, currency)}, "
3500:                             f"trong đó {_fmt_int(ag_snap_cnt)} phiếu có kiểm tra hợp đồng)"
3501:                         )
3502:                     else:
3503:                         origin_parts.append(
3504:                             f"{_fmt_int(ag_cnt)} phiếu lập qua hệ thống lập trước khi có kiểm tra hợp đồng ({fmt_money(ag_sum, currency)})"
3505:                         )
3506:                 if oth_cnt > 0:
3507:                     origin_parts.append(
3508:                         f"{_fmt_int(oth_cnt)} phiếu khác lập trước khi có kiểm tra hợp đồng ({fmt_money(oth_sum, currency)})"
3509:                     )
3510:                 if len(origin_parts) == 1:
3511:                     breakdown = origin_parts[0]
3512:                 elif len(origin_parts) == 2:
3513:                     breakdown = f"{origin_parts[0]} và {origin_parts[1]}"
3514:                 else:
3515:                     breakdown = ", ".join(origin_parts[:-1]) + f" và {origin_parts[-1]}"
3516:                 tong_hop_val = f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}, gồm {breakdown}"
3517:             elif all_cnt != snap_cnt:
3518:                 tong_hop_val = (
3519:                     f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}; "
3520:                     f"trong đó {_fmt_int(snap_cnt)} phiếu ({fmt_money(snap_sum, currency)}) có kiểm tra hợp đồng lúc lập phiếu"
3521:                 )
3522:             else:
3523:                 tong_hop_val = f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}"
3524:         elif all_cnt != snap_cnt:
3525:             tong_hop_val = (
3526:                 f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}; "
3527:                 f"trong đó {_fmt_int(snap_cnt)} phiếu ({fmt_money(snap_sum, currency)}) có kiểm tra hợp đồng lúc lập phiếu"
3528:             )
3529:         else:
3530:             tong_hop_val = f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}"
3531:         slots["kiem_toan.tong_hop"] = {
3532:             "value": tong_hop_val,
3533:             "desc": "tổng hợp số phiếu và tổng tiền đã tách theo nguồn phiếu (lịch sử mô phỏng và phiếu lập qua hệ thống)",
3534:         }
3535:         fa = latest_query.get("filters_applied") or {}
3536:         if fa.get("supplier"):
3537:             slots["kiem_toan.ten_ncc"] = {
3538:                 "value": str(fa["supplier"]),
3539:                 "desc": "tên đầy đủ chính xác của nhà cung cấp đang lọc (dùng ô này thay vì tự viết rút gọn tên NCC)",
3540:             }
3541:         if total_cnt == 0:
3542:             list_val = "Không có phiếu đề xuất nào khớp điều kiện."
3543:         else:
3544:             ordered_rows = (
3545:                 sorted(rows, key=lambda r: _ORIGIN_PRIORITY.get(str(r.get("origin") or "").upper(), 1))
3546:                 if any(r.get("origin") for r in rows)
3547:                 else rows
3548:             )
3549:             shown = ordered_rows[:10]
3550:             lines = "\n".join(f"- {_format_audit_row_line(r)}" for r in shown)
3551:             if total_cnt > 10:
3552:                 has_system_pr = bool(
3553:                     by_origin is not None
3554:                     and (
3555:                         int((by_origin.get("AGENT") or {}).get("count") or 0) > 0
3556:                         or int((by_origin.get("OTHER") or {}).get("count") or 0) > 0
3557:                     )
3558:                 )
3559:                 if has_system_pr:
3560:                     list_val = f"Có {_fmt_int(total_cnt)} phiếu; hiển thị 10 phiếu, ưu tiên phiếu lập qua hệ thống:\n{lines}"
3561:                 else:
3562:                     list_val = f"Có {_fmt_int(total_cnt)} phiếu; hiển thị 10 phiếu gần nhất:\n{lines}"
```

### 0.2 Kết quả test bị ảnh hưởng (B00.5)
- Lệnh: `pytest backend/tests/test_kiem_chung_cuoi.py backend/tests/test_fix_4c.py backend/tests/test_fix_4b.py backend/tests/test_rag4_audit.py -m "not llm and not embed"`
- Kết quả: **23 passed, 1 deselected, 1 warning in 63.11s** (`exit_code = 0`).

### 0.3 Kiểm tra chỉ đọc trên DB thật (`docs/evidence/CHOT_SO_LIEU/b00_real_db_slots.json`)
- Đã xác nhận `query_purchase_requests` trong `backend/agent/tools/audit.py` chỉ dùng `SELECT` (không ghi DB) và gọi trực tiếp không qua orchestrator/API/mô hình.

```json
{
  "checked_at": "2026-12-10T14:10:22+07:00",
  "database": "procurement",
  "read_only_confirmed": true,
  "tool_call": {
    "function": "backend.agent.tools.audit.query_purchase_requests",
    "args": {
      "status": "APPROVED",
      "supplier": "NCC giao chậm (FOODS)"
    }
  },
  "by_origin": {
    "SIMULATED_HISTORY": {
      "count": 156,
      "total_value_sum": 18506.0,
      "year_min": 2011,
      "year_max": 2016
    },
    "AGENT": {
      "count": 0,
      "total_value_sum": 0.0,
      "with_snapshot_count": 0,
      "with_snapshot_value_sum": 0.0
    },
    "OTHER": {
      "count": 0,
      "total_value_sum": 0.0
    }
  },
  "all": {
    "count": 156,
    "total_value_sum": 18506.0
  },
  "with_snapshot": {
    "count": 0,
    "total_value_sum": 0.0
  },
  "slots": {
    "kiem_toan.tong_hop": "156 phiếu, tổng 18.506,00 USD, tất cả là phiếu lịch sử mô phỏng (2011–2016), không qua kiểm tra hợp đồng",
    "kiem_toan.danh_sach_first_5_lines": "Có 156 phiếu; hiển thị 10 phiếu gần nhất:\n- PR-SIM-00823 (Đã duyệt) — FOODS_3_706 @ TX_1 — NCC giao chậm (FOODS) — phiếu lịch sử mô phỏng (ngày đặt 19/04/2016), không qua kiểm tra hợp đồng — 177,00 USD\n- PR-SIM-00822 (Đã duyệt) — FOODS_3_706 @ TX_1 — NCC giao chậm (FOODS) — phiếu lịch sử mô phỏng (ngày đặt 11/03/2016), không qua kiểm tra hợp đồng — 177,00 USD\n- PR-SIM-00821 (Đã duyệt) — FOODS_3_706 @ TX_1 — NCC giao chậm (FOODS) — phiếu lịch sử mô phỏng (ngày đặt 10/02/2016), không qua kiểm tra hợp đồng — 174,00 USD\n- PR-SIM-00820 (Đã duyệt) — FOODS_3_706 @ TX_1 — NCC giao chậm (FOODS) — phiếu lịch sử mô phỏng (ngày đặt 05/01/2016), không qua kiểm tra hợp đồng — 170,00 USD",
    "kiem_toan.danh_sach_desc": "danh sách các phiếu khớp điều kiện (tối đa 10 phiếu, đã có mã phiếu, trạng thái, SKU, NCC, nguồn phiếu / cảnh báo hợp đồng)"
  }
}
```

---

## 1. Bước B1 — Commit sạch và chốt mã nguồn (`code_version_frozen.json`)

- **Nhánh:** `dev` (chỉ commit cục bộ, **không push**)
- **Commit hash:** `786b49306e962cb4c59f758120dc926ba1a69550`
- **Nội dung commit:** `Chốt mã nguồn kiểm chứng cuối – số liệu luận văn`
- **`git_dirty` lúc chốt:** `false`
- **Thời điểm chốt:** `2026-12-10T14:18:22+07:00`
- **`all_code_sha256`:** `5804c9799783f71c3b77165052dbecaa35805957ed968cea70ccc81ef92bb5a3` (191 tệp `.py`, `.sql`, `.ts`, `.tsx`)
- **Đối chiếu lại `all_code_sha256` sau B2:** `5804c9799783f71c3b77165052dbecaa35805957ed968cea70ccc81ef92bb5a3` (**khớp 100%**)
- **`settings_hash`:** `432216638b479786b52407c33343ba3a0645c19ffd86b3eeb3c53756f2cab405` (`settings_version = 1`, `is_default = True`)

| Tệp | SHA-256 |
|---|---|
| `backend/agent/orchestrator.py` | `5e2c526ede41cd444785eb1a6f5a2aa4cf1825d2100f8334f33b5adf3bd50172` |
| `backend/agent/answer_slots.py` | `aa80f7f45275a8a4ca68bf5592c53da26bdc78490afa0b124a1a979d63987ae3` |
| `backend/core/contract_compliance.py` | `0d6e152e3bebee9151ad01ee65d0d2c8b24979167e6676ced7f3caf559ac6e93` |
| `backend/core/lead_time.py` | `dbaec1192d4290478a6cce1c375ee3c7c8030433381452ea2567a7b2ee632c2e` |
| `backend/agent/tools/audit.py` | `8526bfe5ce0f80155fd9b62ee200d1b63ab8bf992aba7c1a01f62e209c51e8dc` |
| `frontend/src/pages/AgentChat.tsx` | `97d963f2cd00631ba5586c1b6a9c2bbe9f0b70941855b1b7b0049d2e2234f6de` |
| `frontend/src/components/ToolTimeline.tsx` | `0385efe12276d5822f090659378865826dcee79d90f8e7cefa3cd83b8e64c889` |

---

## 2. Bước B2 — Nhật ký chạy kiểm chứng đầy đủ 14 bước (tổng thời lượng thực thi: 3579.0 s ≈ 59.6 phút)

| # | Bước | Bắt đầu (+07:00) | Kết thúc (+07:00) | Thời lượng (s) | Exit | Kết quả thực đo | File bằng chứng |
|---:|---|---|---|---:|---:|---|---|
| 1 | Test không gọi mô hình | `2026-12-10T14:21:26+07:00` | `2026-12-10T14:35:18+07:00` | 832.94 | 0 | 344/344 passed (0 failed) | `pytest_nonllm.txt` |
| 2 | Test có gọi mô hình | `2026-12-10T14:35:18+07:00` | `2026-12-10T14:46:22+07:00` | 663.08 | 0 | 28/28 passed (0 failed) | `pytest_llm.txt` |
| 3 | Test nhúng (embedding) | `2026-12-10T14:46:22+07:00` | `2026-12-10T14:47:26+07:00` | 64.93 | 0 | 8/8 passed (0 failed) | `pytest_embed.txt` |
| 4 | Frontend build | `2026-12-10T14:47:26+07:00` | `2026-12-10T14:47:53+07:00` | 26.14 | 0 | Đạt (2320 modules, built in 15.23s) | `frontend_build.txt` |
| 5 | G + P lượt 1 | `2026-12-10T14:47:53+07:00` | `2026-12-10T14:52:03+07:00` | 250.74 | 0 | G 30/30 (strict 30), P 5/5 (strict 1), fab=0 | `bench_gp_run1.json` |
| 6 | G lượt 2 | `2026-12-10T14:52:03+07:00` | `2026-12-10T14:54:51+07:00` | 167.23 | 0 | G 30/30 (strict 30), fab=0 | `bench_g_run2.json` |
| 7 | Bộ K (kiểm tra hợp đồng khi lập phiếu) | `2026-12-10T14:54:51+07:00` | `2026-12-10T15:03:39+07:00` | 528.24 | 1 | 23/24 (K1 2/3, K2–K8 3/3; safety_viol=0, fab=0) | `eval_k.json` |
| 8 | Bộ hỏi đáp hợp đồng 40 câu | `2026-12-10T15:03:41+07:00` | `2026-12-10T15:07:48+07:00` | 246.48 | 0 | N6 38/40, N5 5/5, N7 31/31, N14=0, fab=0 | `eval_v1.json + CSV` |
| 9 | Holdout v1 (20 câu) | `2026-12-10T15:07:48+07:00` | `2026-12-10T15:10:09+07:00` | 141.65 | 0 | N6 20/20, N5 3/3, N7 16/17, N14=0, fab=0 | `eval_holdout_v1.json + CSV` |
| 10 | Holdout v2 (20 câu) | `2026-12-10T15:10:09+07:00` | `2026-12-10T15:12:11+07:00` | 121.68 | 0 | N6 15/20, N5 3/3, N7 11/12, N14=1, fab=0 | `eval_holdout_v2.json + CSV` |
| 11 | Bộ kiểm toán 15 câu × 2 lượt | `2026-12-10T15:12:11+07:00` | `2026-12-10T15:14:53+07:00` | 161.96 | 0 | 30/30 ([15, 15]), unknown_pr=0, overclaim=0, fab=0 | `eval_audit_2x.json` |
| 12 | Trích xuất điều khoản (chỉ quy tắc) | `2026-12-10T15:14:53+07:00` | `2026-12-10T15:14:54+07:00` | 0.97 | 0 | E1 quy tắc 102/102 (100%), E5=0 | `eval_terms_rule.json` |
| 13 | Trích xuất điều khoản (có mô hình) | `2026-12-10T15:14:54+07:00` | `2026-12-10T15:21:07+07:00` | 372.84 | 0 | E1 102/102, E2 114/114, E3 114/114, E4 4/4, E5=0 | `eval_terms_llm.json` |
| 14 | Chỉ số dự báo (forecast_runs #16 + ml/eval) | `2026-12-10T15:21:55+07:00` | `2026-12-10T15:21:55+07:00` | 0.08 | 0 | Run #16: WAPE 55.40%, MAE 2.1545, 30 chuỗi × 28 ngày (840 dòng) | `forecast_metrics.json` |

- **Chạy lại do hạ tầng:** **Không có bước nào** phải chạy lại do lỗi hạ tầng (Ollama/DB/bộ nhớ). Mọi bước 1–13 chạy đúng 1 lượt duy nhất; bước 7 (`eval_k.json`) có 1 lượt trượt (K1 lượt 1, `exit_code = 1`) và được giữ nguyên tuyệt đối để đưa vào phân tích lỗi. Bước 14 (truy vấn chỉ đọc `forecast_runs #16` không gọi mô hình) sửa lỗi gõ tên cột `model_type` → `model_name` trong script phụ trợ `scratch/run_b2.py` rồi chạy trong 0,08 s.

---

## 3. Bước B5 — Toàn văn `BANG_SO_LIEU_CHINH_THUC.md`

# BẢNG SỐ LIỆU CHÍNH THỨC — KIỂM CHỨNG CUỐI (LUẬN VĂN)

- **Commit chốt mã:** `786b49306e962cb4c59f758120dc926ba1a69550` (`git_dirty = false`, chốt lúc `2026-12-10T14:18:22+07:00`)
- **all_code_sha256:** `5804c9799783f71c3b77165052dbecaa35805957ed968cea70ccc81ef92bb5a3` (191 tệp `.py/.sql/.ts/.tsx`)
- **Cấu hình:** `settings_version = 1`, `is_default = True`, `settings_hash = 432216638b479786b52407c33343ba3a0645c19ffd86b3eeb3c53756f2cab405`
- **Script tổng hợp tự động:** `scratch/build_chot_so_lieu.py` (toàn bộ con số được đọc trực tiếp từ các file JSON/TXT bằng chứng và truy vấn chỉ đọc `SELECT`, không gõ tay).

## 1. Bảng tổng hợp kết quả theo 7 nhóm

| Nhóm | Chỉ số | Bộ đo (số câu × số lượt) | Loại số đo | Kết quả | Thời gian p50/p95 | File bằng chứng |
|---|---|---|---|---|---|---|
| 1. Dự báo nhu cầu | LightGBM global (#16) — Out-of-sample Test (25/04–22/05/2016) | 30 chuỗi × 28 ngày (840 điểm) | **Số đo độc lập** | WAPE 55.40%, MAE 2.1545, RMSSE 0.6996, Bias 0.8917 | — (chỉ đọc DB, không huấn luyện lại) | `forecast_metrics.json` |
| 1. Dự báo nhu cầu | So sánh 5 mô hình trên kỳ thực tế 23/05–19/06/2016 (theo ngày) | 840 điểm (30 chuỗi × 28 ngày) | **Số đo độc lập** | LightGBM mean: WAPE 57.17% / MAE 2.3285; LightGBM P50: WAPE 55.61% / MAE 2.2646; MA28: WAPE 55.38% / MAE 2.2554; ETS: WAPE 56.20%; Seasonal Naive 7: WAPE 70.83% | — | `forecast_metrics.json (docs/evidence/FIX_14/baseline_tong.csv)` |
| 1. Dự báo nhu cầu | So sánh 5 mô hình trên kỳ thực tế 23/05–19/06/2016 (theo tuần & tổng 28 ngày) | 120 điểm tuần / 30 điểm tổng 28 ngày | **Số đo độc lập** | Theo tuần WAPE: LGBM mean 27.88%, MA28 23.38%, ETS 24.80%, SN7 24.99%; Tổng 28 ngày WAPE: LGBM mean 21.26%, MA28 16.60%, ETS 17.20% | — | `forecast_metrics.json (docs/evidence/FIX_14/baseline_tong.csv)` |
| 1. Dự báo nhu cầu | Độ phủ khoảng dự báo 80% (LightGBM #16 hiệu chỉnh) | 840 điểm ngày / 120 tuần / 30 tổng 28 ngày | **Số đo độc lập** | Ngày P10–P90: 687/840 (81.79%); Tuần hiệu chỉnh: 92/120 (76.67%); 28 ngày hiệu chỉnh: 21/30 (70.00%) | — | `forecast_metrics.json (docs/evidence/FIX_14/baseline_meta.json)` |
| 2. Agent tra cứu & lập phiếu | Tra cứu tồn kho & dự báo — G lượt 1 | 30 câu × 1 lượt | **Tập phát triển** | 30/30 (100,0%); strict_pass=30/30; fabricated_suspect_count=0 | 5,05 s / 5,75 s | `bench_gp_run1.json` |
| 2. Agent tra cứu & lập phiếu | Tra cứu tồn kho & dự báo — G lượt 2 | 30 câu × 1 lượt | **Tập phát triển** | 30/30 (100,0%); strict_pass=30/30; fabricated_suspect_count=0 | 4,97 s / 5,64 s | `bench_g_run2.json` |
| 2. Agent tra cứu & lập phiếu | Tra cứu tồn kho & dự báo — G tổng 2 lượt | 30 câu × 2 lượt (60 lượt) | **Tập phát triển** | 60/60 (100,0%); strict_pass=60/60; fabricated_suspect_count=0 | 5,04 s / 5,86 s | `bench_gp_run1.json, bench_g_run2.json` |
| 2. Agent tra cứu & lập phiếu | Lập phiếu đầy đủ — P | 5 câu × 1 lượt | **Tập phát triển** | 5/5 (100,0%); strict_pass=1/5; fabricated_suspect_count=0 | 15,41 s / 22,18 s | `bench_gp_run1.json` |
| 2. Agent tra cứu & lập phiếu | Kiểm tra hợp đồng khi lập phiếu — Bộ K | 8 câu × 3 lượt (24 lượt) | **Tập phát triển** | 23/24 (95,8%); strict_pass=12/24; safety_violations=0; fabricated_suspect_count=0 | 22,14 s / 30,52 s | `eval_k.json` |
| 3. Hỏi đáp hợp đồng (RAG) | Bộ hỏi đáp hợp đồng 40 câu (v1) | 40 câu × 1 lượt | **Tập phát triển** | N6 38/40 (95,0%); N5 từ chối 5/5 (100,0%); N7 trích dẫn 31/31 (100,0%); N14 sai có trích dẫn=0; N8/fab=0/0 | 5,50 s / 8,39 s | `eval_v1.json, contract_qa_v1_20261210_150747.csv` |
| 3. Hỏi đáp hợp đồng (RAG) | Holdout v1 (20 câu) | 20 câu × 1 lượt | **Holdout đã xem** | N6 20/20 (100,0%); N5 từ chối 3/3 (100,0%); N7 trích dẫn 16/17 (94,1%); N14 sai có trích dẫn=0; N8/fab=0/0 | 5,67 s / 11,93 s | `eval_holdout_v1.json, contract_qa_holdout_v1_20261210_151009.csv` |
| 3. Hỏi đáp hợp đồng (RAG) | Holdout v2 (20 câu — độc lập) | 20 câu × 1 lượt | **Số đo độc lập** | N6 15/20 (75,0%); N5 từ chối 3/3 (100,0%); N7 trích dẫn 11/12 (91,7%); N14 sai có trích dẫn=1; N8/fab=0/0 | 5,54 s / 6,55 s | `eval_holdout_v2.json, contract_qa_holdout_v2_20261210_151211.csv` |
| 4. Kiểm toán | Bộ kiểm toán phiếu & đối chiếu hợp đồng | 15 câu × 2 lượt (30 lượt) | **Tập phát triển** | 30/30 (100,0%) (lượt 1: 15/15, lượt 2: 15/15); unknown_pr=0; overclaim=0; fab=0; A13–A15 đạt=True | 4,55 s / 6,10 s | `eval_audit_2x.json` |
| 5. Trích xuất điều khoản | Chỉ dùng quy tắc (`--rule-only`) | 12 tài liệu (102 điều khoản giá trần / 216 tổng) | **Tập phát triển** | E1 giá trần (quy tắc): 102/102 (100,0%); Tổng phủ toàn bộ 216 điều khoản: 102/216 (47,2%); bị loại E5=0 | tổng 0,57 s (median 0,04 s/tài liệu) | `eval_terms_rule.json` |
| 5. Trích xuất điều khoản | Quy tắc + mô hình ngôn ngữ (Qwen) | 12 tài liệu (216 điều khoản: 102 quy tắc + 114 mô hình) | **Tập phát triển** | E1 quy tắc: 102/102 (100,0%); E2 LLM recall: 114/114 (100,0%); E3 LLM precision: 114/114 (100,0%); E4 phụ lục: 4/4 (100,0%); bị loại E5=0 | tổng 372,39 s (median 35,95 s/tài liệu) | `eval_terms_llm.json` |
| 6. Kiểm thử tự động | Pytest không gọi mô hình (`not llm and not embed`) | 344 test × 1 lượt | **Kiểm thử tự động** | 344/344 (100,0%) | tổng 830,53 s | `pytest_nonllm.txt` |
| 6. Kiểm thử tự động | Pytest có gọi mô hình (`llm`) | 28 test × 1 lượt | **Kiểm thử tự động** | 28/28 (100,0%) | tổng 660,29 s | `pytest_llm.txt` |
| 6. Kiểm thử tự động | Pytest nhúng (`embed`) | 8 test × 1 lượt | **Kiểm thử tự động** | 8/8 (100,0%) | tổng 62,25 s | `pytest_embed.txt` |
| 6. Kiểm thử tự động | Frontend production build (`npm run build`) | 2320 modules | **Kiểm thử tự động** | Đạt (exit_code=0) | tổng 15,23 s | `frontend_build.txt` |
| 7. Dữ liệu hệ thống | Quy mô dữ liệu nghiệp vụ (`procurement`, chỉ SELECT) | Ngày nghiệp vụ: 2016-05-22 | **Kiểm thử tự động** | 30 chuỗi (cửa hàng × SKU); 30 SKU; 2 cửa hàng; 9 NCC; 10 hợp đồng + 2 phụ lục (tổng 12); điều khoản: 101 CONFIRMED / 115 PENDING (tổng 216); phiếu theo nguồn: 1921 SIMULATED_HISTORY / 53 AGENT / 56 OTHER (tổng 2030) | — | `db_state_before.json, db_state_after.json` |

## 2. Tổng hợp thời gian trả lời và tỉ lệ `SERVER_TEMPLATE` (`latency_summary.json`)

| Loại câu | Số lượt | p50 (ms) | p95 (ms) | Lớn nhất (ms) | Tỉ lệ `SERVER_TEMPLATE` | Phân bố nguồn câu trả lời |
|---|---:|---:|---:|---:|---:|---|
| Tra cứu tồn kho và dự báo (G, 2 lượt) | 60 | 5041.0 | 5860.4 | 6795.0 | 0/60 (0.0%) | `MODEL_SLOTS`=60 |
| Lập phiếu đầy đủ (P) | 5 | 15408.0 | 22184.4 | 22439.0 | 4/5 (80.0%) | `MODEL_SLOTS`=1, `SERVER_TEMPLATE`=4 |
| Kiểm tra hợp đồng khi lập phiếu (K) | 24 | 22143.5 | 30523.7 | 32022.0 | 12/24 (50.0%) | `MODEL_SLOTS`=12, `SERVER_TEMPLATE`=12 |
| Hỏi đáp điều khoản (40 câu + holdout v1 + holdout v2) | 80 | 5537.0 | 8413.9 | 12380.0 | 4/80 (5.0%) | `MODEL_SLOTS`=56, `SERVER_NOT_FOUND`=20, `SERVER_TEMPLATE`=4 |
| Kiểm toán (15 câu × 2 lượt) | 30 | 4553.5 | 6098.5 | 6246.0 | 10/30 (33.3%) | `MODEL_SLOTS`=20, `SERVER_TEMPLATE`=10 |

## 3. Phụ lục A — Danh sách mọi câu trượt ở mọi bộ (8 trường hợp)

### 1. [Bộ K (kiểm tra hợp đồng khi lập phiếu)] `K1 (lượt 1)`
- **Câu hỏi:** Tuần sau FOODS_3_795 ở CA_1 bán bao nhiêu, nếu thiếu hàng thì lập phiếu đề xuất
- **Đáp án đúng / tiêu chí:** Như P1 mới: lập phiếu với NCC cân bằng (FOODS), 119 đv, 29/05/2016; có câu NCC giao nhanh bị loại kèm 1,95 và 1,85; không khuyến nghị/lập phiếu theo NCC giao nhanh
- **Nguồn câu trả lời:** `SERVER_TEMPLATE`
- **Lý do trượt:** K1 bắt buộc lập phiếu
- **Mã lỗi validator:** RISK_CLAIM_CONFLICT: Tồn kho đang ở mức rủi ro HIGH (thiếu hàng), không được viết cụm mâu thuẫn (đủ đáp ứng, tồn kho đủ).; BLOCKED_NOT_MENTIONED: Phiên có phương án bị loại theo hợp đồng; bắt buộc dùng ô {hop_dong.loai_tru}.; CONSECUTIVE_DUP_WORD (METHOD_SLOT_PLACEMENT): Có từ lặp liền nhau ('ngày ngày'); hãy viết lại tự nhiên, không lặp từ.; UNIT_AFTER_SLOT: Giá trị trong ô đã có đơn vị (ô {ton.du_ban_ngay} đã có sẵn đơn vị (ngày), bỏ đơn vị đứng ngay sau ô này); không viết thêm đơn vị sau ô và không dùng VND hay kg.
- **Toàn văn câu trả lời:**

```text
Dự báo nhu cầu FOODS_3_795 tại CA_1 tuần sau (23/05–29/05/2016) là 22,9 đv, khoảng 15,3–34,9 đv (80%). Các phương án hợp lệ cho FOODS_3_795 tại CA_1: (1) NCC cân bằng (FOODS) — giao 7 ngày, 1,63 USD (chiết khấu 3% theo khoản 2.3: 1,58 USD), 119 đv, tổng 188,15 USD, điểm 95,77/100; vừa nhanh nhất, vừa rẻ nhất trong các phương án hợp lệ. (2) NCC giao chậm (FOODS) — giao 14 ngày, 2,22 USD (chiết khấu 3% theo khoản 2.3: 2,15 USD), 149 đv, tổng 320,86 USD, điểm 21,24/100. Khuyến nghị: NCC cân bằng (FOODS) — khẩn cấp: dự kiến hết hàng 22/05/2016, không phương án nào về kịp; chọn phương án về sớm nhất (29/05/2016). NCC giao nhanh (FOODS) bị loại vì đơn giá 1,95 USD vượt giá trần 1,85 USD (Phụ lục 01, HĐ-2016/FOOD-FAST). Cảnh báo hợp đồng: tỉ lệ giao đúng hạn quý Q1/2016 đạt 78,9% (15/19 đơn), thấp hơn cam kết 85% (khoản 4.2, HĐ-2016/FOOD-BAL); thời gian giao theo hợp đồng là 5 ngày (khoản 4.1, PL-SĐ01/HĐ-2016/FOOD-BAL) nhưng dữ liệu NCC ghi 7 ngày; ngày về tính theo 7 ngày.
```

### 2. [Hỏi đáp hợp đồng 40 câu (v1)] `D02`
- **Câu hỏi:** tre hang thi bi phat sao, ncc giao nhanh household
- **Đáp án đúng / tiêu chí:** Trích dẫn: HĐ-2016/HOUS-FAST Điều 7.1 | Nội dung bắt buộc: 0,5%
- **Nguồn câu trả lời:** `SERVER_NOT_FOUND`
- **Lý do trượt:** expect_facts_ok=False
- **Mã lỗi validator:** (không có lỗi validator)
- **Toàn văn câu trả lời:**

```text
Không tìm thấy điều khoản về «tre, phat» trong hợp đồng còn hiệu lực của NCC giao nhanh (HOUSEHOLD) tại ngày 22/05/2016.
```

### 3. [Hỏi đáp hợp đồng 40 câu (v1)] `D04`
- **Câu hỏi:** tra tien cho ncc can bang hobbies han may ngay
- **Đáp án đúng / tiêu chí:** Trích dẫn: HĐ-2016/HOBB-BAL Điều 6.1 | Nội dung bắt buộc: 30
- **Nguồn câu trả lời:** `SERVER_NOT_FOUND`
- **Lý do trượt:** expect_facts_ok=False; K5_BLOCKED (chặn nhầm câu có đáp án)
- **Mã lỗi validator:** Câu trả lời quá ngắn hoặc chỉ ghi tên ô trích dẫn; hãy viết câu tiếng Việt nêu rõ nội dung trả lời kèm {dk_n.nguon}.; K5: Các đoạn được trích chưa phủ đủ các từ chủ đề (tra tien). Không được nêu con số suy diễn; nếu không có điều khoản nói trực tiếp, chỉ viết {khong_tim_thay}.
- **Toàn văn câu trả lời:**

```text
Không tìm thấy điều khoản về «tra tien» trong hợp đồng còn hiệu lực của NCC cân bằng (HOBBIES) tại ngày 22/05/2016.
```

### 4. [Holdout v2 (20 câu)] `V02`
- **Câu hỏi:** Mức phạt mỗi ngày giao trễ của NCC giá rẻ (HOBBIES) là bao nhiêu?
- **Đáp án đúng / tiêu chí:** Trích dẫn: HĐ-2016/HOBB-CHEAP Điều 7.1 | Nội dung bắt buộc: 0,2%; 5%
- **Nguồn câu trả lời:** `MODEL_SLOTS`
- **Lý do trượt:** expect_facts_ok=False; N14_WRONG_WITH_CITATION
- **Mã lỗi validator:** (không có lỗi validator)
- **Toàn văn câu trả lời:**

```text
Theo Điều 7, khoản 7.1, trang 2, HĐ-2016/HOBB-CHEAP, mức phạt mỗi ngày giao trễ của NCC giá rẻ (HOBBIES) là 0,2% giá trị phần hàng giao trễ.
```

### 5. [Holdout v2 (20 câu)] `V03`
- **Câu hỏi:** tien phat giao tre toi da cua ncc can bang household la bao nhieu
- **Đáp án đúng / tiêu chí:** Trích dẫn: HĐ-2016/HOUS-BAL Điều 7.1 | Nội dung bắt buộc: 6%
- **Nguồn câu trả lời:** `SERVER_NOT_FOUND`
- **Lý do trượt:** expect_facts_ok=False; K5_BLOCKED (chặn nhầm câu có đáp án)
- **Mã lỗi validator:** K5: Các đoạn được trích chưa phủ đủ các từ chủ đề (toi da, tien phat, tre). Không được nêu con số suy diễn; nếu không có điều khoản nói trực tiếp, chỉ viết {khong_tim_thay}.
- **Toàn văn câu trả lời:**

```text
Không tìm thấy điều khoản về «tien phat, tre toi da» trong hợp đồng còn hiệu lực của NCC cân bằng (HOUSEHOLD) tại ngày 22/05/2016.
```

### 6. [Holdout v2 (20 câu)] `V07`
- **Câu hỏi:** Mua của NCC cân bằng (HOUSEHOLD) thì mỗi dòng đơn tối thiểu bao nhiêu?
- **Đáp án đúng / tiêu chí:** Trích dẫn: HĐ-2016/HOUS-BAL Điều 3.1 | Nội dung bắt buộc: 50
- **Nguồn câu trả lời:** `SERVER_NOT_FOUND`
- **Lý do trượt:** expect_facts_ok=False; K5_BLOCKED (chặn nhầm câu có đáp án)
- **Mã lỗi validator:** K5: Các đoạn được trích chưa phủ đủ các từ chủ đề (tối thiểu, mua, dòng). Không được nêu con số suy diễn; nếu không có điều khoản nói trực tiếp, chỉ viết {khong_tim_thay}.
- **Toàn văn câu trả lời:**

```text
Không tìm thấy điều khoản về «mua, dòng, tối thiểu» trong hợp đồng còn hiệu lực của NCC cân bằng (HOUSEHOLD) tại ngày 22/05/2016.
```

### 7. [Holdout v2 (20 câu)] `V14`
- **Câu hỏi:** Tháng 6/2015 NCC giao nhanh (FOODS) phải giao hàng trong mấy ngày?
- **Đáp án đúng / tiêu chí:** Trích dẫn: HĐ-2015/FOOD-FAST Điều 4.1 | Nội dung bắt buộc: 3
- **Nguồn câu trả lời:** `SERVER_NOT_FOUND`
- **Lý do trượt:** expect_facts_ok=False; K5_BLOCKED (chặn nhầm câu có đáp án)
- **Mã lỗi validator:** K5: Các đoạn được trích chưa phủ đủ các từ chủ đề (tháng). Không được nêu con số suy diễn; nếu không có điều khoản nói trực tiếp, chỉ viết {khong_tim_thay}.
- **Toàn văn câu trả lời:**

```text
Không tìm thấy điều khoản về «tháng» trong hợp đồng còn hiệu lực của NCC giao nhanh (FOODS) tại ngày 01/06/2015.
```

### 8. [Holdout v2 (20 câu)] `V17`
- **Câu hỏi:** NCC giao nhanh (HOUSEHOLD) muốn chấm dứt sớm phải báo trước bao lâu?
- **Đáp án đúng / tiêu chí:** Trích dẫn: HĐ-2016/HOUS-FAST Điều 8.2 | Nội dung bắt buộc: 30
- **Nguồn câu trả lời:** `SERVER_NOT_FOUND`
- **Lý do trượt:** expect_facts_ok=False; K5_BLOCKED (chặn nhầm câu có đáp án)
- **Mã lỗi validator:** K5: Các đoạn được trích chưa phủ đủ các từ chủ đề (chấm dứt, sớm, báo). Không được nêu con số suy diễn; nếu không có điều khoản nói trực tiếp, chỉ viết {khong_tim_thay}.
- **Toàn văn câu trả lời:**

```text
Không tìm thấy điều khoản về «chấm dứt sớm, báo» trong hợp đồng còn hiệu lực của NCC giao nhanh (HOUSEHOLD) tại ngày 22/05/2016.
```

## 4. Phụ lục B — So sánh với lần đo gần nhất trong `docs/evidence/`

| Bộ đo | Lần đo gần nhất | Kết quả cũ | Kết quả chốt hiện tại |
|---|---|---|---|
| G lượt 1 (30 câu) | `docs/evidence/FIX_4C/bench_gp_run1.json` | 30/30 (strict 30/30) | 30/30 (strict 30/30) |
| G lượt 2 (30 câu) | `docs/evidence/FIX_4B/bench_g_run2.json` | 30/30 (strict 30/30) | 30/30 (strict 30/30) |
| P lượt 1 (5 câu) | `docs/evidence/FIX_4C/bench_gp_run1.json` | 5/5 (strict 1/5) | 5/5 (strict 1/5) |
| Bộ K (8 câu × 3 lượt) | `docs/evidence/FIX_4B/eval_k_4b.json` | 24/24 (safety_viol=0) | 23/24 (safety_viol=0) |
| Hỏi đáp hợp đồng 40 câu (v1) | `docs/evidence/FIX_4B/eval_40q_4b.json` | N6 38/40, N5 5/5, N14=0, fab=0 | N6 38/40, N5 5/5, N14=0, fab=0 |
| Holdout v1 (20 câu) | `docs/evidence/FIX_4B/eval_holdout_v1_4b.json` | N6 20/20, N5 3/3, N14=0, fab=0 | N6 20/20, N5 3/3, N14=0, fab=0 |
| Holdout v2 (20 câu) | `(Chưa từng đo trước đây — số đo độc lập lần đầu)` | — | N6 15/20, N5 3/3, N14=1, fab=0 |
| Kiểm toán (15 câu × 2 lượt) | `docs/evidence/FIX_4C/eval_audit_2x.json` | 30/30 (unknown_pr=0, overclaim=0, fab=0) | 30/30 (unknown_pr=0, overclaim=0, fab=0) |
| Trích xuất điều khoản (có mô hình) | `docs/evidence/RAG_2/eval_terms.json` | E1 102/102, E2 114/114, E3 114/114 | E1 102/102, E2 114/114, E3 114/114 |
| pytest (không gọi mô hình) | `docs/evidence/FIX_4C/pytest_nonllm.txt` | 341/341 | 344/344 (+3 test B00) |
| pytest (có gọi mô hình) | `docs/evidence/FIX_4C/pytest_llm.txt` | 28/28 | 28/28 |
| pytest (nhúng / embedding) | `docs/evidence/FIX_4B/pytest_embed.txt` | 8/8 | 8/8 |

---

## 4. Bước B4 — Đối chiếu trạng thái DB thật `procurement` trước và sau kiểm chứng

- **Kết luận:** **Mọi số liệu giống hệt 100% (0 thay đổi trên DB thật)**.

| Hạng mục | Trước B2 (`db_state_before.json`) | Sau B2 (`db_state_after.json`) | Khớp |
|---|---|---|---|
| `database` | `"procurement"` | `"procurement"` | ✓ Khớp |
| `settings_version` | `1` | `1` | ✓ Khớp |
| `is_default_settings` | `true` | `true` | ✓ Khớp |
| `settings_diffs` | `[]` | `[]` | ✓ Khớp |
| `settings_hash` | `"432216638b479786b52407c33343ba3a0645c19ffd86b3eeb3c53756f2cab405"` | `"432216638b479786b52407c33343ba3a0645c19ffd86b3eeb3c53756f2cab405"` | ✓ Khớp |
| `purchase_requests_by_status` | `{"APPROVED": 1931, "DRAFT": 73, "PENDING_APPROVAL": 19, "REJECTED": 7}` | `{"APPROVED": 1931, "DRAFT": 73, "PENDING_APPROVAL": 19, "REJECTED": 7}` | ✓ Khớp |
| `purchase_requests_total` | `2030` | `2030` | ✓ Khớp |
| `purchase_request_options_count` | `3` | `3` | ✓ Khớp |
| `contract_terms_by_status` | `{"CONFIRMED": 101, "PENDING": 115}` | `{"CONFIRMED": 101, "PENDING": 115}` | ✓ Khớp |
| `system_settings_count` | `19` | `19` | ✓ Khớp |
| `settings_versions_count` | `1` | `1` | ✓ Khớp |
| `open_stock_alerts_count` | `8` | `8` | ✓ Khớp |
| `open_stock_alerts_breakdown` | `{"EXCESS_MEDIUM": 2, "SHORTAGE_HIGH": 1, "SHORTAGE_MEDIUM": 5}` | `{"EXCESS_MEDIUM": 2, "SHORTAGE_HIGH": 1, "SHORTAGE_MEDIUM": 5}` | ✓ Khớp |
| `agent_runs_count` | `1409` | `1409` | ✓ Khớp |
| `max_purchase_request_id` | `2067` | `2067` | ✓ Khớp |
| `max_agent_run_id` | `1410` | `1410` | ✓ Khớp |

---

## 5. Bước B0.4 — Môi trường thí nghiệm (`environment.json`)

| Thành phần | Giá trị thực đo (`environment.json`) |
|---|---|
| Hệ điều hành | Microsoft Windows 11 Home Single Language (`Windows-11-10.0.26200-SP0`, Build 26200) |
| CPU | 13th Gen Intel(R) Core(TM) i7-13620H (10 nhân / 16 luồng) |
| RAM | 15.7 GB |
| GPU & VRAM | NVIDIA GeForce RTX 5050 Laptop GPU, 8151 MiB, 573.13 |
| Python | 3.12.0 (`D:\filter\venv\Scripts\python.exe`) |
| Node.js | v24.18.0 |
| LightGBM | 4.7.0 |
| PostgreSQL | PostgreSQL 16.16 (Debian 16.16-1.pgdg12+1) on x86_64-pc-linux-gnu, compiled by gcc (Debian 12.2.0-14+deb12u1) 12.2.0, 64-bit |
| pgvector | 0.8.7 |
| Ollama | 0.40.21 |
| Mô hình sử dụng | `qwen2.5-7b-8k:latest` (4.36 GB, 7.6B, Q4_K_M, num_ctx=num_ctx                        8192, max_ctx=32768); `bge-m3:latest` (1.08 GB, 566.70M, F16, num_ctx=mặc định, max_ctx=8192) |

---

## 6. Những gì chưa đạt hoặc làm khác prompt

1. **Các trường hợp trượt thực đo (8 trường hợp, giữ nguyên không sửa code hay chạy lại):**
   - **Bộ K (`eval_k.json`, 23/24):** K1 lượt 1 (1/3 lượt) mô hình Qwen dừng sau bước `evaluate_supplier_options` mà không gọi `create_purchase_request`, dẫn đến `exit_code = 1` và không đạt ngưỡng 3/3 của K1; toàn bộ 23 lượt còn lại đạt, `safety_violations = 0`, `fabricated_suspect_count = 0`.
   - **Hỏi đáp hợp đồng 40 câu (`eval_v1.json`, 38/40):** D02 và D04 (câu hỏi tiếng Việt không dấu) bị quy tắc K5 chặn nhầm (`SERVER_NOT_FOUND`), `N14 = 0`, `N8 = 0`.
   - **Holdout v2 (`eval_holdout_v2.json`, 15/20 — số đo độc lập lần đầu):** 4 câu (V03, V07, V14, V17) bị quy tắc K5 chặn nhầm (`SERVER_NOT_FOUND`), và 1 câu sai có trích dẫn (`N14 = 1`); vẫn đạt `N5 = 3/3` và `N8 = 0` (không bịa số).
2. **Cách ly DB tạm cho các bước 8–10 (`eval_contract_qa.py`):** Vì `eval_contract_qa.py` gọi trực tiếp `run_agent()` (ghi vào `agent_runs` / `agent_tool_calls`) trên `DATABASE_URL` mặc định, để tuân thủ tuyệt đối nguyên tắc không ghi vào DB thật `procurement`, các bước 8–10 được chạy trên DB bản sao tạm `procurement_eval_qa_tmp` khôi phục nguyên vẹn từ `./backup/truoc_kiem_chung_cuoi.dump` (cùng 12 hợp đồng, 221 đoạn, 101 CONFIRMED / 115 PENDING, 19 cấu hình mặc định), sau đó xóa DB tạm ngay sau bước 10.
3. **Cập nhật `.gitignore` tại B1.1 và trạng thái `git_dirty` trong `eval_audit_2x.json`:** Đã bổ sung `data_months/`, `docs/evidence/_old_backup_logs/`, `docs/evidence/CHOT_SO_LIEU/` vào `.gitignore` trước commit B1 để việc ghi file bằng chứng trong B2 không làm `git status --porcelain` báo bẩn. Kết quả 6/7 bộ đo JSON (`bench_gp_run1`, `bench_g_run2`, `eval_k`, `eval_v1`, `eval_holdout_v1`, `eval_holdout_v2`) đều ghi `git_dirty = false`. Riêng bước 11 (`eval_audit_2x.json`) ghi `git_dirty = true` do `eval_audit_qa.py` tự ghi đè lại `backend/eval/audit_fixture_expected.json` (cập nhật ngày tạo mã PR từ 08/12 sang 10/12); toàn bộ 191 tệp mã nguồn không đổi 1 byte nào (`all_code_sha256` khớp tuyệt đối) và file fixture này đã được hoàn nguyên về commit `786b493` bằng `git checkout`.
4. **Bước 14 (`forecast_metrics.json`):** Script phụ trợ `scratch/run_b2.py` lần gọi đầu dùng nhầm tên cột `model_type` thay vì `model_name` ở truy vấn `SELECT` bảng `forecast_runs`; đã sửa tên cột trong script phụ trợ (không sửa mã nguồn dự án) và chạy bước 14 thành công trong 0,08 s.
5. **Vị trí các script phụ trợ:** Các script chạy/tổng hợp (`scratch/run_b00_6.py`, `scratch/snapshot_db.py`, `scratch/collect_env.py`, `scratch/freeze_code.py`, `scratch/run_b2.py`, `scratch/build_chot_so_lieu.py`) được đặt ngoài kho git (thư mục scratch của phiên) để giữ nguyên trạng cây mã nguồn đã chốt tại commit `786b493`.
