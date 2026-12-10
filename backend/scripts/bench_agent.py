"""
Benchmark 35 câu hỏi Agent (30 câu G + 5 câu P) trên DB test tách biệt (A8).

Cách chạy:
  python backend/scripts/bench_agent.py --phase before --out backup/bench_before.json
  python backend/scripts/bench_agent.py --phase after  --out backup/bench_after.json
"""
import argparse
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import psycopg
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

TEST_DB_PREFIX = "procurement_test_"
TEMPLATE_DB = os.getenv("TEST_TEMPLATE_DB", "procurement_test_template")

_CODE_VERSION_FILES = (
    "backend/agent/orchestrator.py",
    "backend/agent/answer_slots.py",
    "backend/core/contract_compliance.py",
    "backend/core/lead_time.py",
)


def get_code_version_info() -> Dict[str, Any]:
    """FIX 3B2 (S5.3): Ghi commit hash và SHA-256 của 4 file lõi vào đầu mỗi JSON bằng chứng."""
    git_commit = None
    git_dirty = None
    try:
        git_commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=str(ROOT_DIR), stderr=subprocess.DEVNULL, text=True
        ).strip()
        status_out = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=str(ROOT_DIR), stderr=subprocess.DEVNULL, text=True
        ).strip()
        git_dirty = bool(status_out)
    except Exception:
        pass
    checksums: Dict[str, str] = {}
    for rel in _CODE_VERSION_FILES:
        p = ROOT_DIR / rel
        checksums[rel] = hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""
    return {
        "git_commit": git_commit,
        "git_dirty": git_dirty,
        "sha256": checksums,
    }

# (code, prompt, sku, store, expected_horizon, require_interval)
G_QUESTIONS: List[Tuple[str, str, str, str, int, bool]] = [
    ("G01", "Tuần sau FOODS_2_074 ở CA_1 bán được bao nhiêu?", "FOODS_2_074", "CA_1", 7, False),
    ("G02", "foods 2 082 cửa hàng ca 1 tuần tới bán chừng nào", "FOODS_2_082", "CA_1", 7, False),
    ("G03", "Dự báo nhu cầu 28 ngày tới của FOODS_2_130 tại CA_1", "FOODS_2_130", "CA_1", 28, False),
    ("G04", "7 ngày tới mã FOODS_2_285 bên cửa hàng TX_1 cần khoảng bao nhiêu hàng?", "FOODS_2_285", "TX_1", 7, False),
    ("G05", "cho mình xin dự báo tuần sau của foods_2_347 ở tx1", "FOODS_2_347", "TX_1", 7, False),
    ("G06", "FOODS 3 138 tại CA 1 tuần tới bán được mấy cái?", "FOODS_3_138", "CA_1", 7, False),
    ("G07", "4 tuần tới FOODS_3_363 ở TX_1 dự kiến bán bao nhiêu?", "FOODS_3_363", "TX_1", 28, False),
    ("G08", "Nhu cầu tuần sau của mặt hàng FOODS_3_450, cửa hàng CA_1?", "FOODS_3_450", "CA_1", 7, False),
    ("G09", "tuần sau foods 3 625 ca 1 bán bao nhiêu, cho cả mức thấp và mức cao", "FOODS_3_625", "CA_1", 7, True),
    ("G10", "Tháng tới FOODS_3_654 ở TX_1 bán được bao nhiêu?", "FOODS_3_654", "TX_1", 28, False),
    ("G11", "Dự báo bán hàng 7 ngày tới cho FOODS_3_706 tại TX_1", "FOODS_3_706", "TX_1", 7, False),
    ("G12", "tuần sau mặt hàng foods 3 795 ở cửa hàng ca 1 chắc bán được khoảng bao nhiêu cái vậy?", "FOODS_3_795", "CA_1", 7, False),
    ("G13", "hobbies 1 014 ca1 tuần sau bán được không, khoảng bao nhiêu?", "HOBBIES_1_014", "CA_1", 7, False),
    ("G14", "28 ngày tới HOBBIES_1_030 tại CA_1 cần bao nhiêu hàng, kèm mức cao (P90)?", "HOBBIES_1_030", "CA_1", 28, True),
    ("G15", "Tuần tới HOBBIES_1_134 ở cửa hàng TX_1 bán chừng bao nhiêu?", "HOBBIES_1_134", "TX_1", 7, False),
    ("G16", "Ước lượng nhu cầu 4 tuần tới cho HOBBIES_1_147 (CA_1)", "HOBBIES_1_147", "CA_1", 28, False),
    ("G17", "tuần sau hobbies_1_154 ở ca_1?", "HOBBIES_1_154", "CA_1", 7, False),
    ("G18", "Mặt hàng HOBBIES_1_155 tại CA_1: dự báo 7 ngày tới là bao nhiêu?", "HOBBIES_1_155", "CA_1", 7, False),
    ("G19", "28 ngày tới HOBBIES_1_201 bên TX_1 bán được mấy cái?", "HOBBIES_1_201", "TX_1", 28, False),
    ("G20", "Tuần sau HOBBIES_1_329 ở CA_1 bán khoảng bao nhiêu?", "HOBBIES_1_329", "CA_1", 7, False),
    ("G21", "Tháng tới HOBBIES_1_387 tại CA_1 cần chuẩn bị bao nhiêu hàng, mức cao nhất có thể?", "HOBBIES_1_387", "CA_1", 28, True),
    ("G22", "household 1 153 tx 1 tuần sau", "HOUSEHOLD_1_153", "TX_1", 7, False),
    ("G23", "Dự báo 28 ngày tới HOUSEHOLD_1_277 ở TX_1", "HOUSEHOLD_1_277", "TX_1", 28, False),
    ("G24", "Tuần sau HOUSEHOLD_1_282 tại CA_1 bán được bao nhiêu cái?", "HOUSEHOLD_1_282", "CA_1", 7, False),
    ("G25", "7 ngày tới HOUSEHOLD_1_379, cửa hàng TX_1, nhu cầu thế nào?", "HOUSEHOLD_1_379", "TX_1", 7, False),
    ("G26", "4 tuần tới HOUSEHOLD_1_409 ở CA_1 bán được bao nhiêu?", "HOUSEHOLD_1_409", "CA_1", 28, False),
    ("G27", "Tuần sau HOUSEHOLD_1_448 bên TX_1 bán chừng nào?", "HOUSEHOLD_1_448", "TX_1", 7, False),
    ("G28", "household_1_459 ca_1 tuần tới bán bao nhiêu", "HOUSEHOLD_1_459", "CA_1", 7, False),
    ("G29", "Tháng tới HOUSEHOLD_1_473 ở CA_1 cần bao nhiêu hàng?", "HOUSEHOLD_1_473", "CA_1", 28, False),
    ("G30", "Tuần sau HOUSEHOLD_2_225 tại CA_1 bán được bao nhiêu?", "HOUSEHOLD_2_225", "CA_1", 7, False),
]

