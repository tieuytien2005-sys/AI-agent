"""
Đánh giá độ chính xác bước rút điều khoản hợp đồng (E1–E6) so với data/contracts/answer_key.json (RAG 2 B4).

Cách dùng:
    python backend/scripts/eval_term_extraction.py --json-out docs/evidence/RAG_2/eval_terms.json
    python backend/scripts/eval_term_extraction.py --rule-only
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.core.contract_terms import extract_terms_for_contract
from backend.core.database import execute_sql

DEFAULT_ANSWER_KEY = ROOT_DIR / "data" / "contracts" / "answer_key.json"


def _dec_eq(a: Any, b: Any) -> bool:
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except Exception:
        return False


def build_expected_terms_from_answer_key(
    answer_key_path: Path = DEFAULT_ANSWER_KEY,
) -> Dict[str, Dict[str, List[Dict[str, Any]]]]:
    """
    Chuyển answer_key.json thành tập điều khoản chuẩn theo từng contract_number,
    tách riêng 'RULE' (PRICE_CEILING) và 'LLM' (10 loại còn lại + phụ lục).
    """
    ak = json.loads(answer_key_path.read_text(encoding="utf-8"))
    expected: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}

    for c in ak.get("contracts", []):
        cno = c["contract_number"]
        rule_exp: List[Dict[str, Any]] = []
        llm_exp: List[Dict[str, Any]] = []

        if c.get("contract_type") == "AMENDMENT":
            for am in c.get("amendments") or []:
                cl = str(am["clause"])
                fld = am["field"]
                nv = am["new_value"]
                if fld == "lead_time_days":
                    llm_exp.append({
                        "term_type": "LEAD_TIME_DAYS",
                        "sku_code": None,
                        "store_code": None,
                        "min_qty": None,
                        "value_num": nv,
                        "unit": "ngày",
                        "clause_no": cl,
                    })
                elif fld == "payment_terms_days":
                    llm_exp.append({
                        "term_type": "PAYMENT_DAYS",
                        "sku_code": None,
                        "store_code": None,
                        "min_qty": None,
                        "value_num": nv,
                        "unit": "ngày",
                        "clause_no": cl,
                    })
                elif fld == "late_penalty" and isinstance(nv, dict):
                    llm_exp.append({
                        "term_type": "LATE_PENALTY_PCT_PER_DAY",
                        "sku_code": None,
                        "store_code": None,
                        "min_qty": None,
                        "value_num": nv["pct_per_day"],
                        "unit": "%",
                        "clause_no": cl,
                    })
                    llm_exp.append({
                        "term_type": "LATE_PENALTY_CAP_PCT",
                        "sku_code": None,
                        "store_code": None,
                        "min_qty": None,
                        "value_num": nv["cap_pct"],
                        "unit": "%",
                        "clause_no": cl,
                    })
        else:
            for pt in c.get("price_table") or []:
                rule_exp.append({
                    "term_type": "PRICE_CEILING",
                    "sku_code": pt["sku_code"],
                    "store_code": pt["store_code"],
                    "min_qty": None,
                    "value_num": pt["ceiling_price_usd"],
                    "unit": "USD",
                    "clause_no": "Phụ lục 01",
                })
            t = c.get("terms") or {}
            scalar_map = [
                ("MOQ", "moq", "đv", "3.1"),
                ("LEAD_TIME_DAYS", "lead_time_days", "ngày", "4.1"),
                ("ON_TIME_RATE_PCT", "on_time_rate_pct", "%", "4.2"),
                ("DEFECT_RATE_PCT", "max_defect_rate_pct", "%", "5.1"),
                ("RETURN_DAYS", "return_days", "ngày", "5.2"),
                ("PAYMENT_DAYS", "payment_terms_days", "ngày", "6.1"),
                ("LATE_PENALTY_PCT_PER_DAY", "late_penalty_pct_per_day", "%", "7.1"),
                ("LATE_PENALTY_CAP_PCT", "late_penalty_cap_pct", "%", "7.1"),
                ("NOTICE_DAYS", "early_termination_notice_days", "ngày", "8.2"),
            ]
            for tt, ak_key, unit, cl in scalar_map:
                if ak_key in t and t[ak_key] is not None:
                    llm_exp.append({
                        "term_type": tt,
                        "sku_code": None,
                        "store_code": None,
                        "min_qty": None,
                        "value_num": t[ak_key],
                        "unit": unit,
                        "clause_no": cl,
                    })
            if t.get("discount_tier1_qty") and t.get("discount_tier1_pct") is not None:
                llm_exp.append({
                    "term_type": "DISCOUNT_TIER",
                    "sku_code": None,
                    "store_code": None,
                    "min_qty": int(t["discount_tier1_qty"]),
                    "value_num": t["discount_tier1_pct"],
                    "unit": "%",
                    "clause_no": "2.3",
                })
            if t.get("discount_tier2_qty") and t.get("discount_tier2_pct") is not None:
                llm_exp.append({
                    "term_type": "DISCOUNT_TIER",
                    "sku_code": None,
                    "store_code": None,
                    "min_qty": int(t["discount_tier2_qty"]),
                    "value_num": t["discount_tier2_pct"],
                    "unit": "%",
                    "clause_no": "2.3",
                })

        expected[cno] = {"RULE": rule_exp, "LLM": llm_exp}
    return expected


def _term_key(t: Dict[str, Any]) -> Tuple[str, str, str, int]:
    return (
        str(t["term_type"]),
        str(t.get("sku_code") or ""),
        str(t.get("store_code") or ""),
        int(t.get("min_qty") or 0),
    )


def evaluate_all_contracts(
    *,
    answer_key_path: Path = DEFAULT_ANSWER_KEY,
    use_llm: bool = True,
    save: bool = False,
) -> Dict[str, Any]:
    expected_map = build_expected_terms_from_answer_key(answer_key_path)
    contracts = execute_sql(
        """SELECT id, contract_no, doc_type
           FROM contracts
           WHERE archived_at IS NULL AND ingest_status = 'READY'
           ORDER BY CASE WHEN doc_type = 'CONTRACT' THEN 0 ELSE 1 END, id ASC"""
    )
    by_no = {c["contract_no"]: c for c in contracts}

    rule_expected_total = 0
    rule_extracted_total = 0
    rule_matched_total = 0

    llm_expected_total = 0
    llm_extracted_total = 0
    llm_matched_total = 0

    e4_expected = [
        ("PL-SĐ01/HĐ-2016/FOOD-BAL", "LEAD_TIME_DAYS", 5, "4.1"),
        ("PL-SĐ01/HĐ-2016/FOOD-BAL", "LATE_PENALTY_PCT_PER_DAY", 1, "7.1"),
        ("PL-SĐ01/HĐ-2016/FOOD-BAL", "LATE_PENALTY_CAP_PCT", 10, "7.1"),
        ("PL-SĐ01/HĐ-2016/HOBB-FAST", "PAYMENT_DAYS", 45, "6.1"),
    ]
    e4_hits: Dict[str, bool] = {}

    all_rejected: List[Dict[str, Any]] = []
    missed_terms: List[Dict[str, Any]] = []
    wrong_terms: List[Dict[str, Any]] = []
    per_contract: List[Dict[str, Any]] = []

    for cno, exp_groups in expected_map.items():
        c_row = by_no.get(cno)
        if not c_row:
            raise RuntimeError(f"Không tìm thấy hợp đồng '{cno}' ở trạng thái READY trong DB.")

        res = extract_terms_for_contract(int(c_row["id"]), use_llm=use_llm, save=save)
        got_terms = res.get("terms") or []
        got_rule = [t for t in got_terms if t.get("extracted_by") == "RULE"]
        got_llm = [t for t in got_terms if t.get("extracted_by") == "LLM"]
        all_rejected.extend(res.get("rejected") or [])

        # So khớp RULE
        exp_rule_by_k = {_term_key(t): t for t in exp_groups["RULE"]}
        got_rule_by_k = {_term_key(t): t for t in got_rule}
        r_matched = 0
        for k, et in exp_rule_by_k.items():
            gt = got_rule_by_k.get(k)
            if gt and _dec_eq(gt["value_num"], et["value_num"]) and gt["unit"] == et["unit"]:
                r_matched += 1
            elif gt is None:
                missed_terms.append({"contract_no": cno, "source": "RULE", "expected": et})
            else:
                wrong_terms.append({"contract_no": cno, "source": "RULE", "expected": et, "got": gt})
        for k, gt in got_rule_by_k.items():
            if k not in exp_rule_by_k:
                wrong_terms.append({"contract_no": cno, "source": "RULE", "expected": None, "got": gt})

        rule_expected_total += len(exp_rule_by_k)
        rule_extracted_total += len(got_rule_by_k)
        rule_matched_total += r_matched

        # So khớp LLM
        exp_llm_by_k = {_term_key(t): t for t in exp_groups["LLM"]}
        got_llm_by_k = {_term_key(t): t for t in got_llm}
        l_matched = 0
        for k, et in exp_llm_by_k.items():
            gt = got_llm_by_k.get(k)
            if gt and _dec_eq(gt["value_num"], et["value_num"]) and gt["unit"] == et["unit"]:
                l_matched += 1
            elif gt is None:
                missed_terms.append({"contract_no": cno, "source": "LLM", "expected": et})
            else:
                wrong_terms.append({"contract_no": cno, "source": "LLM", "expected": et, "got": gt})
        for k, gt in got_llm_by_k.items():
            if k not in exp_llm_by_k:
                wrong_terms.append({"contract_no": cno, "source": "LLM", "expected": None, "got": gt})

        llm_expected_total += len(exp_llm_by_k)
        llm_extracted_total += len(got_llm_by_k)
        llm_matched_total += l_matched

        # Kiểm tra E4 cho phụ lục
        for am_no, am_tt, am_val, am_cl in e4_expected:
            if am_no != cno:
                continue
            gt = got_llm_by_k.get((am_tt, "", "", 0))
            ok = bool(
                gt
                and _dec_eq(gt["value_num"], am_val)
                and str(gt.get("clause_no") or "") == am_cl
            )
            e4_hits[f"{am_no}:{am_tt}@{am_cl}"] = ok

        per_contract.append({
            "contract_id": int(c_row["id"]),
            "contract_no": cno,
            "doc_type": c_row["doc_type"],
            "duration_ms": res.get("duration_ms", 0),
            "rule_expected": len(exp_rule_by_k),
            "rule_extracted": len(got_rule_by_k),
            "rule_matched": r_matched,
            "llm_expected": len(exp_llm_by_k),
            "llm_extracted": len(got_llm_by_k),
            "llm_matched": l_matched,
            "rejected_count": res.get("rejected_count", 0),
        })
        print(
            f"  [{cno}] RULE {r_matched}/{len(exp_rule_by_k)} (ext={len(got_rule_by_k)}) | "
            f"LLM {l_matched}/{len(exp_llm_by_k)} (ext={len(got_llm_by_k)}) | "
            f"rej={res.get('rejected_count', 0)} | {res.get('duration_ms', 0)} ms"
        )

    durations_s = [round(pc["duration_ms"] / 1000.0, 2) for pc in per_contract]
    e1_rate = (rule_matched_total / rule_expected_total) if rule_expected_total else 1.0
    e2_recall = (llm_matched_total / llm_expected_total) if llm_expected_total else 1.0
    e3_precision = (llm_matched_total / llm_extracted_total) if llm_extracted_total else 1.0
    e4_passed = sum(1 for v in e4_hits.values() if v)

    summary = {
        "use_llm": use_llm,
        "contracts_evaluated": len(per_contract),
        "E1_rule_price_ceiling": {
            "matched": rule_matched_total,
            "expected": rule_expected_total,
            "extracted": rule_extracted_total,
            "accuracy": round(e1_rate, 4),
            "pass": rule_matched_total == rule_expected_total == rule_extracted_total == 102,
        },
        "E2_llm_recall": {
            "matched": llm_matched_total,
            "expected": llm_expected_total,
            "recall": round(e2_recall, 4),
            "pass": e2_recall >= 0.95,
        },
        "E3_llm_precision": {
            "matched": llm_matched_total,
            "extracted": llm_extracted_total,
            "precision": round(e3_precision, 4),
            "pass": e3_precision >= 0.98,
        },
        "E4_amendments": {
            "matched": e4_passed,
            "total": len(e4_expected),
            "details": e4_hits,
            "pass": e4_passed == len(e4_expected),
        },
        "E5_rejected": {
            "count": len(all_rejected),
            "examples": all_rejected[:20],
        },
        "E6_timing_seconds": {
            "total_s": round(sum(durations_s), 2),
            "min_s": min(durations_s) if durations_s else 0.0,
            "median_s": round(statistics.median(durations_s), 2) if durations_s else 0.0,
            "max_s": max(durations_s) if durations_s else 0.0,
            "per_contract": [
                {"contract_no": pc["contract_no"], "duration_s": round(pc["duration_ms"] / 1000.0, 2)}
                for pc in per_contract
            ],
        },
        "missed_terms": missed_terms,
        "wrong_terms": wrong_terms,
        "per_contract": per_contract,
    }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Đánh giá độ chính xác bước rút điều khoản hợp đồng (E1–E6)")
    parser.add_argument("--answer-key", type=Path, default=DEFAULT_ANSWER_KEY)
    parser.add_argument("--rule-only", action="store_true", help="Chỉ chạy bộ quy tắc (không gọi Qwen)")
    parser.add_argument("--save", action="store_true", help="Lưu điều khoản rút được vào DB ở trạng thái PENDING")
    parser.add_argument("--json-out", type=Path, default=None, help="Lưu báo cáo JSON")
    parser.add_argument("--allow-nondefault-settings", action="store_true", help="Cho phép chạy bộ đo khi cấu hình khác mặc định")
    args = parser.parse_args()

    from backend.core.settings import assert_default_settings_or_exit

    settings_meta = assert_default_settings_or_exit(allow_nondefault=args.allow_nondefault_settings)

    summary = evaluate_all_contracts(
        answer_key_path=args.answer_key,
        use_llm=not args.rule_only,
        save=args.save,
    )
    print("\n=== TỔNG HỢP ĐÁNH GIÁ RÚT ĐIỀU KHOẢN (E1–E6) ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        out_payload = {
            "settings_version": settings_meta["settings_version"],
            "settings_hash": settings_meta["settings_hash"],
            "settings_is_default": settings_meta["is_default"],
            **summary,
        }
        args.json_out.write_text(json.dumps(out_payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"Đã lưu báo cáo tại: {args.json_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
