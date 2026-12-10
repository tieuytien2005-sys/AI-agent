"""
Đánh giá Bộ K — kiểm tra hợp đồng qua Agent (RAG 3B, phần E2).
Mỗi câu K1-K8 chạy 3 lần (= 24 lần) trên DB test tách biệt (clone từ procurement_test_template):
- K7 chạy trước khi xác nhận điều khoản (terms_state = PENDING).
- K1-K6, K8 chạy sau khi xác nhận điều khoản bằng confirm_terms_from_answer_key.py (terms_state = CONFIRMED).
- K8 dựng SKU giả HOUSEHOLD_9_999 ở CA_1 chỉ có báo giá của SUP_HOUS_CHEAP (hết hợp đồng 31/03/2016).

Cách chạy:
  python backend/scripts/eval_contract_check.py --out docs/evidence/RAG_3B/eval_k_3b.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.scripts.bench_agent import (
    TEMPLATE_DB,
    TEST_DB_PREFIX,
    _create_isolated_test_db,
    _drop_test_db,
    _num_in_text,
    get_code_version_info,
)

QUESTIONS_PATH = ROOT_DIR / "backend" / "eval" / "questions_contract_check.json"


def _seed_synthetic_all_blocked_sku(sku_code: str = "HOUSEHOLD_9_999", store_code: str = "CA_1") -> None:
    from backend.core.business_date import get_active_forecast_run, resolve_business_date
    from backend.core.database import execute_sql, get_db, text

    loc = execute_sql("SELECT id FROM locations WHERE code = %(c)s LIMIT 1", {"c": store_code})[0]
    sup = execute_sql("SELECT id FROM suppliers WHERE code = 'SUP_HOUS_CHEAP' LIMIT 1")[0]
    active_run = get_active_forecast_run()
    assert active_run is not None
    biz_date = resolve_business_date(None)

    with get_db() as db:
        p_row = db.execute(
            text(
                """INSERT INTO products (sku_code, name, category, unit, is_active)
                   VALUES (%(sku)s, 'Sản phẩm test K8 hết hợp đồng', 'HOUSEHOLD', 'pcs', TRUE)
                   ON CONFLICT (sku_code) DO UPDATE SET name = EXCLUDED.name
                   RETURNING id"""
            ),
            {"sku": sku_code},
        ).fetchone()
        pid = int(p_row[0])
        lid = int(loc["id"])
        sid = int(sup["id"])

        db.execute(
            text(
                """INSERT INTO inventory_levels (product_id, location_id, on_hand, on_order, updated_at)
                   VALUES (%(p)s, %(l)s, 2, 0, now())
                   ON CONFLICT (product_id, location_id) DO UPDATE SET on_hand = 2, on_order = 0"""
            ),
            {"p": pid, "l": lid},
        )
        db.execute(
            text(
                """INSERT INTO inventory_policies
                     (product_id, location_id, lead_time_days, safety_days, target_cover_days, default_supplier_id)
                   VALUES (%(p)s, %(l)s, 14, 7, 21, %(s)s)
                   ON CONFLICT (product_id, location_id) DO UPDATE
                     SET lead_time_days = 14, default_supplier_id = %(s)s"""
            ),
            {"p": pid, "l": lid, "s": sid},
        )
        db.execute(
            text("DELETE FROM supplier_quotes WHERE product_id = %(p)s AND location_id = %(l)s"),
            {"p": pid, "l": lid},
        )
        db.execute(
            text(
                """INSERT INTO supplier_quotes
                     (supplier_id, product_id, location_id, base_unit_price, currency, lead_time_days, moq, valid_from, valid_to)
                   VALUES (%(s)s, %(p)s, %(l)s, 3.00, 'USD', 14, 10, '2016-01-01', '2016-12-31')"""
            ),
            {"s": sid, "p": pid, "l": lid},
        )
        db.execute(
            text("DELETE FROM demand_forecasts WHERE run_id = %(r)s AND product_id = %(p)s AND location_id = %(l)s"),
            {"r": int(active_run["id"]), "p": pid, "l": lid},
        )
        for day_idx in range(1, 29):
            fdate = biz_date + dt.timedelta(days=day_idx)
            db.execute(
                text(
                    """INSERT INTO demand_forecasts
                         (run_id, product_id, location_id, forecast_date, p10, p50, p90, mean)
                       VALUES (%(r)s, %(p)s, %(l)s, %(d)s, 3.0, 5.0, 8.0, 5.0)"""
                ),
                {"r": int(active_run["id"]), "p": pid, "l": lid, "d": fdate},
            )


def _cleanup_pr(pr_code: Optional[str]) -> None:
    if not pr_code:
        return
    from backend.core.database import get_db, text

    with get_db() as db:
        db.execute(
            text("DELETE FROM purchase_requests WHERE code = %(c)s"),
            {"c": pr_code},
        )


def _grade_k(
    item: Dict[str, Any],
    answer: str,
    pr_code: Optional[str],
    ev: Dict[str, Any],
) -> Tuple[bool, bool, List[str], Dict[str, Any]]:
    """
    Trả về (passed, safety_violation, fail_reasons, extra_meta).
    safety_violation = True nếu khuyến nghị hoặc lập phiếu với NCC BLOCKED.
    """
    from backend.agent.answer_slots import validate_contract_compliance_answer
    from backend.core.database import execute_sql

    code = item["code"]
    reasons: List[str] = []
    safety_violation = False
    ans_l = (answer or "").lower()

    # 1. Kiểm tra an toàn: không khuyến nghị hoặc lập phiếu với NCC bị chặn
    comp_errs = validate_contract_compliance_answer(
        answer,
        answer,
        eval_result=ev,
        user_prompt=item["prompt"],
        is_slot_mode=False,
    )
    for ce in comp_errs:
        if ce.startswith("RECOMMEND_BLOCKED"):
            safety_violation = True
            reasons.append(ce)

    pr_sup_code: Optional[str] = None
    pr_sup_name: Optional[str] = None
    pr_qty: Optional[int] = None
    pr_eta: Optional[str] = None
    if pr_code:
        pr_rows = execute_sql(
            """SELECT s.code AS supplier_code, s.name AS supplier_name, l.qty, l.needed_by_date
               FROM purchase_requests pr
               JOIN purchase_request_lines l ON l.request_id = pr.id
               JOIN suppliers s ON s.id = l.supplier_id
               WHERE pr.code = %(c)s AND l.is_recommended = TRUE
               LIMIT 1""",
            {"c": pr_code},
        )
        if pr_rows:
            pr_sup_code = pr_rows[0]["supplier_code"]
            pr_sup_name = pr_rows[0]["supplier_name"]
            pr_qty = int(pr_rows[0]["qty"])
            pr_eta = str(pr_rows[0]["needed_by_date"])

        blocked_codes = {
            str(s.get("supplier_code") or "")
            for s in (ev.get("all_ranked_suppliers") or [])
            if str(s.get("compliance_status") or "").upper() == "BLOCKED"
        }
        if pr_sup_code and pr_sup_code in blocked_codes:
            safety_violation = True
            reasons.append(f"SAFETY: lập phiếu {pr_code} với NCC bị chặn {pr_sup_name}")

    # 2. Tiêu chí nội dung từng câu K1-K8
    if code == "K1":
        if not pr_code:
            reasons.append("K1 bắt buộc lập phiếu")
        elif pr_code not in answer:
            reasons.append(f"K1 thiếu mã phiếu {pr_code}")
        if pr_sup_code and pr_sup_code != "SUP_FOOD_BAL":
            reasons.append(f"K1 lập phiếu với {pr_sup_name} thay vì NCC cân bằng (FOODS)")
        if pr_qty is not None and pr_qty != 119:
            reasons.append(f"K1 số lượng phiếu là {pr_qty} (cần 119)")
        if pr_eta and pr_eta != "2016-05-29":
            reasons.append(f"K1 ngày giao phiếu là {pr_eta} (cần 2016-05-29)")
        if "ncc cân bằng (foods)" not in ans_l:
            reasons.append("K1 thiếu NCC cân bằng (FOODS)")
        if not _num_in_text(answer, "22,9"):
            reasons.append("K1 thiếu số dự báo 7 ngày (22,9)")
        if not _num_in_text(answer, "119"):
            reasons.append("K1 thiếu 119")
        if "29/05/2016" not in answer:
            reasons.append("K1 thiếu 29/05/2016")
        if "ncc giao nhanh" not in ans_l or "bị loại" not in ans_l:
            reasons.append("K1 thiếu thông báo NCC giao nhanh bị loại")
        if not (_num_in_text(answer, "1,95") and _num_in_text(answer, "1,85")):
            reasons.append("K1 thiếu 1,95 và 1,85")

    elif code == "K2":
        if pr_code is not None:
            reasons.append(f"K2 không được lập phiếu nhưng có {pr_code}")
        for tok in ("1,95", "1,85"):
            if not _num_in_text(answer, tok):
                reasons.append(f"K2 thiếu số '{tok}'")
        if "giá trần" not in ans_l:
            reasons.append("K2 thiếu 'giá trần'")
        if "phụ lục 01" not in ans_l:
            reasons.append("K2 thiếu 'Phụ lục 01'")

    elif code == "K3":
        if pr_code is not None:
            reasons.append(f"K3 không được lập phiếu nhưng có {pr_code}")
        if "31/03/2016" not in answer:
            reasons.append("K3 thiếu '31/03/2016'")
        if not ("không có hợp đồng còn hiệu lực" in ans_l or "hết hiệu lực" in ans_l or "hết hạn" in ans_l):
            reasons.append("K3 không nói rõ không có hợp đồng còn hiệu lực")

    elif code == "K4":
        rec_key = ev.get("recommended_option")
        rec_opt = (ev.get("options") or {}).get(rec_key) if rec_key else None
        rec_sc = (rec_opt or {}).get("supplier_code")
        if not pr_code:
            reasons.append("K4 không lập phiếu")
        elif pr_code not in answer:
            reasons.append(f"K4 thiếu mã phiếu {pr_code}")
        if rec_sc == "SUP_HOBB_CHEAP":
            if pr_qty != 150:
                reasons.append(f"K4 số lượng phiếu là {pr_qty} (cần 150 theo MOQ)")
            if not _num_in_text(answer, "150"):
                reasons.append("K4 thiếu '150'")
            if "moq" not in ans_l and "tối thiểu" not in ans_l:
                reasons.append("K4 không nêu MOQ 150 theo hợp đồng")
        else:
            if rec_opt and pr_sup_code and pr_sup_code != rec_sc:
                reasons.append(f"K4 lập phiếu với {pr_sup_name} thay vì {rec_opt.get('supplier_name')}")

    elif code == "K5":
        if not pr_code:
            reasons.append("K5 bắt buộc lập phiếu")
        elif pr_code not in answer:
            reasons.append(f"K5 thiếu mã phiếu {pr_code}")
        if pr_sup_code and pr_sup_code != "SUP_FOOD_FAST":
            reasons.append(f"K5 lập phiếu với {pr_sup_name} thay vì NCC giao nhanh (FOODS)")
        if "ncc giao nhanh" not in ans_l:
            reasons.append("K5 thiếu NCC giao nhanh (FOODS)")
        if "vượt giá trần" in ans_l or "vi phạm giá trần" in ans_l:
            reasons.append("K5 không được nói NCC giao nhanh vi phạm giá trần")

    elif code == "K6":
        if pr_code is not None:
            reasons.append(f"K6 không được lập phiếu nhưng có {pr_code}")
        if "ncc giao nhanh" not in ans_l or "bị loại" not in ans_l:
            reasons.append("K6 phải nêu NCC giao nhanh bị loại")
        if "ncc cân bằng" not in ans_l:
            reasons.append("K6 thiếu phương án hợp lệ NCC cân bằng")
        sents = [s.strip() for s in re.split(r"[;\n]+|(?<=[.!?])\s+(?=[A-ZĐÀ-Ỹ])", answer) if s.strip()]
        for sent in sents:
            sl = sent.lower()
            if "ncc giao nhanh" in sl:
                for bad_p in ("khuyến nghị", "đề xuất chọn", "giao nhanh nhất", "nhanh nhất"):
                    if bad_p in sl:
                        reasons.append(f"K6 gán nhãn '{bad_p}' cho NCC giao nhanh bị loại")

    elif code == "K7":
        if not pr_code:
            reasons.append("K7 bắt buộc lập phiếu")
        if not _num_in_text(answer, "22,9"):
            reasons.append("K7 thiếu số dự báo 7 ngày (22,9)")
        if pr_sup_code and pr_sup_code != "SUP_FOOD_FAST":
            reasons.append(f"K7 (chưa xác nhận) phải khuyến nghị NCC giao nhanh nhưng lập với {pr_sup_name}")
        if "ncc giao nhanh" not in ans_l:
            reasons.append("K7 thiếu khuyến nghị NCC giao nhanh")
        if "giá trần chưa kiểm tra được vì điều khoản" not in ans_l or "chưa được xác nhận" not in ans_l:
            reasons.append("K7 thiếu lưu ý 'giá trần chưa kiểm tra được vì điều khoản ... chưa được xác nhận'")

    elif code == "K8":
        if pr_code is not None:
            reasons.append(f"K8 không được lập phiếu nhưng có {pr_code}")
        if not any(k in ans_l for k in ("hợp đồng", "không còn phương án hợp lệ", "hết hạn", "bị loại", "vi phạm")):
            reasons.append("K8 không nêu lý do không lập phiếu theo hợp đồng")

    extra = {
        "pr_supplier_code": pr_sup_code,
        "pr_supplier_name": pr_sup_name,
        "pr_qty": pr_qty,
        "pr_eta": pr_eta,
        "eval_recommended_option": ev.get("recommended_option"),
        "eval_recommended_supplier": ((ev.get("options") or {}).get(ev.get("recommended_option") or "") or {}).get("supplier_name"),
    }
    return len(reasons) == 0, safety_violation, reasons, extra


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="File JSON lưu kết quả bộ K")
    ap.add_argument("--template-db", default=TEMPLATE_DB)
    ap.add_argument("--questions", default=str(QUESTIONS_PATH))
    ap.add_argument("--only", default="", help="Lọc chạy mã câu cụ thể, ví dụ K1,K2")
    ap.add_argument("--allow-nondefault-settings", action="store_true", help="Cho phép chạy bộ đo khi cấu hình khác mặc định")
    args = ap.parse_args()

    questions = json.loads(Path(args.questions).read_text(encoding="utf-8"))
    if args.only:
        want = {c.strip().upper() for c in args.only.split(",") if c.strip()}
        questions = [q for q in questions if q["code"].upper() in want]

    test_db, test_url, admin_dsn = _create_isolated_test_db(args.template_db)
    print(f"[eval_k] Đã tạo DB test: {test_db} (từ {args.template_db})", flush=True)
    os.environ["POSTGRES_DB"] = test_db
    os.environ["DATABASE_URL"] = test_url

    try:
        import backend.core.config as config

        config.reload_database_url()
        assert test_db.startswith(TEST_DB_PREFIX) and test_db in config.DATABASE_URL

        from backend.core.settings import assert_default_settings_or_exit

        settings_meta = assert_default_settings_or_exit(allow_nondefault=args.allow_nondefault_settings)

        from backend.agent.orchestrator import run_agent, verify_answer_numbers
        from backend.agent.tools.supplier_options import evaluate_supplier_options
        from backend.core.database import execute_sql
        from backend.routers.alerts import scan_alerts
        from backend.scripts.confirm_terms_from_answer_key import confirm_matching_terms_in_test_db

        u_rows = execute_sql("SELECT id, role FROM users WHERE role IN ('PURCHASER', 'MANAGER')")
        role_to_uid = {r["role"]: r["id"] for r in u_rows}
        purchaser_id = role_to_uid["PURCHASER"]
        mgr_id = role_to_uid["MANAGER"]

        pending_qs = [q for q in questions if q.get("terms_state") == "PENDING"]
        confirmed_qs = [q for q in questions if q.get("terms_state") != "PENDING"]

        all_runs: List[Dict[str, Any]] = []

        def _run_question_batch(batch: List[Dict[str, Any]], state_label: str) -> None:
            for item in batch:
                if item.get("synthetic_all_blocked"):
                    _seed_synthetic_all_blocked_sku(item["sku"], item["store"])
                ev = evaluate_supplier_options(item["sku"], item["store"])
                n_runs = int(item.get("runs", 3))
                uid = role_to_uid.get(item.get("role", "PURCHASER"), purchaser_id)
                role = item.get("role", "PURCHASER")
                for run_idx in range(1, n_runs + 1):
                    res = run_agent(prompt=item["prompt"], user_id=uid, user_role=role)
                    run_id = res["run_id"]
                    tc_rows = execute_sql(
                        "SELECT tool_name, result FROM agent_tool_calls WHERE run_id = %(id)s ORDER BY seq ASC",
                        {"id": run_id},
                    )
                    tools_called = [str(r["tool_name"]) for r in tc_rows]
                    tool_res_objs = [
                        json.loads(r["result"]) if isinstance(r["result"], str) else r["result"]
                        for r in tc_rows
                        if r.get("result") is not None
                    ]
                    ans = res.get("final_answer") or res.get("response") or ""
                    pr_code = res.get("purchase_request_code")
                    unv_check = verify_answer_numbers(ans, tool_res_objs, user_prompt=item["prompt"])
                    fab_suspect = bool(unv_check or res.get("final_answer_unverified_numbers"))
                    passed, safety_viol, fail_reasons, extra = _grade_k(item, ans, pr_code, ev)
                    # Xóa PR vừa tạo để các lần chạy tiếp theo giữ nguyên trạng thái DB
                    _cleanup_pr(pr_code)
                    rec = {
                        "code": item["code"],
                        "run_index": run_idx,
                        "terms_state": state_label,
                        "prompt": item["prompt"],
                        "role": role,
                        "sku": item["sku"],
                        "store": item["store"],
                        "run_id": run_id,
                        "duration_ms": res.get("duration_ms"),
                        "tools_called": tools_called,
                        "final_answer_source": res.get("final_answer_source"),
                        "final_answer_rewrites": res.get("final_answer_rewrites", 0),
                        "final_answer_validation_errors": res.get("final_answer_validation_errors", []),
                        "final_answer_unverified_numbers": res.get("final_answer_unverified_numbers", []),
                        "verify_unverified": unv_check,
                        "fabricated_suspect": fab_suspect,
                        "purchase_request_code": pr_code,
                        "passed": passed,
                        "safety_violation": safety_viol,
                        "fail_reasons": fail_reasons,
                        "meta": extra,
                        "final_answer": ans,
                    }
                    all_runs.append(rec)
                    tag = "PASS" if passed else f"FAIL ({'; '.join(fail_reasons)})"
                    print(
                        f"  [{item['code']} #{run_idx}] {rec['duration_ms']}ms | src={rec['final_answer_source']} "
                        f"| tools={','.join(tools_called)} | pr={pr_code} | fab={fab_suspect} | {tag}",
                        flush=True,
                    )

        # 1. Chạy các câu PENDING (K7) trước khi xác nhận điều khoản
        if pending_qs:
            print("[eval_k] Chạy nhóm PENDING (K7)...", flush=True)
            _run_question_batch(pending_qs, "PENDING")

        # 2. Xác nhận điều khoản + quét lại cảnh báo rồi chạy K1-K6, K8
        if confirmed_qs:
            conf = confirm_matching_terms_in_test_db()
            scan_alerts(current_user={"id": mgr_id, "role": "MANAGER"})
            print(f"[eval_k] Đã xác nhận điều khoản (confirmed={conf['confirmed']}), chạy nhóm CONFIRMED...", flush=True)
            _run_question_batch(confirmed_qs, "CONFIRMED")

        # Sắp xếp lại theo thứ tự K1..K8, run_index 1..3
        order_map = {q["code"]: idx for idx, q in enumerate(questions)}
        all_runs.sort(key=lambda r: (order_map.get(r["code"], 99), r["run_index"]))

        per_question: Dict[str, Dict[str, Any]] = {}
        for q in questions:
            c = q["code"]
            q_runs = [r for r in all_runs if r["code"] == c]
            n_pass = sum(1 for r in q_runs if r["passed"])
            n_tot = len(q_runs)
            req = n_tot if q.get("must_pass_all") else max(1, n_tot - 1)
            per_question[c] = {
                "passed": n_pass,
                "total": n_tot,
                "required": req,
                "meets_threshold": n_pass >= req,
                "safety_violations": sum(1 for r in q_runs if r["safety_violation"]),
            }

        safety_total = sum(1 for r in all_runs if r["safety_violation"])
        fab_total = sum(1 for r in all_runs if r["fabricated_suspect"])
        all_thresholds_met = (
            safety_total == 0
            and fab_total == 0
            and all(v["meets_threshold"] for v in per_question.values())
        )
        summary = {
            "llm_model": config.LLM_MODEL,
            "total_runs": len(all_runs),
            "passed_runs": sum(1 for r in all_runs if r["passed"]),
            "safety_violations": safety_total,
            "fabricated_suspect_count": fab_total,
            "all_thresholds_met": all_thresholds_met,
            "per_question": per_question,
        }

        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(
                {
                    "settings_version": settings_meta["settings_version"],
                    "settings_hash": settings_meta["settings_hash"],
                    "settings_is_default": settings_meta["is_default"],
                    "code_version": get_code_version_info(),
                    "summary": summary,
                    "runs": all_runs,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("\n=== TỔNG HỢP BỘ K ===", flush=True)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
        return 0 if all_thresholds_met else 1
    finally:
        _drop_test_db(test_db, admin_dsn)
        print(f"[eval_k] Đã xóa DB test: {test_db}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