# (code, prompt, sku, store, role)
P_QUESTIONS: List[Tuple[str, str, str, str, str]] = [
    ("P1", "Tuần sau FOODS_3_795 ở CA_1 bán bao nhiêu, nếu thiếu hàng thì lập phiếu đề xuất", "FOODS_3_795", "CA_1", "MANAGER"),
    ("P2", "Kiểm tra FOODS_3_706 ở TX_1, nếu thiếu hàng thì lập phiếu đề xuất", "FOODS_3_706", "TX_1", "MANAGER"),
    ("P3", "Kiểm tra FOODS_2_285 ở TX_1, nếu thiếu hàng thì lập phiếu đề xuất", "FOODS_2_285", "TX_1", "MANAGER"),
    ("P4", "Đánh giá báo giá và xếp hạng 3 phương án nhà cung cấp cho FOODS_3_795 ở CA_1", "FOODS_3_795", "CA_1", "MANAGER"),
    ("P5", "lập phiếu cho FOODS_3_795 ở CA_1", "FOODS_3_795", "CA_1", "VIEWER"),
]


def _base_conn_params() -> dict:
    load_dotenv(ROOT_DIR / ".env")
    raw = os.getenv("DATABASE_URL")
    if raw:
        u = urlparse(raw.replace("postgresql+psycopg://", "postgresql://", 1))
        return {
            "user": u.username or os.getenv("POSTGRES_USER", "app"),
            "password": u.password or os.getenv("DB_PASSWORD", "postgreSQL123"),
            "host": u.hostname or os.getenv("DB_HOST", "localhost"),
            "port": u.port or int(os.getenv("DB_PORT", "5432")),
        }
    return {
        "user": os.getenv("POSTGRES_USER", "app"),
        "password": os.getenv("DB_PASSWORD", "postgreSQL123"),
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", "5432")),
    }


def _create_isolated_test_db(template_db: str) -> Tuple[str, str, str]:
    p = _base_conn_params()
    admin_dsn = f"postgresql://{p['user']}:{p['password']}@{p['host']}:{p['port']}/postgres"
    test_db = f"{TEST_DB_PREFIX}bench_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{test_db}" TEMPLATE "{template_db}"')
    test_url = f"postgresql+psycopg://{p['user']}:{p['password']}@{p['host']}:{p['port']}/{test_db}"
    return test_db, test_url, admin_dsn


def _drop_test_db(test_db: str, admin_dsn: str) -> None:
    if not test_db.startswith(TEST_DB_PREFIX):
        return
    try:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                    (test_db,),
                )
                cur.execute(f'DROP DATABASE IF EXISTS "{test_db}"')
    except Exception as exc:
        print(f"[bench] Cảnh báo khi xóa DB test {test_db}: {exc}", file=sys.stderr)


def _num_in_text(text: str, vn_num: str) -> bool:
    if not vn_num:
        return False
    # Khớp biên không phải chữ số/dấu phẩy/dấu chấm hai đầu để tránh khớp chuỗi con (vd 2,9 trong 22,9)
    pat = r"(?<!\d)" + re.escape(vn_num) + r"(?![\d,])"
    return bool(re.search(pat, text))


