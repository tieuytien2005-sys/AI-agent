"""Tests Fix 15 (B1–B3): 5 test không cần mô hình + 1 test @pytest.mark.embed."""
from __future__ import annotations

import pytest

from backend.agent.answer_slots import (
    build_contract_slots,
    cap_rate_conflicts,
    extract_citations,
    validate_answer_echo,
    validate_contract_answer,
    validate_paragraph_lowercase,
)
from backend.agent.orchestrator import has_contract_intent
from backend.core.contract_search import search_contract_clauses
from backend.core.embeddings import is_embed_available


def test_answer_echo():
    """B2: Dòng đầu câu trả lời 14C nguyên văn trùng >= 8 từ liên tiếp với câu hỏi -> ANSWER_ECHO."""
    prompt_14c = (
        "Giải thích tại sao trong trường hợp cấp bách cần chọn NCC giao nhanh "
        "thay vì NCC giá rẻ cho mặt hàng FOODS_3_795 tại CA_1."
    )
    ans_14c_bad = (
        "Giải thích tại sao trong trường hợp cấp bách cần chọn NCC giao nhanh "
        "thay vì NCC giá rẻ cho mặt hàng FOODS_3_795 tại CA_1:\n\n"
        "dự kiến hết hàng 22/05/2016 NCC giao nhanh (FOODS) về 25/05/2016; "
        "NCC cân bằng (FOODS), đơn giá thấp nhất, về 29/05/2016."
    )
    errs = validate_answer_echo(ans_14c_bad, prompt_14c)
    assert any(e.startswith("ANSWER_ECHO:") for e in errs), errs

    ans_ok = (
        "FOODS_3_795 tại CA_1 chỉ còn 1 đv, dự kiến hết hàng 22/05/2016. "
        "NCC giao nhanh (FOODS) về 25/05/2016, sớm hơn 4 ngày so với NCC cân bằng (FOODS)."
    )
    assert validate_answer_echo(ans_ok, prompt_14c) == []


def test_paragraph_lowercase():
    """B2: Có dòng/đoạn sau '\\n' mở đầu bằng chữ thường -> PARAGRAPH_LOWERCASE."""
    bad = "FOODS_3_795 tại CA_1:\n\ndự kiến hết hàng 22/05/2016 NCC giao nhanh (FOODS) về 25/05/2016."
    errs = validate_paragraph_lowercase(bad)
    assert any(e.startswith("PARAGRAPH_LOWERCASE:") for e in errs), errs

    ok = "FOODS_3_795 tại CA_1 chỉ còn 1 đv.\n\nNCC giao nhanh (FOODS) về 25/05/2016."
    assert validate_paragraph_lowercase(ok) == []


def test_k9_cap_vs_rate():
    """B3.4: Câu H13 nguyên văn vi phạm K9; câu 'tối đa 10%' không vi phạm."""
    clause_12 = (
        "1.2. Khoản 7.1 Điều 7 của Hợp đồng số HĐ-2016/FOOD-BAL được sửa đổi như sau: "
        "Giao hàng trễ: Bên B chịu phạt 1% giá trị phần hàng giao trễ cho mỗi ngày trễ, "
        "tổng mức phạt không quá 10% giá trị đơn hàng."
    )
    res = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "topic_terms": ["trễ", "phạt", "tối đa"],
        "topic_covered": True,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 202,
                "contract_id": 11,
                "contract_no": "PL-SĐ01/HĐ-2016/FOOD-BAL",
                "doc_type": "AMENDMENT",
                "clause_ref": "Điều 1 · Khoản 1.2 (sửa Khoản 7.1)",
                "clause_no": "1.2",
                "page_start": 1,
                "effective_from": "2016-03-01",
                "text": clause_12,
                "topic_hits": ["trễ", "phạt", "tối đa"],
            }
        ],
    }
    slots, _ = build_contract_slots(res)

    h13_bad = (
        "Theo {dk_1.nguon}, hiện nay NCC cân bằng (FOODS) giao trễ bị phạt tối đa 1% "
        "giá trị phần hàng giao trễ cho mỗi ngày trễ."
    )
    assert cap_rate_conflicts(h13_bad, [clause_12]) != []
    errs_bad, _ = validate_contract_answer(h13_bad, res, slots)
    assert any(e.startswith("K9:") for e in errs_bad), errs_bad

    h13_ok = (
        "Theo {dk_1.nguon}, hiện nay NCC cân bằng (FOODS) giao trễ bị phạt 1% mỗi ngày trễ, "
        "tối đa 10% giá trị đơn hàng."
    )
    assert cap_rate_conflicts(h13_ok, [clause_12]) == []
    errs_ok, _ = validate_contract_answer(h13_ok, res, slots)
    assert errs_ok == [], errs_ok


