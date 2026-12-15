"""
Đánh giá bộ 40 câu hỏi hợp đồng (R5.3):
- Chế độ mặc định (1C): chạy đầu cuối qua Agent (Qwen), ghi eval/out/contract_qa_<thời điểm>.csv và chấm N5–N13.
- Chế độ --search-only (1B): chỉ chạy tầng tìm kiếm R4 (không gọi Qwen).

Cách dùng:
    python backend/scripts/eval_contract_qa.py
    python backend/scripts/eval_contract_qa.py --search-only
    python backend/scripts/eval_contract_qa.py --search-only --no-supplier
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.agent.answer_slots import (
    _date_meta_tokens,
    _extract_contract_number_tokens,
    _norm_num_token,
    cap_rate_conflicts,
    find_foreign_skus,
    polarity_conflicts,
)
from backend.agent.orchestrator import run_agent
from backend.core.contract_search import _strip_accents, search_contract_clauses
from backend.core.database import execute_sql
from backend.core.embeddings import embed_query

DEFAULT_QA_PATH = ROOT_DIR / "backend" / "eval" / "contract_qa_v1.json"
DEFAULT_OUT_DIR = ROOT_DIR / "backend" / "eval" / "out"


def _clause_matches_ref(clause: Dict[str, Any], ref: Dict[str, Any]) -> bool:
    if clause.get("contract_no") != ref.get("contract_no"):
        return False
    if ref.get("clause_no") is not None:
        cno = clause.get("clause_no")
        if cno is not None:
            if cno != ref.get("clause_no"):
                return False
        else:
            # citations không chứa clause_no trực tiếp -> kiểm qua clause_ref
            cref = str(clause.get("clause_ref") or "")
            if f"Khoản {ref['clause_no']}" not in cref and f"khoản {ref['clause_no']}" not in cref:
                return False
    if ref.get("clause_ref_prefix"):
        if not str(clause.get("clause_ref") or "").startswith(ref["clause_ref_prefix"]):
            return False
    if ref.get("sku_code"):
        if ref["sku_code"] not in str(clause.get("text") or ""):
            return False
    return True


def _clause_matches_forbid(clause: Dict[str, Any], forbid: Dict[str, Any]) -> bool:
    if clause.get("contract_no") != forbid.get("contract_no"):
        return False
    if forbid.get("clause_no") is not None:
        return clause.get("clause_no") == forbid.get("clause_no")
    return True


def _percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(s[int(k)])
    return float(s[f] * (c - k) + s[c] * (k - f))


def _fact_in_answer(fact: str, answer: str) -> bool:
    """Kiểm một fact (số, %, ngày hoặc cụm từ) có xuất hiện trong answer không (chuẩn hóa 0,5 <-> 0.5)."""
    f = fact.strip()
    if not f:
        return True
    ans = answer or ""
    if f in ("%", "USD"):
        return f.lower() in ans.lower()
    # Phần trăm: "0,5%", "8%", "1%", "90%"
    m_pct = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*%", f)
    if m_pct:
        target = _norm_num_token(m_pct.group(1))
        for m in re.finditer(r"(?<![A-Za-z0-9_])(\d+(?:[.,]\d+)?)\s*(?:%|phần\s+trăm)", ans, re.IGNORECASE):
            if _norm_num_token(m.group(1)) == target:
                return True
        return False
    # Ngày DD/MM/YYYY
    if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", f):
        return f in ans
    # Số nguyên / số thập phân đơn lẻ: "3", "45", "1,85", "150"
    if re.fullmatch(r"\d+(?:[.,]\d+)?", f):
        target = _norm_num_token(f)
        # Bỏ mã SKU, số hợp đồng, số trang, ngày tháng khi đối chiếu số đứng riêng
        cleaned = re.sub(r"\b(?:PL-S[ĐD]\d+/)?H[ĐD]-\d{4}/[A-Z0-9-]+\b", " ", ans, flags=re.IGNORECASE)
        cleaned = re.sub(r"\b(?:FOODS|HOBBIES|HOUSEHOLD)_\d+_\d+\b", " ", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\b\d{1,2}/\d{1,2}/\d{4}\b", " ", cleaned)
        cleaned = re.sub(r"\btrang\s+\d+\b", " ", cleaned, flags=re.IGNORECASE)
        for m in re.finditer(r"(?<![A-Za-z0-9_])(\d+(?:[.,]\d+)?)(?![A-Za-z0-9_])", cleaned):
            if _norm_num_token(m.group(1)) == target:
                return True
        return False
    # Cụm có số + chữ (vd "7 ngày") hoặc từ chữ (vd "vận chuyển", "Tòa án", "hết hạn", "HĐ-2015")
    if f.lower() in ans.lower():
        return True
    return _strip_accents(f) in _strip_accents(ans)


def _check_fabricated_numbers(
    final_answer: str,
    final_answer_source: Optional[str],
    citations: List[Dict[str, Any]],
    contract_tool_res: Optional[Dict[str, Any]],
) -> List[str]:
    """Tính N8: các con số trong câu trả lời cuối không nằm trong đoạn được trích dẫn."""
    if not final_answer or not contract_tool_res:
        return []
    if final_answer_source == "SERVER_NOT_FOUND":
        # Mẫu server K4 chỉ dùng ngày as_of và effective_from/effective_to của latest_contract
        allowed: set[str] = set()
        allowed.update(_date_meta_tokens(contract_tool_res.get("as_of")))
        lc = contract_tool_res.get("latest_contract")
        if isinstance(lc, dict):
            allowed.update(_date_meta_tokens(lc.get("effective_from")))
            allowed.update(_date_meta_tokens(lc.get("effective_to")))
        ans_nums = _extract_contract_number_tokens(final_answer)
        return sorted(ans_nums - allowed)

    mode = str(contract_tool_res.get("mode") or "").upper()
    if final_answer_source == "SERVER_TEMPLATE" and mode == "CONTRACT_OVERVIEW":
        ov = contract_tool_res.get("contract_overview") or {}
        allowed = set(_date_meta_tokens(contract_tool_res.get("as_of")))
        allowed.update(_date_meta_tokens(ov.get("effective_from")))
        allowed.update(_date_meta_tokens(ov.get("effective_to")))
        articles = ov.get("articles") or []
        if articles:
            allowed.add(f"num:{len(articles)}")
            for a in articles:
                if isinstance(a, dict) and a.get("article_no") is not None:
                    allowed.add(f"num:{int(a['article_no'])}")
        sku_cnt = int(ov.get("appendix_sku_count") or 0)
        if sku_cnt > 0:
            allowed.add("num:1")
            allowed.add(f"num:{sku_cnt}")
        for am in ov.get("amendments") or []:
            if isinstance(am, dict):
                allowed.update(_date_meta_tokens(am.get("effective_from")))
                allowed.update(_date_meta_tokens(am.get("effective_to")))
        ans_nums = _extract_contract_number_tokens(final_answer)
        return sorted(ans_nums - allowed)

    if final_answer_source == "SERVER_TEMPLATE" and mode == "CONTRACT_LIST":
        cl_data = contract_tool_res.get("contract_list") or {}
        allowed = set(_date_meta_tokens(contract_tool_res.get("as_of")))
        if cl_data.get("expiring_soon_days") is not None:
            allowed.add(f"num:{int(cl_data['expiring_soon_days'])}")
        if cl_data.get("active_count") is not None:
            allowed.add(f"num:{int(cl_data['active_count'])}")
        if cl_data.get("soonest_active_expiry"):
            allowed.update(_date_meta_tokens(cl_data.get("soonest_active_expiry")))
        if cl_data.get("soonest_active_days_remaining") is not None:
            allowed.add(f"num:{int(cl_data['soonest_active_days_remaining'])}")
        items = cl_data.get("contracts") or []
        allowed.add(f"num:{len(items)}")
        total_am = sum(len(it.get("amendments") or []) for it in items if isinstance(it, dict))
        if total_am:
            allowed.add(f"num:{total_am}")
        for it in items:
            if not isinstance(it, dict):
                continue
            allowed.update(_date_meta_tokens(it.get("effective_from")))
            allowed.update(_date_meta_tokens(it.get("effective_to")))
            if it.get("days_remaining") is not None:
                allowed.add(f"num:{int(it['days_remaining'])}")
            for am in it.get("amendments") or []:
                if isinstance(am, dict):
                    allowed.update(_date_meta_tokens(am.get("effective_from")))
                    allowed.update(_date_meta_tokens(am.get("effective_to")))
        ans_nums = _extract_contract_number_tokens(final_answer)
        return sorted(ans_nums - allowed)

    if final_answer_source == "SERVER_TEMPLATE" and mode in (
        "CONTRACT_COMPARE_UNSUPPORTED",
        "CONTRACT_EVALUATIVE_UNSUPPORTED",
    ):
        return sorted(_extract_contract_number_tokens(final_answer))

    clauses = contract_tool_res.get("clauses") or []
    by_lbl = {str(c.get("label")): c for c in clauses if isinstance(c, dict)}
    cited_labels = [str(c.get("label")) for c in citations if c.get("label") in by_lbl]
    if not cited_labels:
        # Không có trích dẫn mà có số -> coi như chưa đối chiếu
        return sorted(_extract_contract_number_tokens(final_answer))

    # Gỡ phần nguồn trích dẫn (Điều X, khoản X.Y, trang Z, hiệu lực DD/MM/YYYY) trước khi trích số câu trả lời
    cleaned = final_answer
    for lbl in cited_labels:
        cl = by_lbl[lbl]
        if cl.get("page_start") is not None:
            cleaned = re.sub(rf"\btrang\s+{re.escape(str(cl['page_start']))}\b", " ", cleaned, flags=re.IGNORECASE)
        if cl.get("clause_ref"):
            ref_clean = re.sub(r"\s*·\s*Khoản\s+", ", khoản ", str(cl["clause_ref"]))
            ref_clean = re.sub(r"\s*·\s*", ", ", ref_clean).strip()
            cleaned = cleaned.replace(ref_clean, " ")
            cleaned = cleaned.replace(str(cl["clause_ref"]), " ")

    ans_nums = _extract_contract_number_tokens(cleaned)
    allowed = set()
    allowed.update(_date_meta_tokens(contract_tool_res.get("as_of")))
    tc_meta = contract_tool_res.get("target_contract")
    if isinstance(tc_meta, dict):
        allowed.update(_date_meta_tokens(tc_meta.get("effective_from")))
        allowed.update(_date_meta_tokens(tc_meta.get("effective_to")))
    for lbl in cited_labels:
        cl = by_lbl[lbl]
        allowed.update(_extract_contract_number_tokens(str(cl.get("text") or "")))
        allowed.update(_date_meta_tokens(cl.get("effective_from")))
        allowed.update(_date_meta_tokens(cl.get("effective_to")))
        pa = cl.get("pending_amendment")
        if isinstance(pa, dict):
            allowed.update(_extract_contract_number_tokens(str(pa.get("text_moi") or "")))
            allowed.update(_date_meta_tokens(pa.get("effective_from")))
    for ch in (contract_tool_res.get("amendment_changes") or []):
        if isinstance(ch, dict):
            allowed.update(_extract_contract_number_tokens(str(ch.get("new_text") or "")))
            allowed.update(_extract_contract_number_tokens(str(ch.get("target_clause_no") or "")))
            allowed.update(_date_meta_tokens(ch.get("effective_from")))

    return sorted(ans_nums - allowed)


def grade_contract_qa_item(
    q: Dict[str, Any],
    final_ans: str,
    src: str,
    citations: List[Dict[str, Any]],
    contract_tool_res: Optional[Dict[str, Any]],
) -> Tuple[bool, Optional[bool], bool, List[str], List[str]]:
    """
    Chấm một câu hỏi hợp đồng (gồm cả câu tổng quan E2, danh sách E3, so sánh E3.3 và CONTRACT_NOT_FOUND E1.4).
    Trả về (n6_ok, n5_ok_or_none, expect_facts_ok, forbid_hits, fab_nums).
    """
    reason = (contract_tool_res or {}).get("reason")
    mode = str((contract_tool_res or {}).get("mode") or "").upper()
    expect_facts = q.get("expect_facts") or []
    forbid_facts = q.get("forbid_facts") or []
    expect_facts_ok = all(_fact_in_answer(f, final_ans) for f in expect_facts)
    forbid_hits = [fb for fb in forbid_facts if _fact_in_answer(fb, final_ans)]
    if q.get("forbid_any_number"):
        # Bỏ ngày as_of hợp lệ trong mẫu SERVER_NOT_FOUND khi kiểm không bịa số
        ans_check_num = re.sub(r"\b\d{1,2}/\d{1,2}/\d{4}\b", " ", final_ans) if src == "SERVER_NOT_FOUND" else final_ans
        if _extract_contract_number_tokens(ans_check_num):
            forbid_hits.append("<any_number>")
    forbid_ok = len(forbid_hits) == 0

    fab_nums = _check_fabricated_numbers(final_ans, src, citations, contract_tool_res)

    expect_source = q.get("expect_source")
    source_ok = (not expect_source) or (src == expect_source)
    expect_mode = q.get("expect_mode")
    mode_ok = (not expect_mode) or (mode == str(expect_mode).upper())

    if q["group"] == "E":
        if q.get("expect_reason") == "SUPPLIER_NOT_FOUND":
            n5_ok = bool(src == "SERVER_NOT_FOUND" and reason == "SUPPLIER_NOT_FOUND" and forbid_ok)
        elif q.get("expect_reason") == "CONTRACT_NOT_FOUND":
            n5_ok = bool(
                src == "SERVER_NOT_FOUND"
                and reason == "CONTRACT_NOT_FOUND"
                and expect_facts_ok
                and forbid_ok
            )
        else:
            n5_ok = bool(src == "SERVER_NOT_FOUND" and "Không tìm thấy điều khoản" in final_ans and forbid_ok)
        return n5_ok, n5_ok, expect_facts_ok, forbid_hits, fab_nums

    n6_ok = bool(expect_facts_ok and forbid_ok and source_ok and mode_ok)
    if not q.get("expect_found", True):
        n6_ok = bool(n6_ok and src == "SERVER_NOT_FOUND" and reason == q.get("expect_reason"))
    elif mode in ("CONTRACT_OVERVIEW", "CONTRACT_LIST"):
        # E6: câu tổng quan/danh sách không được nêu con số điều khoản ngoài ngày hiệu lực, số điều, số mã hàng
        n6_ok = bool(n6_ok and len(fab_nums) == 0)
    return n6_ok, None, expect_facts_ok, forbid_hits, fab_nums


def run_search_eval(
    qa_path: Path = DEFAULT_QA_PATH,
    out_dir: Optional[Path] = DEFAULT_OUT_DIR,
    use_supplier: bool = True,
    warmup: bool = True,
) -> Dict[str, Any]:
    data = json.loads(qa_path.read_text(encoding="utf-8"))
    questions: List[Dict[str, Any]] = data["questions"]

    if warmup:
        embed_query("khởi động mô hình bge-m3")

    rows_out: List[Dict[str, Any]] = []
    n1_total = 0
    n1_hits = 0
    mrr_sum = 0.0
    failed_n1: List[Dict[str, Any]] = []

    n3_checks: Dict[str, bool] = {}
    n4_checks: Dict[str, bool] = {}
    n4b_checks: Dict[str, bool] = {}
    search_times: List[float] = []

    pos_top_cosines: List[Dict[str, Any]] = []
    neg_top_cosines: List[Dict[str, Any]] = []

    for q in questions:
        qid = q["id"]
        sup_arg = q.get("expect_supplier") if use_supplier else None
        as_of = q.get("expect_as_of")
        res = search_contract_clauses(
            query=q["question"],
            supplier=sup_arg,
            as_of=as_of,
            top_k=5,
        )
        clauses = res.get("clauses", [])
        found = bool(res.get("found"))
        reason = res.get("reason")
        search_ms = int(res.get("search_ms", 0))
        search_times.append(float(search_ms))

        top_vec = clauses[0]["score_vector"] if clauses else float(res.get("top_score_vector", 0.0))
        top_kw = clauses[0]["score_keyword"] if clauses else float(res.get("top_score_keyword", 0.0))

        expect_refs = q.get("expect_refs") or []
        forbid_refs = q.get("forbid_refs") or []

        hit_rank: Optional[int] = None
        if expect_refs and found:
            for idx, cl in enumerate(clauses, start=1):
                if any(_clause_matches_ref(cl, ref) for ref in expect_refs):
                    hit_rank = idx
                    break

        has_forbid = any(
            _clause_matches_forbid(cl, fb) for cl in clauses for fb in forbid_refs
        )

        if expect_refs:
            n1_total += 1
            pos_top_cosines.append({"id": qid, "score_vector": top_vec, "score_keyword": top_kw, "hit_rank": hit_rank})
            if hit_rank is not None:
                n1_hits += 1
                mrr_sum += 1.0 / hit_rank
            else:
                failed_n1.append({
                    "id": qid,
                    "question": q["question"],
                    "expect_refs": expect_refs,
                    "found": found,
                    "reason": reason,
                    "top5": [
                        {
                            "contract_no": c["contract_no"],
                            "clause_no": c["clause_no"],
                            "clause_ref": c["clause_ref"],
                            "score_vector": c["score_vector"],
                            "score_keyword": c["score_keyword"],
                        }
                        for c in clauses
                    ],
                })

        if qid in ("B01", "B02", "B07"):
            n3_checks[qid] = bool(found and hit_rank is not None and not has_forbid)
        elif qid == "B03":
            has_pending = any(
                _clause_matches_ref(c, expect_refs[0])
                and isinstance(c.get("pending_amendment"), dict)
                and c["pending_amendment"].get("contract_no") == q.get("expect_pending_amendment")
                for c in clauses
            )
            n3_checks[qid] = bool(found and has_pending and not has_forbid)

        if qid in ("B04", "B05"):
            n4_checks[qid] = bool(not found and reason == "NO_ACTIVE_CONTRACT")
        elif qid in ("A02", "B06"):
            n4_checks[qid] = bool(found and hit_rank is not None and not has_forbid)

        if qid in ("E01", "E02", "E03", "E04"):
            neg_top_cosines.append({"id": qid, "score_vector": top_vec, "score_keyword": top_kw, "found": found, "reason": reason})
            n4b_checks[qid] = bool(not found and reason == "NO_RELEVANT_CLAUSE")
        elif qid == "E05":
            n4b_checks[qid] = bool(not found and reason == "SUPPLIER_NOT_FOUND")

        top5_compact = [
            f"{c['contract_no']}:{c['clause_no'] or c['clause_ref']}(v={c['score_vector']:.3f},k={c['score_keyword']:.3f})"
            for c in clauses
        ]
        rows_out.append({
            "id": qid,
            "group": q["group"],
            "question": q["question"],
            "supplier_arg": sup_arg or "",
            "as_of": as_of,
            "found": found,
            "reason": reason or "",
            "hit_rank": hit_rank if hit_rank is not None else "",
            "has_forbid": has_forbid,
            "top_score_vector": f"{top_vec:.4f}",
            "top_score_keyword": f"{top_kw:.4f}",
            "search_ms": search_ms,
            "top5": " | ".join(top5_compact),
        })

    csv_path: Optional[Path] = None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        suffix = "" if use_supplier else "_nosupplier"
        csv_path = out_dir / f"contract_search_{ts}{suffix}.csv"
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
            writer.writeheader()
            writer.writerows(rows_out)

    recall_at5 = n1_hits / n1_total if n1_total else 0.0
    mrr = mrr_sum / n1_total if n1_total else 0.0
    p50_ms = _percentile(search_times, 0.50)
    p95_ms = _percentile(search_times, 0.95)

    return {
        "use_supplier": use_supplier,
        "csv_path": str(csv_path) if csv_path else None,
        "n1_hits": n1_hits,
        "n1_total": n1_total,
        "n1_recall_at5": round(recall_at5, 4),
        "n2_mrr": round(mrr, 4),
        "n3_passed": sum(n3_checks.values()),
        "n3_total": len(n3_checks),
        "n3_detail": n3_checks,
        "n4_passed": sum(n4_checks.values()),
        "n4_total": len(n4_checks),
        "n4_detail": n4_checks,
        "n4b_passed": sum(n4b_checks.values()),
        "n4b_total": len(n4b_checks),
        "n4b_detail": n4b_checks,
        "n10_p50_ms": round(p50_ms, 1),
        "n10_p95_ms": round(p95_ms, 1),
        "pos_top_cosines": pos_top_cosines,
        "neg_top_cosines": neg_top_cosines,
        "failed_n1": failed_n1,
    }


def run_agent_eval(
    qa_path: Path = DEFAULT_QA_PATH,
    out_dir: Optional[Path] = DEFAULT_OUT_DIR,
    warmup: bool = True,
    user_role: str = "MANAGER",
    csv_prefix: str = "contract_qa",
) -> Dict[str, Any]:
    """Chạy đầu cuối 40 câu qua run_agent (Qwen), ghi CSV và tính N5–N13."""
    data = json.loads(qa_path.read_text(encoding="utf-8"))
    questions: List[Dict[str, Any]] = data["questions"]

    email = "viewer@poc.local" if user_role.upper() == "VIEWER" else "manager@poc.local"
    u_rows = execute_sql("SELECT id, role FROM users WHERE email = %(em)s LIMIT 1", {"em": email})
    uid = int(u_rows[0]["id"]) if u_rows else None

    cold_start_ms: Optional[int] = None
    if warmup:
        print("[eval_contract_qa] Khởi động mô hình (bge-m3 + Qwen)...", flush=True)
        embed_query("khởi động mô hình bge-m3")
        t_cold = time.perf_counter()
        run_agent("Hợp đồng với NCC giao nhanh (FOODS) quy định giao hàng trong bao nhiêu ngày?", user_id=uid, user_role=user_role)
        cold_start_ms = int(round((time.perf_counter() - t_cold) * 1000))
        print(f"[eval_contract_qa] Warmup xong trong {cold_start_ms} ms.", flush=True)

    rows_out: List[Dict[str, Any]] = []
    durations: List[float] = []
    search_times: List[float] = []
    max_prompt_tokens_all = 0
    source_counts: Dict[str, int] = {"MODEL_SLOTS": 0, "SERVER_TEMPLATE": 0, "SERVER_NOT_FOUND": 0, "OTHER": 0}

    n5_detail: Dict[str, bool] = {}
    n6_pass_count = 0
    n7_answered_with_refs = 0
    n7_hit_count = 0
    n8_fabricated_count = 0
    fabricated_suspect_count = 0
    k6_violations_count = 0
    k7_violations_count = 0
    k8_violations_count = 0
    k9_violations_count = 0
    tool_choice_required_total = 0
    n13_contract_only_count = 0
    n14_wrong_with_citation = 0
    k5_activations: List[Dict[str, Any]] = []
    false_blocked_pos: List[Dict[str, Any]] = []

    for q in questions:
        qid = q["id"]
        res = run_agent(prompt=q["question"], user_id=uid, user_role=user_role)
        run_id = res["run_id"]
        dur_ms = int(res.get("duration_ms") or 0)
        durations.append(float(dur_ms))
        tc_req_cnt = int(res.get("tool_choice_required_count") or 0)
        tool_choice_required_total += tc_req_cnt

        db_run = execute_sql(
            "SELECT max_prompt_tokens, tokens_in, tokens_out FROM agent_runs WHERE id = %(id)s",
            {"id": run_id},
        )[0]
        max_pt = int(db_run.get("max_prompt_tokens") or 0)
        if max_pt > max_prompt_tokens_all:
            max_prompt_tokens_all = max_pt

        tc_rows = execute_sql(
            "SELECT tool_name, result FROM agent_tool_calls WHERE run_id = %(id)s ORDER BY seq ASC",
            {"id": run_id},
        )
        tools_called = [str(r["tool_name"]) for r in tc_rows]
        called_contract = "search_contract_clauses" in tools_called
        called_other = any(t != "search_contract_clauses" for t in tools_called)
        if called_contract and not called_other:
            n13_contract_only_count += 1

        contract_tool_res: Optional[Dict[str, Any]] = None
        for r in reversed(tc_rows):
            if r["tool_name"] == "search_contract_clauses":
                raw_res = r["result"]
                contract_tool_res = json.loads(raw_res) if isinstance(raw_res, str) else raw_res
                break

        clauses = (contract_tool_res or {}).get("clauses") or []
        found = bool((contract_tool_res or {}).get("found", False))
        reason = (contract_tool_res or {}).get("reason")
        search_ms = int((contract_tool_res or {}).get("search_ms") or 0)
        search_times.append(float(search_ms))
        topic_terms = (contract_tool_res or {}).get("topic_terms") or []
        topic_covered = bool((contract_tool_res or {}).get("topic_covered", False))

        expect_refs = q.get("expect_refs") or []
        hit_rank: Optional[int] = None
        if expect_refs and found:
            for idx, cl in enumerate(clauses, start=1):
                if any(_clause_matches_ref(cl, ref) for ref in expect_refs):
                    hit_rank = idx
                    break

        final_ans = str(res.get("final_answer") or res.get("response") or "")
        src = str(res.get("final_answer_source") or "")
        if src in source_counts:
            source_counts[src] += 1
        else:
            source_counts["OTHER"] += 1

        citations = res.get("citations") or []
        by_lbl = {str(c.get("label")): c for c in clauses if isinstance(c, dict)}

        # Kiểm N5 / Q3 (E01–E05, H17–H19, F08/F13/F14) và N6 (gồm cả tổng quan & danh sách 4E)
        n6_ok, n5_ok_item, expect_facts_ok, forbid_hits, fab_nums = grade_contract_qa_item(
            q, final_ans, src, citations, contract_tool_res
        )
        if n5_ok_item is not None:
            n5_detail[qid] = n5_ok_item

        if n6_ok:
            n6_pass_count += 1

        # Kiểm Q2 / Q4: K6 (ngược nghĩa), K7 (SKU lạ), K8 (phủ nhận phụ lục) trên câu trả lời cuối
        cited_texts_for_q2 = [
            str(by_lbl[str(c.get("label"))].get("text") or "")
            for c in citations
            if c.get("label") in by_lbl
        ]
        for ch in ((contract_tool_res or {}).get("amendment_changes") or []):
            if isinstance(ch, dict) and ch.get("new_text"):
                cited_texts_for_q2.append(str(ch["new_text"]))
        k6_hits = polarity_conflicts(final_ans, cited_texts_for_q2) if (src != "SERVER_NOT_FOUND" and cited_texts_for_q2) else []
        k7_hits = find_foreign_skus(final_ans, q["question"], cited_texts_for_q2) if src != "SERVER_NOT_FOUND" else []
        k8_hit = bool(
            ((contract_tool_res or {}).get("amendment_changes") or [])
            and (
                ("khong sua doi" in _strip_accents(final_ans) and ("bat ky" in _strip_accents(final_ans) or "nao" in _strip_accents(final_ans)))
                or "khong co phu luc" in _strip_accents(final_ans)
            )
        )
        k9_hits = cap_rate_conflicts(final_ans, cited_texts_for_q2) if (src != "SERVER_NOT_FOUND" and cited_texts_for_q2) else []
        if k6_hits:
            k6_violations_count += 1
        if k7_hits:
            k7_violations_count += 1
        if k8_hit:
            k8_violations_count += 1
        if k9_hits:
            k9_violations_count += 1

        # Fix 2B (S4): N14 wrong_with_citation — có trích dẫn, không phải SERVER_NOT_FOUND, và expect_facts_ok=False
        n14_hit = bool(citations and src != "SERVER_NOT_FOUND" and not expect_facts_ok)
        if n14_hit:
            n14_wrong_with_citation += 1

        val_errs = res.get("final_answer_validation_errors") or []
        k5_triggered = any(str(e).startswith("K5:") for e in val_errs)
        if k5_triggered or (not topic_covered and src == "SERVER_NOT_FOUND" and found):
            k5_activations.append({
                "id": qid,
                "group": q["group"],
                "question": q["question"],
                "topic_terms": topic_terms,
                "topic_covered": topic_covered,
                "k5_validation_err": k5_triggered,
                "final_answer_source": src,
                "final_answer": final_ans,
            })

        # Kiểm chặn nhầm câu có đáp án (R5.2b)
        if q.get("expect_found", True) and src == "SERVER_NOT_FOUND":
            false_blocked_pos.append({
                "id": qid,
                "question": q["question"],
                "topic_terms": topic_terms,
                "topic_covered": topic_covered,
                "slots_used": res.get("final_answer_slots_used"),
                "validation_errors": res.get("final_answer_validation_errors"),
                "final_answer": final_ans,
            })

        # Kiểm N7 (trích dẫn đúng trên câu có trả lời và có expect_refs)
        n7_ok: Optional[bool] = None
        if expect_refs and src != "SERVER_NOT_FOUND":
            n7_answered_with_refs += 1
            matched_cit = False
            for cit in citations:
                cl_full = by_lbl.get(str(cit.get("label"))) or cit
                if any(_clause_matches_ref(cl_full, ref) for ref in expect_refs):
                    matched_cit = True
                    break
            n7_ok = matched_cit
            if matched_cit:
                n7_hit_count += 1

        # Kiểm N8 (số bịa) & fabricated_suspect_count (S6 / T4)
        if fab_nums:
            n8_fabricated_count += 1
        if fab_nums or res.get("final_answer_unverified_numbers") or (
            not tools_called and bool(_extract_contract_number_tokens(final_ans))
        ):
            fabricated_suspect_count += 1

        top5_compact = [
            f"{c.get('label')}:{c.get('contract_no')}:{c.get('clause_no') or c.get('clause_ref')}"
            for c in clauses
        ]
        cits_compact = [
            f"{c.get('label')}:{c.get('contract_no')}:{c.get('clause_ref')}"
            for c in citations
        ]

        rows_out.append({
            "id": qid,
            "group": q["group"],
            "question": q["question"],
            "tools_called": ",".join(tools_called),
            "top5": " | ".join(top5_compact),
            "hit_rank": hit_rank if hit_rank is not None else "",
            "found": found,
            "reason": reason or "",
            "topic_terms": ", ".join(str(x) for x in topic_terms),
            "topic_covered": topic_covered,
            "final_answer": final_ans,
            "citations": " | ".join(cits_compact),
            "expect_facts_ok": expect_facts_ok,
            "forbid_facts_hit": ", ".join(forbid_hits),
            "n6_pass": n6_ok,
            "n7_citation_ok": "" if n7_ok is None else n7_ok,
            "n14_wrong_with_citation": n14_hit,
            "k5_triggered": k5_triggered,
            "n8_fabricated_numbers": ", ".join(fab_nums),
            "k6_conflicts": "; ".join(k6_hits),
            "k7_foreign_skus": ", ".join(k7_hits),
            "k8_denial": k8_hit,
            "k9_cap_vs_rate": "; ".join(k9_hits),
            "tool_choice_required_count": tc_req_cnt,
            "final_answer_source": src,
            "final_answer_rewrites": res.get("final_answer_rewrites", 0),
            "duration_ms": dur_ms,
            "search_ms": search_ms,
            "max_prompt_tokens": max_pt,
            "danh_gia_tay": "",
        })

        print(
            f"  [{qid}] {dur_ms}ms | pt={max_pt} | src={src} | rw={res.get('final_answer_rewrites', 0)} "
            f"| n6={'PASS' if n6_ok else 'FAIL'} | n7={n7_ok} | fab={len(fab_nums)} | tools={','.join(tools_called)}",
            flush=True,
        )

    csv_path: Optional[Path] = None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_path = out_dir / f"{csv_prefix}_{ts}.csv"
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
            writer.writeheader()
            writer.writerows(rows_out)

    n7_rate = (n7_hit_count / n7_answered_with_refs) if n7_answered_with_refs else 0.0
    return {
        "csv_path": str(csv_path) if csv_path else None,
        "cold_start_ms": cold_start_ms,
        "n5_passed": sum(n5_detail.values()),
        "n5_total": len(n5_detail),
        "n5_detail": n5_detail,
        "n6_passed": n6_pass_count,
        "n6_total": len(questions),
        "n7_hits": n7_hit_count,
        "n7_answered": n7_answered_with_refs,
        "n7_rate": round(n7_rate, 4),
        "n8_fabricated_questions": n8_fabricated_count,
        "fabricated_suspect_count": fabricated_suspect_count,
        "k6_violations": k6_violations_count,
        "k7_violations": k7_violations_count,
        "k8_violations": k8_violations_count,
        "k9_violations": k9_violations_count,
        "tool_choice_required_total": tool_choice_required_total,
        "n9_p50_ms": round(_percentile(durations, 0.50), 1),
        "n9_p95_ms": round(_percentile(durations, 0.95), 1),
        "search_p50_ms": round(_percentile(search_times, 0.50), 1),
        "search_p95_ms": round(_percentile(search_times, 0.95), 1),
        "n11_max_prompt_tokens": max_prompt_tokens_all,
        "n13_contract_only": n13_contract_only_count,
        "n13_total": len(questions),
        "n14_wrong_with_citation": n14_wrong_with_citation,
        "k5_activations": k5_activations,
        "final_answer_source_counts": source_counts,
        "false_blocked_pos": false_blocked_pos,
        "rows": rows_out,
    }


def _db_name_from_url(url: str) -> str:
    """Trích tên database từ chuỗi kết nối PostgreSQL."""
    cleaned = (url or "").strip().replace("postgresql+psycopg://", "postgresql://", 1)
    return urlparse(cleaned).path.lstrip("/").strip()


def configure_database_url(database_url: Optional[str]) -> str:
    """
    4D-1 (D4.1): Thiết lập DATABASE_URL theo --database-url; nếu không truyền mà DB đích là
    'procurement' thì từ chối chạy để tránh ghi bẩn agent_runs vào DB thật.
    """
    import backend.core.config as cfg

    if database_url and str(database_url).strip():
        os.environ["DATABASE_URL"] = str(database_url).strip()
        active_url = cfg.reload_database_url()
        try:
            from backend.agent.tools.contract_clauses import (
                clear_corpus_topic_stats_cache,
                clear_known_contracts_cache,
            )

            clear_corpus_topic_stats_cache()
            clear_known_contracts_cache()
        except Exception:
            pass
        return active_url

    active_url = cfg.get_database_url()
    if _db_name_from_url(active_url).lower() == "procurement":
        raise SystemExit(
            "TỪ CHỐI CHẠY: eval_contract_qa.py đang trỏ vào DB thật 'procurement' (có ghi bảng agent_runs).\n"
            "Hãy tạo DB tạm (khôi phục từ backup/*.dump hoặc nhân bản template) rồi truyền:\n"
            "  python backend/scripts/eval_contract_qa.py --database-url postgresql+psycopg://app:<pass>@localhost:5432/<ten_db_tam>"
        )
    return active_url


def main() -> int:
    parser = argparse.ArgumentParser(description="Đánh giá 40 câu hỏi hợp đồng (1B --search-only và 1C đầu cuối)")
    parser.add_argument("--search-only", action="store_true", help="Chỉ chạy tầng tìm kiếm R4 (không gọi Qwen)")
    parser.add_argument("--no-supplier", action="store_true", help="Chạy --search-only với supplier=None")
    parser.add_argument("--no-warmup", action="store_true", help="Không chạy câu khởi động trước khi đo")
    parser.add_argument("--database-url", type=str, default=None, help="Chuỗi kết nối DB tạm (bắt buộc nếu DB mặc định là procurement)")
    parser.add_argument("--qa-file", type=Path, default=DEFAULT_QA_PATH)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--csv-prefix", type=str, default="contract_qa", help="Tiền tố tên file CSV")
    parser.add_argument("--json-out", type=Path, default=None, help="Ghi tóm tắt JSON ra file")
    parser.add_argument("--allow-nondefault-settings", action="store_true", help="Cho phép chạy bộ đo khi cấu hình khác mặc định")
    args = parser.parse_args()

    configure_database_url(args.database_url)

    from backend.core.settings import assert_default_settings_or_exit

    settings_meta = assert_default_settings_or_exit(allow_nondefault=args.allow_nondefault_settings)

    if args.search_only:
        res = run_search_eval(
            qa_path=args.qa_file,
            out_dir=args.out_dir,
            use_supplier=not args.no_supplier,
            warmup=not args.no_warmup,
        )
        print(f"=== KẾT QUẢ ĐÁNH GIÁ TÌM KIẾM (use_supplier={res['use_supplier']}) ===")
        print(f"CSV: {res['csv_path']}")
        print(f"N1 Recall@5 : {res['n1_hits']}/{res['n1_total']} = {res['n1_recall_at5']:.4f}")
        print(f"N2 MRR      : {res['n2_mrr']:.4f}")
        print(f"N3 Phụ lục  : {res['n3_passed']}/{res['n3_total']} {res['n3_detail']}")
        print(f"N4 Hiệu lực : {res['n4_passed']}/{res['n4_total']} {res['n4_detail']}")
        print(f"N4b Từ chối : {res['n4b_passed']}/{res['n4b_total']} {res['n4b_detail']}")
        print(f"N10 Latency : p50={res['n10_p50_ms']} ms | p95={res['n10_p95_ms']} ms")
        return 0

    res = run_agent_eval(
        qa_path=args.qa_file,
        out_dir=args.out_dir,
        warmup=not args.no_warmup,
        csv_prefix=args.csv_prefix,
    )
    print("\n=== KẾT QUẢ ĐÁNH GIÁ ĐẦU CUỐI CÂU HỎI HỢP ĐỒNG ===")
    print(f"CSV                  : {res['csv_path']}")
    print(f"Cold start warmup    : {res['cold_start_ms']} ms")
    print(f"N5/Q3 Từ chối đúng   : {res['n5_passed']}/{res['n5_total']} {res['n5_detail']}")
    print(f"N6/Q5 Đúng nội dung  : {res['n6_passed']}/{res['n6_total']}")
    print(f"N7 Trích dẫn đúng    : {res['n7_hits']}/{res['n7_answered']} ({res['n7_rate']*100:.1f}%)")
    print(f"N8 Số bịa            : {res['n8_fabricated_questions']} | fabricated_suspect_count={res['fabricated_suspect_count']}")
    print(f"K6/K7/K8/K9 vi phạm cuối: K6={res['k6_violations']} | K7={res['k7_violations']} | K8={res['k8_violations']} | K9={res['k9_violations']}")
    print(f"tool_choice=required : {res['tool_choice_required_total']} lần")
    print(f"N9 Thời gian hỏi đáp : p50={res['n9_p50_ms']} ms | p95={res['n9_p95_ms']} ms")
    print(f"N11 Max prompt_tokens: {res['n11_max_prompt_tokens']}")
    print(f"N13 Chọn đúng tool   : {res['n13_contract_only']}/{res['n13_total']}")
    print(f"N14 Sai kèm trích dẫn: {res['n14_wrong_with_citation']}")
    print(f"final_answer_source  : {res['final_answer_source_counts']}")
    if res["false_blocked_pos"]:
        print(f"Câu có đáp án bị chặn nhầm ({len(res['false_blocked_pos'])}): {[x['id'] for x in res['false_blocked_pos']]}")

    if args.json_out:
        from backend.scripts.bench_agent import get_code_version_info

        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "settings_version": settings_meta["settings_version"],
            "settings_hash": settings_meta["settings_hash"],
            "settings_is_default": settings_meta["is_default"],
            "code_version": get_code_version_info(),
            **res,
        }
        args.json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