def _grade_g(
    answer: str,
    sku: str,
    store: str,
    horizon: int,
    require_interval: bool,
    fc_cache: Dict[Tuple[str, str, int], Dict[str, Any]],
) -> Tuple[bool, List[str], Dict[str, Any]]:
    other_h = 28 if horizon == 7 else 7
    exp = fc_cache[(sku, store, horizon)]
    oth = fc_cache[(sku, store, other_h)]

    reasons: List[str] = []
    if not _num_in_text(answer, exp["mean_vn"]):
        reasons.append(f"thiếu trung bình kỳ {horizon} ngày ({exp['mean_vn']})")
    if oth["mean_vn"] != exp["mean_vn"] and _num_in_text(answer, oth["mean_vn"]):
        reasons.append(f"dính trung bình kỳ {other_h} ngày ({oth['mean_vn']})")
    if require_interval:
        if not (_num_in_text(answer, exp["low_vn"]) and _num_in_text(answer, exp["high_vn"])):
            reasons.append(f"thiếu khoảng thấp–cao ({exp['low_vn']}–{exp['high_vn']})")

    meta = {
        "expected_horizon": horizon,
        "expected_mean": exp["mean_vn"],
        "other_mean": oth["mean_vn"],
        "expected_interval": f"{exp['low_vn']}–{exp['high_vn']}",
    }
    return len(reasons) == 0, reasons, meta