def test_contract_intent_no_sku():
    """B3.1: H02 và H06 nguyên văn là câu hỏi hợp đồng; G05 nguyên văn không phải."""
    h02 = "Đơn giá của NCC giá rẻ (HOBBIES) có tính luôn phí chở hàng tới kho không?"
    h06 = "Khi nhận hàng của NCC giao chậm (FOODS), bên mua kiểm tra những gì?"
    g05 = "cho mình xin dự báo tuần sau của foods_2_347 ở tx1"

    assert has_contract_intent(h02) is True
    assert has_contract_intent(h06) is True
    assert has_contract_intent(g05) is False


def test_citations_fields():
    """B1: citations thêm doc_type và effective_from, giữ nguyên toàn bộ field cũ."""
    res = {
        "found": True,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 101,
                "contract_id": 1,
                "contract_no": "HĐ-2016/FOOD-FAST",
                "doc_type": "CONTRACT",
                "effective_from": "2016-01-01",
                "clause_ref": "Điều 7 · Khoản 7.1",
                "page_start": 3,
                "text": "Khoản 7.1.",
            },
            {
                "label": "dk_2",
                "chunk_id": 202,
                "contract_id": 11,
                "contract_no": "PL-SĐ01/HĐ-2016/FOOD-BAL",
                "doc_type": "AMENDMENT",
                "effective_from": "2016-03-01",
                "clause_ref": "Điều 1 · Khoản 1.2",
                "page_start": 1,
                "text": "1.2.",
            },
        ],
    }
    _, by_lbl = build_contract_slots(res)
    cits = extract_citations(["dk_1.nguon", "dk_2.nguon"], by_lbl)
    assert len(cits) == 2
    assert cits[0]["doc_type"] == "CONTRACT"
    assert cits[0]["effective_from"] == "2016-01-01"
    assert cits[0]["contract_no"] == "HĐ-2016/FOOD-FAST"
    assert cits[0]["chunk_id"] == 101
    assert cits[1]["doc_type"] == "AMENDMENT"
    assert cits[1]["effective_from"] == "2016-03-01"
    assert cits[1]["contract_no"] == "PL-SĐ01/HĐ-2016/FOOD-BAL"


@pytest.mark.embed
def test_tsquery_or():
    """B3.2: Tìm 'gặp bão lụt' với NCC giao nhanh (HOBBIES) ra khoản 9.1 trong top 5."""
    res = search_contract_clauses(
        "Gặp bão lụt thì NCC giao nhanh (HOBBIES) phải báo cho bên mua trong mấy ngày?",
        supplier="NCC giao nhanh (HOBBIES)",
        as_of="2016-05-22",
        top_k=5,
    )
    assert res["found"] is True, res
    clauses = res.get("clauses") or []
    assert any(
        c.get("contract_no") == "HĐ-2016/HOBB-FAST" and c.get("clause_no") == "9.1"
        for c in clauses[:5]
    ), [(c.get("contract_no"), c.get("clause_no"), c.get("score_vector"), c.get("score_keyword")) for c in clauses]
