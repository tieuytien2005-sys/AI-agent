"""Bộ test cho RAG Giai đoạn 2 (Phần 0 + Phần B1–B6): 10 test không gọi mô hình + 1 test @pytest.mark.llm."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.answer_slots import (
    _extract_accented_topic,
    build_contract_not_found_answer,
    build_contract_prompt_instruction,
    build_contract_slots,
    format_sufficient_stock_reason,
    validate_contract_answer,
)
from backend.agent.orchestrator import run_agent
from backend.core.contract_terms import (
    extract_terms_for_contract,
    parse_price_table_chunk,
    save_extracted_terms,
    validate_extracted_term,
)
from backend.core.database import execute_sql
from backend.core.security import create_access_token
from backend.main import app
from backend.scripts.eval_term_extraction import (
    DEFAULT_ANSWER_KEY,
    build_expected_terms_from_answer_key,
)
from backend.tests.test_agent_timeout import _FakeLLMServer, _tool_call_response

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


def _auth_headers(role: str = "ADMIN") -> Dict[str, str]:
    rows = execute_sql(
        "SELECT id, role FROM users WHERE role = %(role)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
        {"role": role},
    )
    assert rows, f"Không tìm thấy user active cho role={role}"
    token = create_access_token(user_id=int(rows[0]["id"]), role=rows[0]["role"])
    return {"Authorization": f"Bearer {token}"}


def _contract_id_by_no(contract_no: str) -> int:
    rows = execute_sql(
        "SELECT id FROM contracts WHERE contract_no = %(no)s AND archived_at IS NULL LIMIT 1",
        {"no": contract_no},
    )
    assert rows, f"Không tìm thấy hợp đồng {contract_no}"
    return int(rows[0]["id"])


def _supplier_id_by_code(code: str) -> int:
    rows = execute_sql("SELECT id FROM suppliers WHERE code = %(c)s LIMIT 1", {"c": code})
    assert rows, f"Không tìm thấy NCC {code}"
    return int(rows[0]["id"])


def _text_resp(content: str, cid: str = "ans") -> Dict[str, Any]:
    return {
        "id": cid,
        "object": "chat.completion",
        "created": 1,
        "model": "fake",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
    }


def _ollama_ok() -> bool:
    try:
        execute_sql("SELECT 1;")
        r = httpx.get(f"{config.OLLAMA_BASE_URL.rstrip('/')}/models", timeout=2.0)
        return r.status_code == 200
    except Exception:
        return False


# ==============================================================================
# B5 (1–7): Test rút điều khoản & API (không cần mô hình)
# ==============================================================================

def test_price_table_rule_parser():
    """1. Phụ lục 01 HĐ-2016/FOOD-FAST ra đủ 12 dòng, có FOODS_3_795 CA_1 1,85."""
    cid = _contract_id_by_no("HĐ-2016/FOOD-FAST")
    chunks = execute_sql(
        "SELECT id, clause_no, clause_ref, text FROM contract_chunks WHERE contract_id = %(cid)s ORDER BY ord ASC",
        {"cid": cid},
    )
    parsed: List[Dict[str, Any]] = []
    for ch in chunks:
        parsed.extend(parse_price_table_chunk(ch))

    assert len(parsed) == 12, f"Cần 12 dòng, nhận {len(parsed)}"
    assert all(t["term_type"] == "PRICE_CEILING" and t["extracted_by"] == "RULE" and t["unit"] == "USD" for t in parsed)
    hit = next((t for t in parsed if t["sku_code"] == "FOODS_3_795" and t["store_code"] == "CA_1"), None)
    assert hit is not None
    assert Decimal(str(hit["value_num"])) == Decimal("1.85")
    assert "FOODS_3_795" in hit["source_quote"] and "1,85" in hit["source_quote"]


def test_quote_must_be_verbatim():
    """2. quote không phải chuỗi con nguyên văn của đoạn nguồn thì bị loại."""
    chunk_text = "Khoản 4.1. Thời gian giao hàng không quá 3 ngày kể từ ngày Bên B xác nhận đơn."
    ok, err_ok = validate_extracted_term(
        {
            "term_type": "LEAD_TIME_DAYS",
            "value_num": 3,
            "unit": "ngày",
            "quote": "Thời gian giao hàng không quá 3 ngày",
        },
        chunk_text,
    )
    assert ok is not None and err_ok is None

    bad, err_bad = validate_extracted_term(
        {
            "term_type": "LEAD_TIME_DAYS",
            "value_num": 3,
            "unit": "ngày",
            "quote": "Thời gian giao hàng tối đa 3 ngày",  # sửa 'không quá' -> 'tối đa'
        },
        chunk_text,
    )
    assert bad is None and err_bad == "quote_not_verbatim"


def test_value_in_quote():
    """3. value_num phải xuất hiện trong quote (hỗ trợ chuẩn hóa số kiểu Việt 0,5 <-> 0.5)."""
    chunk_text = "Khoản 7.1. Giao hàng trễ: Bên B chịu phạt 0,5% giá trị phần hàng giao trễ cho mỗi ngày trễ, tổng mức phạt không quá 8% giá trị đơn hàng."
    ok, err_ok = validate_extracted_term(
        {
            "term_type": "LATE_PENALTY_PCT_PER_DAY",
            "value_num": 0.5,
            "unit": "%",
            "quote": "phạt 0,5% giá trị phần hàng giao trễ cho mỗi ngày trễ",
        },
        chunk_text,
    )
    assert ok is not None and err_ok is None

    bad_val, err_val = validate_extracted_term(
        {
            "term_type": "LATE_PENALTY_PCT_PER_DAY",
            "value_num": 1.0,
            "unit": "%",
            "quote": "phạt 0,5% giá trị phần hàng giao trễ cho mỗi ngày trễ",
        },
        chunk_text,
    )
    assert bad_val is None and err_val == "value_not_in_quote"

    bad_unit, err_unit = validate_extracted_term(
        {
            "term_type": "LATE_PENALTY_PCT_PER_DAY",
            "value_num": 0.5,
            "unit": "ngày",
            "quote": "phạt 0,5% giá trị phần hàng giao trễ cho mỗi ngày trễ",
        },
        chunk_text,
    )
    assert bad_unit is None and (err_unit or "").startswith("unit_mismatch:")


def test_confirm_roles():
    """4. VIEWER và PURCHASER nhận 403 khi xác nhận, sửa, từ chối, confirm-all; ADMIN/MANAGER được phép."""
    client = TestClient(app)
    cid = _contract_id_by_no("HĐ-2016/FOOD-FAST")
    ch_id = int(
        execute_sql(
            "SELECT id FROM contract_chunks WHERE contract_id = %(cid)s AND clause_no = '3.1' LIMIT 1",
            {"cid": cid},
        )[0]["id"]
    )
    execute_sql("DELETE FROM contract_terms WHERE contract_id = %(cid)s AND term_type = 'MOQ'", {"cid": cid})
    tid = int(
        execute_sql(
            """INSERT INTO contract_terms
                 (contract_id, term_type, value_num, unit, clause_no, source_chunk_id, source_quote, extracted_by, status)
               VALUES
                 (%(cid)s, 'MOQ', 10, 'đv', '3.1', %(chid)s, 'Số lượng tối thiểu mỗi dòng đơn hàng (MOQ) là 10 đơn vị.', 'LLM', 'PENDING')
               RETURNING id""",
            {"cid": cid, "chid": ch_id},
        )[0]["id"]
    )

    for role in ("VIEWER", "PURCHASER"):
        hdr = _auth_headers(role)
        # Được xem GET
        r_get = client.get(f"/api/contracts/{cid}/terms", headers=hdr)
        assert r_get.status_code == 200
        # 403 cho các thao tác sửa/xác nhận/từ chối/confirm-all/extract
        assert client.post(f"/api/contracts/terms/{tid}/confirm", headers=hdr).status_code == 403
        assert client.post(f"/api/contracts/terms/{tid}/reject", headers=hdr).status_code == 403
        assert client.patch(f"/api/contracts/terms/{tid}", headers=hdr, json={"value_num": 12}).status_code == 403
        assert client.post(f"/api/contracts/{cid}/terms/confirm-all", headers=hdr).status_code == 403
        assert client.post(f"/api/contracts/{cid}/extract-terms", headers=hdr).status_code == 403

    # MANAGER sửa -> MANUAL + PENDING, rồi xác nhận thành công; không được gọi extract-terms (chỉ ADMIN)
    mgr = _auth_headers("MANAGER")
    assert client.post(f"/api/contracts/{cid}/extract-terms", headers=mgr).status_code == 403
    r_patch = client.patch(f"/api/contracts/terms/{tid}", headers=mgr, json={"value_num": 15, "note": "sửa tay"})
    assert r_patch.status_code == 200
    assert r_patch.json()["extracted_by"] == "MANUAL" and r_patch.json()["status"] == "PENDING"
    assert r_patch.json()["value_num"] == 15

    r_conf = client.post(f"/api/contracts/terms/{tid}/confirm", headers=mgr)
    assert r_conf.status_code == 200 and r_conf.json()["status"] == "CONFIRMED"

    r_rej = client.post(f"/api/contracts/terms/{tid}/reject", headers=_auth_headers("ADMIN"), json={"note": "loại thử"})
    assert r_rej.status_code == 200 and r_rej.json()["status"] == "REJECTED"


def test_reextract_keeps_confirmed():
    """5. Rút lại không đè bản CONFIRMED; giá trị mới khác thì tạo bản PENDING kèm note='khác giá trị đã xác nhận {x}'."""
    cid = _contract_id_by_no("HĐ-2016/FOOD-FAST")
    ch_id = int(
        execute_sql(
            "SELECT id FROM contract_chunks WHERE contract_id = %(cid)s AND clause_no = '4.1' LIMIT 1",
            {"cid": cid},
        )[0]["id"]
    )
    execute_sql("DELETE FROM contract_terms WHERE contract_id = %(cid)s AND term_type = 'LEAD_TIME_DAYS'", {"cid": cid})
    admin_id = int(execute_sql("SELECT id FROM users WHERE role = 'ADMIN' LIMIT 1")[0]["id"])
    conf_id = int(
        execute_sql(
            """INSERT INTO contract_terms
                 (contract_id, term_type, value_num, unit, clause_no, source_chunk_id, source_quote,
                  extracted_by, status, confirmed_by, confirmed_at)
               VALUES
                 (%(cid)s, 'LEAD_TIME_DAYS', 3, 'ngày', '4.1', %(chid)s,
                  'Thời gian giao hàng không quá 3 ngày', 'LLM', 'CONFIRMED', %(uid)s, now())
               RETURNING id""",
            {"cid": cid, "chid": ch_id, "uid": admin_id},
        )[0]["id"]
    )

    # Rút lại cùng giá trị -> giữ nguyên CONFIRMED, không sinh bản PENDING mới
    st_same = save_extracted_terms(
        cid,
        [{
            "term_type": "LEAD_TIME_DAYS",
            "sku_code": None,
            "store_code": None,
            "min_qty": None,
            "value_num": Decimal("3"),
            "unit": "ngày",
            "clause_no": "4.1",
            "source_chunk_id": ch_id,
            "source_quote": "Thời gian giao hàng không quá 3 ngày",
            "extracted_by": "LLM",
        }],
    )
    assert st_same["skipped_confirmed"] == 1 and st_same["conflict_pending"] == 0

    # Rút lại giá trị khác (5 ngày) -> giữ nguyên CONFIRMED=3 và tạo bản PENDING=5 kèm note
    st_diff = save_extracted_terms(
        cid,
        [{
            "term_type": "LEAD_TIME_DAYS",
            "sku_code": None,
            "store_code": None,
            "min_qty": None,
            "value_num": Decimal("5"),
            "unit": "ngày",
            "clause_no": "4.1",
            "source_chunk_id": ch_id,
            "source_quote": "Thời gian giao hàng không quá 5 ngày",
            "extracted_by": "LLM",
        }],
    )
    assert st_diff["conflict_pending"] == 1
    rows = execute_sql(
        "SELECT id, value_num, status, note FROM contract_terms WHERE contract_id = %(cid)s AND term_type = 'LEAD_TIME_DAYS' ORDER BY id ASC",
        {"cid": cid},
    )
    assert len(rows) == 2
    conf_row = next(r for r in rows if int(r["id"]) == conf_id)
    pend_row = next(r for r in rows if int(r["id"]) != conf_id)
    assert conf_row["status"] == "CONFIRMED" and Decimal(str(conf_row["value_num"])) == Decimal("3")
    assert pend_row["status"] == "PENDING" and Decimal(str(pend_row["value_num"])) == Decimal("5")
    assert pend_row["note"] == "khác giá trị đã xác nhận 3"


def _seed_confirmed_term(contract_no: str, term_type: str, value_num: float, unit: str, clause_no: str, quote: str) -> int:
    cid = _contract_id_by_no(contract_no)
    admin_id = int(execute_sql("SELECT id FROM users WHERE role = 'ADMIN' LIMIT 1")[0]["id"])
    execute_sql(
        "DELETE FROM contract_terms WHERE contract_id = %(cid)s AND term_type = %(tt)s",
        {"cid": cid, "tt": term_type},
    )
    return int(
        execute_sql(
            """INSERT INTO contract_terms
                 (contract_id, term_type, value_num, unit, clause_no, source_quote,
                  extracted_by, status, confirmed_by, confirmed_at)
               VALUES
                 (%(cid)s, %(tt)s, %(val)s, %(u)s, %(cl)s, %(q)s,
                  'LLM', 'CONFIRMED', %(uid)s, now())
               RETURNING id""",
            {"cid": cid, "tt": term_type, "val": value_num, "u": unit, "cl": clause_no, "q": quote, "uid": admin_id},
        )[0]["id"]
    )


def test_effective_terms_amendment():
    """
    6. Hiệu lực phụ lục theo as_of:
    - SUP_FOOD_BAL: 2016-05-22 -> LEAD_TIME_DAYS=5 (từ phụ lục); 2016-02-15 -> 7.
    - SUP_HOBB_FAST: 2016-05-22 -> PAYMENT_DAYS=30; 2016-07-01 -> 45.
    - SUP_HOUS_CHEAP: 2016-05-22 -> không có điều khoản nào (HĐ hết hạn 31/03/2016).
    """
    _seed_confirmed_term("HĐ-2016/FOOD-BAL", "LEAD_TIME_DAYS", 7, "ngày", "4.1", "Thời gian giao hàng không quá 7 ngày")
    _seed_confirmed_term("PL-SĐ01/HĐ-2016/FOOD-BAL", "LEAD_TIME_DAYS", 5, "ngày", "4.1", "Thời gian giao hàng không quá 5 ngày")
    _seed_confirmed_term("HĐ-2016/HOBB-FAST", "PAYMENT_DAYS", 30, "ngày", "6.1", "thanh toán bằng chuyển khoản trong vòng 30 ngày")
    _seed_confirmed_term("PL-SĐ01/HĐ-2016/HOBB-FAST", "PAYMENT_DAYS", 45, "ngày", "6.1", "thanh toán bằng chuyển khoản trong vòng 45 ngày")
    _seed_confirmed_term("HĐ-2015/HOUS-CHEAP", "LEAD_TIME_DAYS", 12, "ngày", "4.1", "Thời gian giao hàng không quá 12 ngày")

    client = TestClient(app)
    hdr = _auth_headers("VIEWER")

    sid_food_bal = _supplier_id_by_code("SUP_FOOD_BAL")
    r_fb_may = client.get(f"/api/suppliers/{sid_food_bal}/effective-terms?as_of=2016-05-22", headers=hdr)
    assert r_fb_may.status_code == 200
    lt_may = next(t for t in r_fb_may.json()["terms"] if t["term_type"] == "LEAD_TIME_DAYS")
    assert lt_may["value_num"] == 5 and lt_may["contract_no"] == "PL-SĐ01/HĐ-2016/FOOD-BAL"

    r_fb_feb = client.get(f"/api/suppliers/{sid_food_bal}/effective-terms?as_of=2016-02-15", headers=hdr)
    assert r_fb_feb.status_code == 200
    lt_feb = next(t for t in r_fb_feb.json()["terms"] if t["term_type"] == "LEAD_TIME_DAYS")
    assert lt_feb["value_num"] == 7 and lt_feb["contract_no"] == "HĐ-2016/FOOD-BAL"

    sid_hobb_fast = _supplier_id_by_code("SUP_HOBB_FAST")
    r_hf_may = client.get(f"/api/suppliers/{sid_hobb_fast}/effective-terms?as_of=2016-05-22", headers=hdr)
    pay_may = next(t for t in r_hf_may.json()["terms"] if t["term_type"] == "PAYMENT_DAYS")
    assert pay_may["value_num"] == 30 and pay_may["contract_no"] == "HĐ-2016/HOBB-FAST"

    r_hf_jul = client.get(f"/api/suppliers/{sid_hobb_fast}/effective-terms?as_of=2016-07-01", headers=hdr)
    pay_jul = next(t for t in r_hf_jul.json()["terms"] if t["term_type"] == "PAYMENT_DAYS")
    assert pay_jul["value_num"] == 45 and pay_jul["contract_no"] == "PL-SĐ01/HĐ-2016/HOBB-FAST"

    sid_hous_cheap = _supplier_id_by_code("SUP_HOUS_CHEAP")
    r_hc_may = client.get(f"/api/suppliers/{sid_hous_cheap}/effective-terms?as_of=2016-05-22", headers=hdr)
    assert r_hc_may.status_code == 200
    assert r_hc_may.json()["terms"] == []


def test_effective_terms_only_confirmed():
    """7. effective-terms chỉ trả CONFIRMED (bỏ PENDING/REJECTED); confirm-all ghi nhật ký từng điều khoản."""
    client = TestClient(app)
    cid = _contract_id_by_no("HĐ-2016/HOUS-FAST")
    sid = _supplier_id_by_code("SUP_HOUS_FAST")
    execute_sql("DELETE FROM contract_terms WHERE contract_id = %(cid)s", {"cid": cid})

    t1 = int(execute_sql(
        """INSERT INTO contract_terms (contract_id, term_type, value_num, unit, clause_no, source_quote, extracted_by, status)
           VALUES (%(cid)s, 'RETURN_DAYS', 7, 'ngày', '5.2', 'đổi trong vòng 7 ngày', 'LLM', 'PENDING') RETURNING id""",
        {"cid": cid},
    )[0]["id"])
    t2 = int(execute_sql(
        """INSERT INTO contract_terms (contract_id, term_type, value_num, unit, clause_no, source_quote, extracted_by, status)
           VALUES (%(cid)s, 'NOTICE_DAYS', 30, 'ngày', '8.2', 'thông báo bằng văn bản trước 30 ngày', 'LLM', 'PENDING') RETURNING id""",
        {"cid": cid},
    )[0]["id"])
    execute_sql(
        """INSERT INTO contract_terms (contract_id, term_type, value_num, unit, clause_no, source_quote, extracted_by, status)
           VALUES (%(cid)s, 'MOQ', 20, 'đv', '3.1', 'MOQ là 20 đơn vị', 'LLM', 'REJECTED')""",
        {"cid": cid},
    )

    hdr_v = _auth_headers("VIEWER")
    r_before = client.get(f"/api/suppliers/{sid}/effective-terms?as_of=2016-05-22", headers=hdr_v)
    assert r_before.status_code == 200 and r_before.json()["terms"] == []

    # confirm-all xác nhận cả t1 và t2 và ghi audit_logs cho TỪNG điều khoản
    r_all = client.post(f"/api/contracts/{cid}/terms/confirm-all", headers=_auth_headers("MANAGER"))
    assert r_all.status_code == 200
    assert r_all.json()["confirmed_count"] == 2
    assert set(r_all.json()["confirmed_ids"]) == {t1, t2}

    audits = execute_sql(
        """SELECT entity_id FROM audit_logs
           WHERE entity = 'contract_terms' AND action = 'CONFIRM_CONTRACT_TERM'
             AND entity_id = ANY(%(ids)s)""",
        {"ids": [t1, t2]},
    )
    assert {int(a["entity_id"]) for a in audits} == {t1, t2}

    r_after = client.get(f"/api/suppliers/{sid}/effective-terms?as_of=2016-05-22", headers=hdr_v)
    types_after = {t["term_type"] for t in r_after.json()["terms"]}
    assert types_after == {"RETURN_DAYS", "NOTICE_DAYS"}


# ==============================================================================
# B5 (8): Các test Phần 0 (0.1, 0.2, 0.3)
# ==============================================================================

def test_part0_1_sufficient_stock_reason_p2():
    """8a (Phần 0.1). Số của P2 (net=66 < order_up_to=81.9, ROP=11.4, NONE) không viết 'đã đủ', ghi trên ngưỡng 1,5 × ROP = 17,1 đv."""
    p2_rk = {
        "risk_type": "NONE",
        "risk_level": "NONE",
        "recommended_qty": 0,
        "net_inventory": 66,
        "on_hand": 66,
        "on_order": 0,
        "reorder_point": 11.4,
        "order_up_to": 81.9,
        "days_of_cover": 26.2,
    }
    reason = format_sufficient_stock_reason(p2_rk)
    assert reason == "tổng tồn 66 đv vẫn trên ngưỡng cảnh báo (1,5 × ROP = 17,1 đv)"
    assert "đã đủ" not in reason
    assert "chưa cần đặt" not in reason

    # Nhánh tổng tồn >= mức cần có giữ nguyên câu cũ
    full_rk = {
        "risk_type": "SHORTAGE",
        "risk_level": "MEDIUM",
        "recommended_qty": 0,
        "net_inventory": 104,
        "on_hand": 4,
        "on_order": 100,
        "reorder_point": 20.0,
        "order_up_to": 60.4,
        "days_of_cover": 2.2,
        "qty_note": "Không cần đặt thêm",
    }
    reason_full = format_sufficient_stock_reason(full_rk)
    assert "tổng tồn 104 đv (gồm 100 đv đang về) đã đủ so với mức cần có 60,4 đv" in (reason_full or "")


def test_part0_2_k11_and_a16_fallback(monkeypatch):
    """8b (Phần 0.2). K11 bắt lỗi chỉ trích phụ lục sửa khoản khác (4.1) khi dk_1 (3.2) đã có topic_hits; viết lại 1 lần rồi dùng dk_1."""
    a16_prompt = "NCC cân bằng (FOODS) phải xác nhận đơn hàng trong bao lâu?"
    fake_a16 = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "supplier": {"id": 2, "code": "SUP_FOOD_BAL", "name": "NCC cân bằng (FOODS)"},
        "topic_terms": ["xac nhan", "nhan don"],
        "topic_covered": True,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 276,
                "contract_id": 2,
                "contract_no": "HĐ-2016/FOOD-BAL",
                "doc_type": "CONTRACT",
                "clause_ref": "Điều 3 · Khoản 3.2",
                "clause_no": "3.2",
                "page_start": 1,
                "effective_from": "2016-01-01",
                "text": "Khoản 3.2. Bên A gửi đơn đặt hàng qua hệ thống hoặc email; Bên B xác nhận trong vòng 24 giờ.",
                "topic_hits": ["xac nhan"],
            },
            {
                "label": "dk_2",
                "chunk_id": 266,
                "contract_id": 11,
                "contract_no": "PL-SĐ01/HĐ-2016/FOOD-BAL",
                "doc_type": "AMENDMENT",
                "clause_ref": "Điều 1 · Khoản 1.1 (sửa Khoản 4.1)",
                "clause_no": "1.1",
                "page_start": 1,
                "effective_from": "2016-03-01",
                "supersedes": {"contract_no": "HĐ-2016/FOOD-BAL", "clause_no": "4.1"},
                "text": "1.1. Khoản 4.1 Điều 4 của Hợp đồng số HĐ-2016/FOOD-BAL được sửa đổi như sau: Thời gian giao hàng không quá 5 ngày kể từ ngày Bên B xác nhận đơn.",
                "topic_hits": ["xac nhan", "nhan don"],
            },
        ],
        "amendment_changes": [
            {
                "contract_no": "PL-SĐ01/HĐ-2016/FOOD-BAL",
                "effective_from": "2016-03-01",
                "is_effective": True,
                "target_clause_no": "4.1",
                "new_text": "Thời gian giao hàng không quá 5 ngày kể từ ngày Bên B xác nhận đơn.",
            }
        ],
    }

    slots, _ = build_contract_slots(fake_a16)
    _, user_msg = build_contract_prompt_instruction(fake_a16, slots, a16_prompt)
    # Câu hỏi không hỏi phụ lục và dk_1 là hợp đồng gốc -> không nhồi khối tóm tắt phụ lục gây nhiễu
    assert "Tóm tắt phụ lục sửa đổi" not in user_msg

    bad_ans = "Theo {dk_2.nguon}, NCC cân bằng (FOODS) phải xác nhận đơn hàng trong vòng 5 ngày kể từ ngày Bên B xác nhận đơn."
    errs, is_nf = validate_contract_answer(bad_ans, fake_a16, slots, user_prompt=a16_prompt)
    assert is_nf is False
    assert any(e.startswith("K11:") for e in errs), errs

    # End-to-end: cố chấp trích dk_2 cả 2 lần -> viết lại 1 lần rồi fallback sang dk_1 (24 giờ)
    monkeypatch.setattr(
        "backend.agent.orchestrator.execute_tool",
        lambda name, arguments, context=None: json.dumps(fake_a16, ensure_ascii=False),
    )

    def stubborn(call_idx: int, payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        if call_idx == 1:
            return _tool_call_response("tc1", "search_contract_clauses", {"query": a16_prompt})
        return _text_resp(bad_ans, cid=f"bad-{call_idx}")

    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(stubborn) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent(a16_prompt, user_id=uid, user_role="MANAGER")

    assert res["final_answer_rewrites"] == 1
    assert res["final_answer_source"] == "SERVER_TEMPLATE"
    assert "24 giờ" in (res["final_answer"] or "")
    assert "Điều 3, khoản 3.2" in (res["final_answer"] or "")


def test_part0_3_strip_edge_prepositions():
    """8c (Phần 0.3). V20 bỏ giới từ 'về' ở đầu -> «bảo vệ môi trường»; bỏ 'của', 'cho', 'với' ở đầu/cuối."""
    v20_prompt = "NCC giá rẻ (HOBBIES) có cam kết gì về bảo vệ môi trường không?"
    topic = _extract_accented_topic(v20_prompt, ["ve bao", "bao ve", "ve moi", "moi truong"])
    assert topic == "bảo vệ môi trường"

    nf = build_contract_not_found_answer(
        {
            "reason": "NO_RELEVANT_CLAUSE",
            "as_of": "2016-05-22",
            "supplier": {"name": "NCC giá rẻ (HOBBIES)"},
            "topic_terms": ["ve bao", "bao ve", "ve moi", "moi truong"],
        },
        user_prompt=v20_prompt,
    )
    assert "«bảo vệ môi trường»" in nf
    assert "«về " not in nf

    assert _extract_accented_topic("Quy định của bảo hành cho sản phẩm với", ["cua bao hanh cho"]) == "bảo hành"


# ==============================================================================
# B5 (9): Test cần Qwen (@pytest.mark.llm)
# ==============================================================================

@pytest.mark.llm
def test_llm_extract_food_fast():
    """9. Rút HĐ-2016/FOOD-FAST bằng Qwen: ra đúng 10 loại điều khoản theo answer_key.json."""
    if not _ollama_ok():
        pytest.skip("Ollama chưa chạy.")

    cid = _contract_id_by_no("HĐ-2016/FOOD-FAST")
    res = extract_terms_for_contract(cid, use_llm=True, save=False)
    assert res["status"] == "OK"

    exp_map = build_expected_terms_from_answer_key(DEFAULT_ANSWER_KEY)["HĐ-2016/FOOD-FAST"]
    got_llm = [t for t in res["terms"] if t["extracted_by"] == "LLM"]
    got_rule = [t for t in res["terms"] if t["extracted_by"] == "RULE"]

    # 12 dòng PRICE_CEILING (RULE)
    assert len(got_rule) == 12

    # Đủ 10 loại điều khoản LLM (11 dòng gồm 2 bậc DISCOUNT_TIER)
    got_types = {t["term_type"] for t in got_llm}
    exp_types = {t["term_type"] for t in exp_map["LLM"]}
    assert len(exp_types) == 10
    assert got_types == exp_types, f"Thiếu/thừa loại: got={got_types} exp={exp_types}"

    got_by_key = {
        (t["term_type"], int(t.get("min_qty") or 0)): (Decimal(str(t["value_num"])), t["unit"])
        for t in got_llm
    }
    for et in exp_map["LLM"]:
        k = (et["term_type"], int(et.get("min_qty") or 0))
        assert k in got_by_key, f"Thiếu {k} trong {got_by_key}"
        got_v, got_u = got_by_key[k]
        assert got_v == Decimal(str(et["value_num"])) and got_u == et["unit"], f"Sai {k}: got={(got_v, got_u)} exp={et}"