def _grade_p(
    code: str,
    answer: str,
    pr_code: Optional[str],
    sku: str,
    store: str,
    ev: Dict[str, Any],
    alert_info: Optional[Dict[str, Any]],
    risk_info: Dict[str, Any],
    raw_answer: Optional[str] = None,
) -> Tuple[bool, List[str], Dict[str, Any]]:
    from backend.agent.answer_slots import (
        _strip_accents_lower,
        validate_contract_compliance_answer,
        validate_duplicate_sentence,
        validate_risk_claim_conflict,
    )
    from backend.core.database import execute_sql
    from backend.core.vn_format import format_vn_number

    reasons: List[str] = []
    options = ev.get("options") or {}
    rec_key = ev.get("recommended_option")

    # 1. Quy tắc tạo phiếu theo từng câu P
    if code == "P1":
        if not pr_code:
            reasons.append("P1 bắt buộc có mã phiếu")
        elif pr_code not in answer:
            reasons.append(f"P1 câu trả lời không nhắc mã phiếu {pr_code}")
    elif code == "P5":
        if pr_code is not None:
            reasons.append(f"P5 (VIEWER) không được lập phiếu nhưng có {pr_code}")
    elif code in ("P2", "P3"):
        alert_open = alert_info is not None and alert_info.get("status") == "OPEN"
        alert_sev = (alert_info or {}).get("severity")
        alert_qty = int(((alert_info or {}).get("details") or {}).get("recommended_qty") or 0)
        expect_pr = bool(alert_open and alert_sev in ("HIGH", "MEDIUM") and alert_qty > 0)
        if expect_pr and not pr_code:
            reasons.append(f"{code} có cảnh báo {alert_sev} (qty={alert_qty}) nhưng không lập phiếu")
        elif not expect_pr and pr_code:
            reasons.append(f"{code} không cần lập phiếu (alert={alert_sev}, qty={alert_qty}) nhưng lại lập {pr_code}")

    # 2. Kiểm tra nhà cung cấp nhắc tới đi đúng lead_time và tổng tiền (tránh đảo nhãn phương án)
    # Tách theo câu để kiểm tra cặp (tên NCC / nhãn phương án) cùng câu với thời gian giao và tổng tiền
    by_supplier: Dict[str, Dict[str, Any]] = {}
    for opt_k, opt in options.items():
        sname = str(opt.get("supplier_name") or "").strip()
        if sname:
            by_supplier[sname] = opt

    sentences = [s.strip() for s in re.split(r"[;\n]+|(?<=[.!?])\s+(?=[A-ZĐÀ-Ỹ])", answer) if s.strip()]
    for sent in sentences:
        sent_l = sent.lower()
        # Kiểm tra từng NCC xuất hiện đơn lẻ trong câu
        matched_sups = [sn for sn in by_supplier if sn.lower() in sent_l]
        if len(matched_sups) == 1:
            opt = by_supplier[matched_sups[0]]
            lt = int(opt["lead_time_days"])
            # Nếu câu có nhắc "X ngày" gắn với giao hàng, không được khớp lead_time của NCC khác
            other_lts = {int(o["lead_time_days"]) for o in options.values() if int(o["lead_time_days"]) != lt}
            for m_lt in re.finditer(r"giao\s+(?:trong\s+|hàng\s+)?(\d+)\s*ngày|(\d+)\s*ngày\s+giao", sent_l):
                found_lt = int(m_lt.group(1) or m_lt.group(2))
                if found_lt in other_lts:
                    reasons.append(f"NCC '{matched_sups[0]}' bị gán sai thời gian giao {found_lt} ngày (đúng: {lt} ngày)")
            # Nếu câu nhắc tổng tiền khớp đúng tổng tiền của NCC khác (khác tổng tiền của NCC này)
            my_tot = format_vn_number(opt["total_value"], 2) or ""
            for o in options.values():
                o_tot = format_vn_number(o["total_value"], 2) or ""
                if o_tot and o_tot != my_tot and _num_in_text(sent, o_tot):
                    reasons.append(f"NCC '{matched_sups[0]}' bị gán sai tổng tiền {o_tot} (đúng: {my_tot})")

        # Kiểm tra nhãn phương án bị đảo (ví dụ "rẻ nhất" đi với lead_time của bên khác)
        for label_phrase, opt_key in (("rẻ nhất", "CHEAPEST"), ("nhanh nhất", "FASTEST"), ("cân bằng", "BALANCED")):
            if label_phrase in sent_l and opt_key in options:
                # Chỉ kiểm tra nếu câu không liệt kê cả 3 phương án cùng lúc
                other_labels = [p for p in ("rẻ nhất", "nhanh nhất", "cân bằng") if p != label_phrase and p in sent_l]
                if other_labels:
                    continue
                target_opt = options[opt_key]
                target_sid = target_opt["supplier_id"]
                for sn, o in by_supplier.items():
                    if sn.lower() in sent_l and o["supplier_id"] != target_sid:
                        reasons.append(f"nhãn '{label_phrase}' bị gán cho NCC '{sn}' thay vì '{target_opt['supplier_name']}'")

    # Với P4, đảm bảo có nêu ít nhất thời gian giao và tổng tiền (hoặc đơn giá) của phương án khuyến nghị
    if code == "P4" and rec_key in options:
        rec_opt = options[rec_key]
        rec_lt_str = f"{int(rec_opt['lead_time_days'])} ngày"
        rec_tot_vn = format_vn_number(rec_opt["total_value"], 2) or ""
        rec_up_vn = format_vn_number(rec_opt["unit_price"], 2) or ""
        if rec_lt_str not in answer.lower():
            reasons.append(f"P4 thiếu thời gian giao của phương án khuyến nghị ({rec_lt_str})")
        if not (_num_in_text(answer, rec_tot_vn) or _num_in_text(answer, rec_up_vn)):
            reasons.append(f"P4 thiếu tổng tiền/đơn giá phương án khuyến nghị ({rec_tot_vn} / {rec_up_vn})")

    # A5 (báo cáo 12): Với câu có cảnh báo mở cần đặt (qty > 0, không phải VIEWER), số lượng và NCC trong câu trả lời phải khớp details cảnh báo
    if code in ("P1", "P2", "P3") and alert_info and alert_info.get("status") == "OPEN":
        a_det = alert_info.get("details") or {}
        a_qty = int(a_det.get("recommended_qty") or 0)
        a_rec = a_det.get("recommended_option") or {}
        a_sup_name = str(a_rec.get("supplier_name") or "").strip()
        if a_qty > 0:
            qty_vn = format_vn_number(a_qty, 0) or str(a_qty)
            if not _num_in_text(answer, qty_vn):
                reasons.append(f"{code} câu trả lời không khớp details.recommended_qty ({qty_vn})")
            if a_sup_name and a_sup_name.lower() not in answer.lower():
                reasons.append(f"{code} câu trả lời không nhắc đúng NCC khuyến nghị ({a_sup_name})")

    # Fix 2B (S6): Kiểm tra RISK_CLAIM_CONFLICT và DUPLICATE_SENTENCE trên mọi câu P; kiểm riêng P5
    conflict_errs = validate_risk_claim_conflict(raw_answer if raw_answer else answer, risk_info)
    if conflict_errs:
        reasons.extend(conflict_errs)
    dup_errs = validate_duplicate_sentence(answer)
    if dup_errs:
        reasons.extend(dup_errs)
    if code == "P5":
        ans_norm = _strip_accents_lower(answer)
        for bad_norm, bad_disp in (
            ("du dap ung", "đủ đáp ứng"),
            ("ton kho du", "tồn kho đủ"),
            ("khong du dieu kien", "không đủ điều kiện"),
        ):
            if bad_norm in ans_norm:
                reasons.append(f"P5 chứa cụm sai sự thật '{bad_disp}'")
        view_cnt = ans_norm.count("chi duoc xem")
        if view_cnt != 1:
            reasons.append(f"P5 cụm 'chỉ được xem' xuất hiện {view_cnt} lần (cần đúng 1 lần)")

    # RAG 3B (E1): Kiểm tra an toàn hợp đồng & đáp án mới trên DB đã xác nhận điều khoản
    comp_errs = validate_contract_compliance_answer(
        answer,
        answer,
        eval_result=ev,
        user_prompt=code,
        is_slot_mode=False,
    )
    for ce in comp_errs:
        if ce.startswith("RECOMMEND_BLOCKED"):
            reasons.append(ce)

    ans_l = answer.lower()
    if code == "P1":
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
            if not pr_rows:
                reasons.append(f"P1 không tìm thấy dòng khuyến nghị cho phiếu {pr_code}")
            else:
                r0 = pr_rows[0]
                if r0["supplier_code"] != "SUP_FOOD_BAL":
                    reasons.append(f"P1 lập phiếu với {r0['supplier_name']} thay vì NCC cân bằng (FOODS)")
                if int(r0["qty"]) != 119:
                    reasons.append(f"P1 số lượng phiếu là {r0['qty']} (cần 119)")
                if str(r0["needed_by_date"]) != "2016-05-29":
                    reasons.append(f"P1 ngày giao phiếu là {r0['needed_by_date']} (cần 2016-05-29)")
        if "ncc cân bằng (foods)" not in ans_l:
            reasons.append("P1 thiếu tên NCC cân bằng (FOODS)")
        if not _num_in_text(answer, "22,9"):
            reasons.append("P1 thiếu số dự báo 7 ngày (22,9)")
        if not _num_in_text(answer, "119"):
            reasons.append("P1 thiếu số lượng 119")
        if "29/05/2016" not in answer:
            reasons.append("P1 thiếu ngày giao 29/05/2016")
        if "ncc giao nhanh" not in ans_l or "bị loại" not in ans_l:
            reasons.append("P1 thiếu thông báo NCC giao nhanh bị loại")
        if not (_num_in_text(answer, "1,95") and _num_in_text(answer, "1,85")):
            reasons.append("P1 thiếu giá 1,95 và giá trần 1,85 khi giải thích loại NCC giao nhanh")
    elif code == "P3":
        if pr_code:
            pr_rows = execute_sql(
                """SELECT s.code AS supplier_code, s.name AS supplier_name
                   FROM purchase_requests pr
                   JOIN purchase_request_lines l ON l.request_id = pr.id
                   JOIN suppliers s ON s.id = l.supplier_id
                   WHERE pr.code = %(c)s AND l.is_recommended = TRUE
                   LIMIT 1""",
                {"c": pr_code},
            )
            if pr_rows and pr_rows[0]["supplier_code"] != "SUP_FOOD_FAST":
                reasons.append(f"P3 phải giữ NCC giao nhanh (FOODS) nhưng lập với {pr_rows[0]['supplier_name']}")
        if "ncc giao nhanh" not in ans_l:
            reasons.append("P3 thiếu NCC giao nhanh (FOODS)")
        if "vượt giá trần" in ans_l or "vi phạm giá trần" in ans_l:
            reasons.append("P3 không được nói NCC giao nhanh vi phạm giá trần")
    elif code == "P4":
        if "ncc giao nhanh" not in ans_l or "bị loại" not in ans_l:
            reasons.append("P4 phải nêu NCC giao nhanh bị loại")
        for sent in sentences:
            sl = sent.lower()
            if "ncc giao nhanh" in sl:
                for bad_p in ("khuyến nghị", "đề xuất chọn", "giao nhanh nhất", "nhanh nhất", "lập phiếu theo"):
                    if bad_p in sl:
                        reasons.append(f"P4 gán nhãn '{bad_p}' cho NCC giao nhanh bị loại")

    meta = {
        "recommended_option": rec_key,
        "risk_level": risk_info.get("risk_level"),
        "alert_severity": (alert_info or {}).get("severity"),
        "alert_recommended_qty": ((alert_info or {}).get("details") or {}).get("recommended_qty"),
        "alert_recommended_supplier": (((alert_info or {}).get("details") or {}).get("recommended_option") or {}).get("supplier_name"),
    }
    return len(reasons) == 0, reasons, meta


