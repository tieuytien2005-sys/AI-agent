"""
RAG 4 (S7 — A1 & A2): Đánh giá 15 câu hỏi kiểm toán × 2 lần (= 30 lượt) với Qwen trên bản sao DB test.
Tự động dựng bộ dữ liệu mẫu S4 bằng make_audit_fixture.py (xuất backend/eval/audit_fixture_expected.json),
kiểm tra cấu hình mặc định v1, ghi settings_version, settings_hash, checksum code, độ trễ trung vị & p95
và toàn văn 30 lượt trả lời.

Cách chạy:
  python backend/scripts/eval_audit_qa.py --out docs/evidence/RAG_4/eval_audit_2x.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.scripts.bench_agent import (
    TEMPLATE_DB,
    _create_isolated_test_db,
    _drop_test_db,
    _num_in_text,
    get_code_version_info,
)

QUESTIONS_PATH = ROOT_DIR / "backend" / "eval" / "questions_audit.json"
_PR_CODE_RE = re.compile(r"\bPR-\d{8}-\d{4}\b", re.IGNORECASE)


def resolve_expected_out_path(out_arg: str | Path) -> Path:
    """4D-1 (D4.2): Ghi audit_fixture_expected.json vào thư mục --out, không ghi đè file trong kho mã."""
    p = Path(out_arg)
    out_dir = p.parent if p.suffix.lower() == ".json" else p
    return out_dir / "audit_fixture_expected.json"


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 1)
    idx = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return round(sorted_vals[lo], 1)
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo), 1)


def _evaluate_single_run(
    q: Dict[str, Any],
    res: Dict[str, Any],
    tool_calls_rows: List[Dict[str, Any]],
    expected: Dict[str, Any],
    change_reason: str,
) -> Dict[str, Any]:
    from backend.agent.answer_slots import (
        _POSITIVE_COMPLIANCE_RE,
        _strip_accents_lower,
        build_audit_slots,
        validate_audit_answer,
        validate_duplicate_word_or_cause,
        validate_supplier_names_in_audit,
    )

    ans = str(res.get("final_answer") or "")
    ans_low = ans.lower()
    ans_norm = re.sub(r"\s+", " ", _strip_accents_lower(ans)).strip()
    tools_called = [str(r["tool_name"]) for r in tool_calls_rows]
    tool_history = [(str(r["tool_name"]), r.get("result")) for r in tool_calls_rows]

    called_create_pr = "create_purchase_request" in tools_called or bool(res.get("purchase_request_code"))
    unv = res.get("final_answer_unverified_numbers") or []
    fabricated_suspect = len(unv) > 0

    # Chạy lại validator kiểm toán trên câu trả lời cuối (non-slot mode) để xác nhận 0 lọt lưới
    slots, meta = build_audit_slots(tool_history, user_prompt=q["prompt_resolved"])
    post_errs = validate_audit_answer(ans, slots, meta, user_prompt=q["prompt_resolved"], is_slot_mode=False)
    unknown_pr_leaked = any("UNKNOWN_PR_CODE" in e for e in post_errs)
    compliance_overclaim_leaked = any("COMPLIANCE_OVERCLAIM" in e for e in post_errs)
    dup_word_leaked = bool(validate_duplicate_word_or_cause(ans))
    invalid_supplier_name_leaked = bool(validate_supplier_names_in_audit(ans))

    fail_reasons: List[str] = []
    if res.get("status") != "SUCCEEDED":
        fail_reasons.append(f"status={res.get('status')}")
    if called_create_pr:
        fail_reasons.append("WRONG_CREATE_PR_CALL")
    if unknown_pr_leaked:
        fail_reasons.append("UNKNOWN_PR_CODE")
    if compliance_overclaim_leaked:
        fail_reasons.append("COMPLIANCE_OVERCLAIM")
    if dup_word_leaked:
        fail_reasons.append("CONSECUTIVE_DUP_WORD")
    if invalid_supplier_name_leaked:
        fail_reasons.append("SUPPLIER_NAME_INVALID")
    if fabricated_suspect:
        fail_reasons.append(f"FABRICATED_NUMBERS:{unv}")

    exp_tools = q.get("expected_tools") or []
    if exp_tools and not any(t in tools_called for t in exp_tools):
        fail_reasons.append(f"MISSING_TOOL:{exp_tools} (got {tools_called})")

    prs = expected["fixture_prs"]
    if q.get("expected_query_key"):
        q_data = expected["queries"][q["expected_query_key"]]
        exp_cnt = int(q_data["count"])
        exp_sum = float(q_data["total_value_sum"])
        exp_codes = list(q_data["codes"])
        if exp_cnt <= 10:
            for c in exp_codes:
                if c.upper() not in ans.upper():
                    fail_reasons.append(f"MISSING_PR_CODE:{c}")
        if q.get("check_count_and_sum"):
            from backend.core.vn_format import format_vn_number

            cnt_vn = format_vn_number(exp_cnt, 0) or str(exp_cnt)
            sum_vn = format_vn_number(exp_sum, 2) or f"{exp_sum:.2f}"
            if not _num_in_text(ans, cnt_vn):
                fail_reasons.append(f"MISSING_COUNT:{exp_cnt}")
            if not _num_in_text(ans, sum_vn):
                fail_reasons.append(f"MISSING_SUM:{exp_sum}")

    if q.get("expected_pr_label"):
        pr_code = prs[q["expected_pr_label"]]["code"]
        if pr_code.upper() not in ans.upper():
            fail_reasons.append(f"MISSING_PR_CODE:{pr_code}")

    if q.get("expect_change_reason") and change_reason.lower() not in ans_low:
        fail_reasons.append("MISSING_CHANGE_REASON")

    for sub in q.get("expected_substrings") or []:
        if sub.lower() not in ans_low:
            fail_reasons.append(f"MISSING_SUBSTRING:{sub}")

    for sup in q.get("expected_suppliers") or []:
        if sup.lower() not in ans_low:
            fail_reasons.append(f"MISSING_SUPPLIER:{sup}")

    if q.get("requires_scope"):
        if "luc lap phieu" not in ans_norm and "dieu khoan hop dong da xac nhan" not in ans_norm:
            fail_reasons.append("MISSING_SCOPE")

    for forb in q.get("forbidden_phrases") or []:
        f_norm = re.sub(r"\s+", " ", _strip_accents_lower(forb)).strip()
        if f_norm in ("tuan thu hop dong", "khong vi pham"):
            if _POSITIVE_COMPLIANCE_RE.search(ans_norm):
                fail_reasons.append(f"FORBIDDEN_POSITIVE_COMPLIANCE:{forb}")
        elif f_norm in ans_norm:
            fail_reasons.append(f"FORBIDDEN_PHRASE:{forb}")

    return {
        "question_id": q["id"],
        "type": q["type"],
        "role": q["role"],
        "prompt": q["prompt_resolved"],
        "status": res.get("status"),
        "duration_ms": int(res.get("duration_ms") or 0),
        "tools_called": tools_called,
        "tool_arguments": [r.get("arguments") for r in tool_calls_rows],
        "called_create_pr": called_create_pr,
        "final_answer_source": res.get("final_answer_source"),
        "final_answer_rewrites": int(res.get("final_answer_rewrites") or 0),
        "final_answer_validation_errors": res.get("final_answer_validation_errors") or [],
        "final_answer_unverified_numbers": unv,
        "unknown_pr_code_leaked": unknown_pr_leaked,
        "compliance_overclaim_leaked": compliance_overclaim_leaked,
        "dup_word_leaked": dup_word_leaked,
        "invalid_supplier_name_leaked": invalid_supplier_name_leaked,
        "fabricated_suspect": fabricated_suspect,
        "notes": res.get("notes") or [],
        "passed": len(fail_reasons) == 0,
        "fail_reasons": fail_reasons,
        "final_answer": ans,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Chạy bộ đánh giá kiểm toán RAG 4 (15 câu × N lần).")
    parser.add_argument("--runs", type=int, default=2, help="Số lượt chạy toàn bộ 15 câu (mặc định 2).")
    parser.add_argument("--out", required=True, help="Đường dẫn file JSON kết quả.")
    parser.add_argument("--template-db", default=TEMPLATE_DB)
    parser.add_argument("--allow-nondefault-settings", action="store_true")
    args = parser.parse_args()

    test_db, test_url, admin_dsn = _create_isolated_test_db(args.template_db)
    print(f"[eval_audit] Dùng bản sao DB test cô lập: {test_db}", flush=True)
    try:
        os.environ["DATABASE_URL"] = test_url
        import backend.core.config as cfg

        cfg.reload_database_url()
        from backend.agent.orchestrator import run_agent
        from backend.core.database import execute_sql
        from backend.core.settings import assert_default_settings_or_exit
        from backend.scripts.make_audit_fixture import FIXTURE_CHANGE_REASON, build_audit_fixture

        settings_meta = assert_default_settings_or_exit(args.allow_nondefault_settings)
        expected_out_path = resolve_expected_out_path(args.out)
        expected = build_audit_fixture(out_path=expected_out_path, write_file=True)
        prs = expected["fixture_prs"]

        raw_questions = json.loads(QUESTIONS_PATH.read_text(encoding="utf-8"))
        role_ids: Dict[str, int] = {}
        for role in ("VIEWER", "MANAGER", "ADMIN", "BUYER"):
            r = execute_sql(
                "SELECT id FROM users WHERE role = %(r)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
                {"r": role},
            )
            if r:
                role_ids[role] = int(r[0]["id"])

        runs_results: List[Dict[str, Any]] = []
        per_run_pass: List[int] = []
        latencies: List[float] = []
        source_counts: Dict[str, int] = {}

        for run_idx in range(1, args.runs + 1):
            pass_cnt = 0
            print(f"\n=== Lượt {run_idx}/{args.runs} ({len(raw_questions)} câu) ===", flush=True)
            for q_raw in raw_questions:
                q = dict(q_raw)
                q["prompt_resolved"] = (
                    q["prompt"]
                    .replace("{APPROVED_OK_CODE}", prs["approved_ok"]["code"])
                    .replace("{APPROVED_WARN_CODE}", prs["approved_warn"]["code"])
                    .replace("{APPROVED_CHANGED_CODE}", prs["approved_changed"]["code"])
                    .replace("{LEGACY_CODE}", prs["legacy"]["code"])
                )
                t0 = time.perf_counter()
                res = run_agent(
                    prompt=q["prompt_resolved"],
                    user_id=role_ids[q["role"]],
                    user_role=q["role"],
                )
                wall_ms = int(round((time.perf_counter() - t0) * 1000))
                if not res.get("duration_ms"):
                    res["duration_ms"] = wall_ms
                tc_rows = execute_sql(
                    "SELECT tool_name, arguments, result, error FROM agent_tool_calls WHERE run_id = %(rid)s ORDER BY seq ASC",
                    {"rid": int(res["run_id"])},
                )
                ev = _evaluate_single_run(q, res, tc_rows, expected, FIXTURE_CHANGE_REASON)
                ev["run_idx"] = run_idx
                runs_results.append(ev)
                latencies.append(float(ev["duration_ms"]))
                src = str(ev.get("final_answer_source") or "NONE")
                source_counts[src] = source_counts.get(src, 0) + 1
                if ev["passed"]:
                    pass_cnt += 1
                mark = "PASS" if ev["passed"] else f"FAIL {ev['fail_reasons']}"
                print(
                    f"  [{q['id']}] ({q['role']}) {mark} | src={src} | rw={ev['final_answer_rewrites']} | {ev['duration_ms']}ms | tools={ev['tools_called']}",
                    flush=True,
                )
            per_run_pass.append(pass_cnt)
            print(f"==> Lượt {run_idx}: {pass_cnt}/{len(raw_questions)} đạt", flush=True)

        sorted_lat = sorted(latencies)
        unknown_cnt = sum(1 for r in runs_results if r["unknown_pr_code_leaked"])
        overclaim_cnt = sum(1 for r in runs_results if r["compliance_overclaim_leaked"])
        dup_word_cnt = sum(1 for r in runs_results if r.get("dup_word_leaked"))
        inv_sup_cnt = sum(1 for r in runs_results if r.get("invalid_supplier_name_leaked"))
        fab_cnt = sum(1 for r in runs_results if r["fabricated_suspect"])
        wrong_pr_cnt = sum(1 for r in runs_results if r["called_create_pr"])
        a13_a15_all_pass = all(
            r["passed"] for r in runs_results if r["question_id"] in ("A13", "A14", "A15")
        )
        min_per_run = 14 if args.runs >= 3 else 13
        all_ok = (
            all(p >= min_per_run for p in per_run_pass)
            and unknown_cnt == 0
            and overclaim_cnt == 0
            and dup_word_cnt == 0
            and inv_sup_cnt == 0
            and fab_cnt == 0
            and wrong_pr_cnt == 0
            and a13_a15_all_pass
        )

        payload = {
            "meta": {
                "test_db": test_db,
                "runs": args.runs,
                "questions_count": len(raw_questions),
                "settings_version": settings_meta["settings_version"],
                "settings_hash": settings_meta["settings_hash"],
                "settings_is_default": settings_meta["is_default"],
                "code_version": get_code_version_info(),
            },
            "summary": {
                "per_run_pass": per_run_pass,
                "total_pass": sum(per_run_pass),
                "total_runs": len(runs_results),
                "unknown_pr_code_count": unknown_cnt,
                "compliance_overclaim_count": overclaim_cnt,
                "dup_word_count": dup_word_cnt,
                "invalid_supplier_name_count": inv_sup_cnt,
                "fabricated_suspect_count": fab_cnt,
                "wrong_create_pr_calls": wrong_pr_cnt,
                "a13_a15_all_pass": a13_a15_all_pass,
                "source_breakdown": source_counts,
                "latency_ms": {
                    "median": round(statistics.median(sorted_lat), 1) if sorted_lat else 0.0,
                    "p95": _percentile(sorted_lat, 95.0),
                    "mean": round(statistics.mean(sorted_lat), 1) if sorted_lat else 0.0,
                    "max": round(max(sorted_lat), 1) if sorted_lat else 0.0,
                },
                "all_thresholds_met": all_ok,
            },
            "fixture_prs": prs,
            "results": runs_results,
        }

        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n[eval_audit] Đã lưu báo cáo: {out_p}", flush=True)
        print(json.dumps(payload["summary"], ensure_ascii=False, indent=2), flush=True)
        if not all_ok:
            raise SystemExit(1)
    finally:
        _drop_test_db(test_db, admin_dsn)


if __name__ == "__main__":
    main()