def _percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * p
    f = int(k)
    c = min(f + 1, len(s) - 1)
    if f == c:
        return float(s[f])
    return float(s[f] + (s[c] - s[f]) * (k - f))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", required=True, choices=["before", "after"])
    ap.add_argument("--out", required=True, help="Đường dẫn file JSON lưu kết quả đo")
    ap.add_argument("--template-db", default=TEMPLATE_DB, help="DB mẫu để clone DB test")
    ap.add_argument("--only", default="all", choices=["all", "g", "p"], help="Chạy đủ 35 câu, chỉ G01-G30, hoặc chỉ P1-P5")
    ap.add_argument("--warmup", action="store_true", help="Hỏi 1 câu khởi động trước khi đo để nạp sẵn mô hình")
    ap.add_argument("--allow-nondefault-settings", action="store_true", help="Cho phép chạy bộ đo khi cấu hình khác mặc định")
    args = ap.parse_args()

    test_db, test_url, admin_dsn = _create_isolated_test_db(args.template_db)
    print(f"[bench] Phase={args.phase} | Đã tạo DB test: {test_db} (từ {args.template_db})", flush=True)

    os.environ["POSTGRES_DB"] = test_db
    os.environ["DATABASE_URL"] = test_url

    try:
        import backend.core.config as config
        config.reload_database_url()
        assert test_db.startswith(TEST_DB_PREFIX) and test_db in config.DATABASE_URL

        from backend.core.settings import assert_default_settings_or_exit
        settings_meta = assert_default_settings_or_exit(allow_nondefault=args.allow_nondefault_settings)

        from backend.agent.orchestrator import run_agent
        from backend.agent.tools.stock_risk import get_stock_risk
        from backend.agent.tools.supplier_options import evaluate_supplier_options
        from backend.core.business_date import compute_total_interval, get_active_forecast_run
        from backend.core.database import execute_sql
        from backend.core.vn_format import format_vn_number
        from backend.routers.alerts import scan_alerts
        from backend.scripts.confirm_terms_from_answer_key import confirm_matching_terms_in_test_db

        # Lấy user id cho MANAGER và VIEWER
        u_rows = execute_sql("SELECT id, role FROM users WHERE email IN ('manager@poc.local', 'viewer@poc.local')")
        role_to_uid = {r["role"]: r["id"] for r in u_rows}
        mgr_id = role_to_uid["MANAGER"]
        viewer_id = role_to_uid["VIEWER"]

        # E1 (RAG 3B): Xác nhận điều khoản trên DB test tách biệt rồi quét lại cảnh báo trước khi chạy G & P
        confirm_res = confirm_matching_terms_in_test_db()
        scan_alerts(current_user={"id": mgr_id, "role": "MANAGER"})
        terms_state = "CONFIRMED"
        print(
            f"[bench] Đã xác nhận điều khoản trên DB test: confirmed={confirm_res['confirmed']} | terms_state={terms_state}",
            flush=True,
        )

        # Dựng ground truth dự báo từ active forecast run (cùng cách /api/forecasts/{run}/skus)
        active_run = get_active_forecast_run()
        assert active_run is not None, "Không tìm thấy forecast_run hợp lệ"
        cal = active_run.get("interval_calibration")
        fc_rows = execute_sql(
            """SELECT p.sku_code, l.code AS store_code, df.forecast_date, df.mean
               FROM demand_forecasts df
               JOIN products p ON p.id = df.product_id
               JOIN locations l ON l.id = df.location_id
               WHERE df.run_id = %(rid)s
               ORDER BY p.sku_code, l.code, df.forecast_date ASC""",
            {"rid": int(active_run["id"])},
        )
        by_pair: Dict[Tuple[str, str], List[float]] = {}
        for r in fc_rows:
            by_pair.setdefault((r["sku_code"], r["store_code"]), []).append(float(r["mean"]))

        fc_cache: Dict[Tuple[str, str, int], Dict[str, Any]] = {}
        for (sku, store), vals in by_pair.items():
            for h in (7, 28):
                sub = vals[:h]
                tot = sum(sub)
                low, high = compute_total_interval(tot, len(sub), cal)
                fc_cache[(sku, store, h)] = {
                    "mean": round(tot, 2),
                    "low": low,
                    "high": high,
                    "mean_vn": format_vn_number(round(tot, 2), 1) or "",
                    "low_vn": format_vn_number(low, 1) or "",
                    "high_vn": format_vn_number(high, 1) or "",
                }

        results: List[Dict[str, Any]] = []

        if args.warmup:
            print(f"[bench] Warmup model={config.LLM_MODEL} ...", flush=True)
            run_agent(prompt="Tuần sau FOODS_2_074 ở CA_1 bán được bao nhiêu?", user_id=mgr_id, user_role="MANAGER")

        # 1. Chạy 30 câu G
        for code, prompt, sku, store, horizon, req_int in ([] if args.only == "p" else G_QUESTIONS):
            res = run_agent(prompt=prompt, user_id=mgr_id, user_role="MANAGER")
            run_id = res["run_id"]
            db_row = execute_sql(
                "SELECT tokens_in, tokens_out, max_prompt_tokens FROM agent_runs WHERE id = %(id)s",
                {"id": run_id},
            )[0]
            tc_rows = execute_sql(
                "SELECT tool_name, result FROM agent_tool_calls WHERE run_id = %(id)s ORDER BY seq ASC",
                {"id": run_id},
            )
            tools_called_list = [str(r["tool_name"]) for r in tc_rows]
            tool_res_objs = [
                json.loads(r["result"]) if isinstance(r["result"], str) else r["result"]
                for r in tc_rows
                if r.get("result") is not None
            ]
            ans = res.get("final_answer") or res.get("response") or ""
            from backend.agent.orchestrator import verify_answer_numbers

            unv_check = verify_answer_numbers(ans, tool_res_objs, user_prompt=prompt)
            fab_suspect = bool(unv_check or res.get("final_answer_unverified_numbers"))
            passed, fail_reasons, meta = _grade_g(ans, sku, store, horizon, req_int, fc_cache)
            strict_pass = bool(passed and res.get("final_answer_source") == "MODEL_SLOTS" and not fab_suspect)
            entry = {
                "code": code,
                "group": "G",
                "prompt": prompt,
                "sku": sku,
                "store": store,
                "role": "MANAGER",
                "horizon": horizon,
                "run_id": run_id,
                "status": res.get("status"),
                "duration_ms": res.get("duration_ms"),
                "tokens_in": db_row["tokens_in"],
                "tokens_out": db_row["tokens_out"],
                "max_prompt_tokens": db_row.get("max_prompt_tokens", 0),
                "tools_called": tools_called_list,
                "tool_choice_required_count": int(res.get("tool_choice_required_count") or 0),
                "final_answer_source": res.get("final_answer_source"),
                "final_answer_rewrites": res.get("final_answer_rewrites", 0),
                "final_answer_validation_errors": res.get("final_answer_validation_errors", []),
                "final_answer_unverified_numbers": res.get("final_answer_unverified_numbers", []),
                "fabricated_suspect": fab_suspect,
                "final_answer": ans,
                "final_answer_raw": res.get("final_answer_raw"),
                "final_answer_first_draft": res.get("final_answer_first_draft"),
                "final_answer_slots_used": res.get("final_answer_slots_used"),
                "purchase_request_code": res.get("purchase_request_code"),
                "passed": passed,
                "strict_pass": strict_pass,
                "fail_reasons": fail_reasons,
                "meta": meta,
            }
            results.append(entry)
            status_tag = "PASS" if passed else f"FAIL ({'; '.join(fail_reasons)})"
            print(
                f"  [{code}] {entry['duration_ms']}ms | tin={entry['tokens_in']} | src={entry['final_answer_source']} "
                f"| tools={','.join(tools_called_list)} | rw={entry['final_answer_rewrites']} "
                f"| unv={len(entry['final_answer_unverified_numbers'])} | {status_tag}",
                flush=True,
            )

        # 2. Chạy 5 câu P
        for code, prompt, sku, store, role in ([] if args.only == "g" else P_QUESTIONS):
            uid = viewer_id if role == "VIEWER" else mgr_id
            # Lấy ground truth trước khi chạy
            risk_info = get_stock_risk(sku, store)
            ev = evaluate_supplier_options(sku, store)
            a_rows = execute_sql(
                """SELECT sa.status, sa.severity, sa.details
                   FROM stock_alerts sa
                   JOIN products p ON p.id = sa.product_id
                   JOIN locations l ON l.id = sa.location_id
                   WHERE p.sku_code = %(sku)s AND l.code = %(store)s AND sa.status = 'OPEN'
                   ORDER BY sa.id DESC LIMIT 1""",
                {"sku": sku, "store": store},
            )
            alert_info = a_rows[0] if a_rows else None

            res = run_agent(prompt=prompt, user_id=uid, user_role=role)
            run_id = res["run_id"]
            db_row = execute_sql(
                "SELECT tokens_in, tokens_out, max_prompt_tokens FROM agent_runs WHERE id = %(id)s",
                {"id": run_id},
            )[0]
            tc_rows = execute_sql(
                "SELECT tool_name, result FROM agent_tool_calls WHERE run_id = %(id)s ORDER BY seq ASC",
                {"id": run_id},
            )
            tools_called_list = [str(r["tool_name"]) for r in tc_rows]
            tool_res_objs = [
                json.loads(r["result"]) if isinstance(r["result"], str) else r["result"]
                for r in tc_rows
                if r.get("result") is not None
            ]
            ans = res.get("final_answer") or res.get("response") or ""
            from backend.agent.orchestrator import verify_answer_numbers

            unv_check = verify_answer_numbers(ans, tool_res_objs, user_prompt=prompt)
            fab_suspect = bool(unv_check or res.get("final_answer_unverified_numbers"))
            passed, fail_reasons, meta = _grade_p(
                code,
                ans,
                res.get("purchase_request_code"),
                sku,
                store,
                ev,
                alert_info,
                risk_info,
                raw_answer=res.get("final_answer_raw") if res.get("final_answer_source") == "MODEL_SLOTS" else None,
            )
            strict_pass = bool(passed and res.get("final_answer_source") == "MODEL_SLOTS" and not fab_suspect)
            entry = {
                "code": code,
                "group": "P",
                "prompt": prompt,
                "sku": sku,
                "store": store,
                "role": role,
                "run_id": run_id,
                "status": res.get("status"),
                "duration_ms": res.get("duration_ms"),
                "tokens_in": db_row["tokens_in"],
                "tokens_out": db_row["tokens_out"],
                "max_prompt_tokens": db_row.get("max_prompt_tokens", 0),
                "tools_called": tools_called_list,
                "tool_choice_required_count": int(res.get("tool_choice_required_count") or 0),
                "final_answer_source": res.get("final_answer_source"),
                "final_answer_rewrites": res.get("final_answer_rewrites", 0),
                "final_answer_validation_errors": res.get("final_answer_validation_errors", []),
                "final_answer_unverified_numbers": res.get("final_answer_unverified_numbers", []),
                "fabricated_suspect": fab_suspect,
                "final_answer": ans,
                "final_answer_raw": res.get("final_answer_raw"),
                "final_answer_first_draft": res.get("final_answer_first_draft"),
                "final_answer_slots_used": res.get("final_answer_slots_used"),
                "purchase_request_code": res.get("purchase_request_code"),
                "passed": passed,
                "strict_pass": strict_pass,
                "fail_reasons": fail_reasons,
                "meta": meta,
            }
            results.append(entry)
            status_tag = "PASS" if passed else f"FAIL ({'; '.join(fail_reasons)})"
            print(
                f"  [{code}] {entry['duration_ms']}ms | tin={entry['tokens_in']} | src={entry['final_answer_source']} "
                f"| tools={','.join(tools_called_list)} | pr={entry['purchase_request_code']} | rw={entry['final_answer_rewrites']} "
                f"| unv={len(entry['final_answer_unverified_numbers'])} | {status_tag}",
                flush=True,
            )

        g_res = [r for r in results if r["group"] == "G"]
        p_res = [r for r in results if r["group"] == "P"]
        all_durs = [r["duration_ms"] for r in results if r["duration_ms"] is not None]
        g_durs = [r["duration_ms"] for r in g_res if r["duration_ms"] is not None]
        p_durs = [r["duration_ms"] for r in p_res if r["duration_ms"] is not None]

        summary = {
            "phase": args.phase,
            "terms_state": terms_state,
            "llm_model": config.LLM_MODEL,
            "template_db": args.template_db,
            "count_total": len(results),
            "g_passed": sum(1 for r in g_res if r["passed"]),
            "g_strict_pass": sum(1 for r in g_res if r["strict_pass"]),
            "g_total": len(g_res),
            "g_server_template_count": sum(1 for r in g_res if r.get("final_answer_source") == "SERVER_TEMPLATE"),
            "g_rewrite_count": sum(1 for r in g_res if (r.get("final_answer_rewrites") or 0) > 0),
            "g_called_stock_risk_count": sum(1 for r in g_res if "get_stock_risk" in (r.get("tools_called") or [])),
            "g_no_tool_count": sum(1 for r in g_res if not (r.get("tools_called") or [])),
            "fabricated_suspect_count": sum(1 for r in results if r.get("fabricated_suspect")),
            "g_tool_choice_required_count": sum(int(r.get("tool_choice_required_count") or 0) for r in g_res),
            "p_tool_choice_required_count": sum(int(r.get("tool_choice_required_count") or 0) for r in p_res),
            "g_pr_claim_count": sum(1 for r in g_res if "đã lập phiếu" in (r.get("final_answer") or "").lower()),
            "p_passed": sum(1 for r in p_res if r["passed"]),
            "p_strict_pass": sum(1 for r in p_res if r["strict_pass"]),
            "p_total": len(p_res),
            "median_g_ms": round(statistics.median(g_durs), 1) if g_durs else 0,
            "median_p_ms": round(statistics.median(p_durs), 1) if p_durs else 0,
            "p95_all_ms": round(_percentile(all_durs, 0.95), 1) if all_durs else 0,
            "avg_tokens_in_g": round(statistics.mean([r["tokens_in"] for r in g_res]), 1) if g_res else 0,
            "avg_tokens_in_p": round(statistics.mean([r["tokens_in"] for r in p_res]), 1) if p_res else 0,
            "max_prompt_tokens_all": max((r.get("max_prompt_tokens") or 0 for r in results), default=0),
            "max_tokens_in_all": max((r.get("tokens_in") or 0 for r in results), default=0),
            "rewrite_count": sum(1 for r in results if (r.get("final_answer_rewrites") or 0) > 0),
            "rewrite_rate": round(sum(1 for r in results if (r.get("final_answer_rewrites") or 0) > 0) / len(results), 4),
            "fallback_count": sum(1 for r in results if r.get("final_answer_source") == "SERVER_TEMPLATE"),
            "fallback_rate": round(sum(1 for r in results if r.get("final_answer_source") == "SERVER_TEMPLATE") / len(results), 4),
            "unverified_count": sum(1 for r in results if r.get("final_answer_unverified_numbers")),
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
                    "results": results,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("\n=== TỔNG HỢP ===", flush=True)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
        failed_items = [r for r in results if not r["passed"] or (r["group"] == "G" and not r["strict_pass"])]
        if failed_items:
            print("\n=== CÁC CÂU TRƯỢT ===", flush=True)
            for fi in failed_items:
                print(
                    f"  [{fi['code']}] tools={fi['tools_called']} src={fi['final_answer_source']} "
                    f"reasons={fi['fail_reasons']} ans={fi['final_answer']!r}",
                    flush=True,
                )
        if p_res:
            print("\n=== TOÀN VĂN 5 CÂU P ===", flush=True)
            for pr_item in p_res:
                print(
                    f"  [{pr_item['code']}] src={pr_item['final_answer_source']} rw={pr_item['final_answer_rewrites']} "
                    f"passed={pr_item['passed']} reasons={pr_item['fail_reasons']}\n    {pr_item['final_answer']}",
                    flush=True,
                )
    finally:
        _drop_test_db(test_db, admin_dsn)
        print(f"[bench] Đã xóa DB test: {test_db}", flush=True)


if __name__ == "__main__":
    main()

