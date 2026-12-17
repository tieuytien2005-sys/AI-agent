"""Unit tests cho PROMPT FIX 4E (E1–E5 + cách chấm E6, không gọi mô hình LLM)."""
from __future__ import annotations

import asyncio
import datetime as dt

import pytest

from backend.agent.answer_slots import (
    build_contract_compare_unsupported_answer,
    build_contract_list_answer,
    build_contract_not_found_answer,
    build_contract_overview_answer,
    ensure_contract_status_prefix,
)
from backend.agent.orchestrator import has_contract_intent, sanitize_contract_tool_args
from backend.agent.tools.contract_clauses import (
    CONTRACT_EXPIRING_SOON_DAYS,
    _detect_contract_list_filter,
    _has_explicit_date_or_year,
    _is_contract_compare_query,
    _is_contract_list_query,
    _is_contract_overview_query,
    extract_topic_terms,
    find_contract_in_text,
)
from backend.scripts.eval_contract_qa import grade_contract_qa_item

_SAMPLE_CONTRACTS = [
    {
        "id": 1,
        "contract_no": "HĐ-2016/FOOD-FAST",
        "doc_type": "CONTRACT",
        "parent_contract_id": None,
        "supplier_id": 1,
        "supplier_code": "SUP_FOOD_FAST",
        "supplier_name": "NCC giao nhanh (FOODS)",
        "effective_from": dt.date(2016, 1, 1),
        "effective_to": dt.date(2016, 12, 31),
    },
    {
        "id": 2,
        "contract_no": "HĐ-2016/FOOD-BAL",
        "doc_type": "CONTRACT",
        "parent_contract_id": None,
        "supplier_id": 2,
        "supplier_code": "SUP_FOOD_BAL",
        "supplier_name": "NCC cân bằng (FOODS)",
        "effective_from": dt.date(2016, 1, 1),
        "effective_to": dt.date(2016, 12, 31),
    },
    {
        "id": 5,
        "contract_no": "HĐ-2016/HOUS-BAL",
        "doc_type": "CONTRACT",
        "parent_contract_id": None,
        "supplier_id": 5,
        "supplier_code": "SUP_HOUS_BAL",
        "supplier_name": "NCC cân bằng (HOUSEHOLD)",
        "effective_from": dt.date(2016, 1, 1),
        "effective_to": dt.date(2016, 12, 31),
    },
    {
        "id": 8,
        "contract_no": "HĐ-2016/HOBB-BAL",
        "doc_type": "CONTRACT",
        "parent_contract_id": None,
        "supplier_id": 8,
        "supplier_code": "SUP_HOBB_BAL",
        "supplier_name": "NCC cân bằng (HOBBIES)",
        "effective_from": dt.date(2016, 1, 1),
        "effective_to": dt.date(2016, 12, 31),
    },
    {
        "id": 10,
        "contract_no": "HĐ-2015/FOOD-FAST",
        "doc_type": "CONTRACT",
        "parent_contract_id": None,
        "supplier_id": 1,
        "supplier_code": "SUP_FOOD_FAST",
        "supplier_name": "NCC giao nhanh (FOODS)",
        "effective_from": dt.date(2015, 1, 1),
        "effective_to": dt.date(2015, 12, 31),
    },
    {
        "id": 11,
        "contract_no": "PL-SĐ01/HĐ-2016/FOOD-BAL",
        "doc_type": "AMENDMENT",
        "parent_contract_id": 2,
        "supplier_id": 2,
        "supplier_code": "SUP_FOOD_BAL",
        "supplier_name": "NCC cân bằng (FOODS)",
        "effective_from": dt.date(2016, 3, 1),
        "effective_to": dt.date(2016, 12, 31),
    },
]


def test_e1_contract_no_recognition_variants_and_longest_match():
    """E1.1: Nhận diện biến thể có/không dấu, hoa/thường, dấu '-', '/', khoảng trắng; ưu tiên phụ lục dài hơn."""
    for q in (
        "các điều khoản của hợp đồng HĐ-2016/FOOD-FAST",
        "HD-2016/FOOD-FAST",
        "hd 2016 food fast",
        "HĐ 2016/FOOD-FAST",
    ):
        matched, unk = find_contract_in_text(q, known_contracts=_SAMPLE_CONTRACTS)
        assert matched is not None and matched["contract_no"] == "HĐ-2016/FOOD-FAST", q
        assert unk is None

    # Phụ lục chứa số HĐ gốc -> phải ưu tiên số dài nhất (phụ lục)
    matched_pl, unk_pl = find_contract_in_text(
        "Tổng quan pl sd01 hd 2016 food bal", known_contracts=_SAMPLE_CONTRACTS
    )
    assert matched_pl is not None and matched_pl["contract_no"] == "PL-SĐ01/HĐ-2016/FOOD-BAL"
    assert unk_pl is None

    # Số hợp đồng không có trong DB -> unknown_contract_no
    m_unk, u_code = find_contract_in_text(
        "HĐ-2017/FOOD-FAST quy định thời gian giao hàng bao nhiêu ngày?",
        known_contracts=_SAMPLE_CONTRACTS,
    )
    assert m_unk is None and u_code == "HĐ-2017/FOOD-FAST"

    nf_msg = build_contract_not_found_answer(
        {"reason": "CONTRACT_NOT_FOUND", "contract_no_query": "HĐ-2017/FOOD-FAST", "as_of": "2016-05-22"}
    )
    assert nf_msg == "Không có hợp đồng số «HĐ-2017/FOOD-FAST» trong hệ thống."


def test_e1_extract_topic_terms_strips_contract_no_and_preserves_safety_topics():
    """E1.2: Số hợp đồng bị loại trước khi tách chủ đề; khái niệm ngoài hợp đồng vẫn được giữ để K5 chặn."""
    assert (
        extract_topic_terms(
            "Các điều khoản của hợp đồng HĐ-2016/FOOD-FAST",
            known_contracts=_SAMPLE_CONTRACTS,
        )
        == []
    )
    terms_pen = extract_topic_terms(
        "HĐ-2016/HOUS-BAL phạt giao trễ tối đa bao nhiêu?",
        known_contracts=_SAMPLE_CONTRACTS,
    )
    assert "phạt" in terms_pen and ("trễ" in terms_pen or "giao trễ" in terms_pen) and "tối đa" in terms_pen
    assert not any("hous" in t or "bal" in t or "hđ" in t for t in terms_pen)

    terms_ins = extract_topic_terms(
        "HĐ-2016/FOOD-FAST có điều khoản bảo hiểm không?",
        known_contracts=_SAMPLE_CONTRACTS,
    )
    assert "bảo hiểm" in terms_ins
    assert not any("food" in t or "fast" in t for t in terms_ins)


def test_e1_expired_contract_status_prefix_and_contract_intent():
    """E1.3: Hợp đồng hết hạn được gắn tiền tố tình trạng; câu chỉ có số HĐ không dấu vẫn nhận contract_intent."""
    res_exp = {
        "as_of": "2016-05-22",
        "target_contract": {
            "contract_no": "HĐ-2015/FOOD-FAST",
            "status": "EXPIRED",
            "effective_from": "2015-01-01",
            "effective_to": "2015-12-31",
        },
    }
    ans = ensure_contract_status_prefix("Theo Điều 7, khoản 7.1, mức phạt là 0,3%/ngày.", res_exp)
    assert ans.startswith("HĐ-2015/FOOD-FAST đã hết hiệu lực ngày 31/12/2015. ")
    # Không lặp lại nếu câu trả lời đã nêu tình trạng
    assert ensure_contract_status_prefix(ans, res_exp) == ans

    assert has_contract_intent("noi dung hd 2016 hobb bal") is True
    assert has_contract_intent("HĐ-2017/FOOD-FAST quy định thời gian giao hàng bao nhiêu ngày?") is True


def test_e2_overview_detection_and_template():
    """E2: Nhận diện đúng câu tổng quan (không ăn nhầm A01/B08/F13) và dựng mẫu tổng quan kèm trích dẫn hợp đồng."""
    assert _is_contract_overview_query(
        "Các điều khoản của hợp đồng HĐ-2016/FOOD-FAST",
        matched_contract=_SAMPLE_CONTRACTS[0],
        supplier_val="NCC giao nhanh (FOODS)",
        supplier_name="NCC giao nhanh (FOODS)",
        known_contracts=_SAMPLE_CONTRACTS,
    )
    assert _is_contract_overview_query(
        "noi dung hd 2016 hobb bal",
        matched_contract=_SAMPLE_CONTRACTS[3],
        supplier_val="NCC cân bằng (HOBBIES)",
        supplier_name="NCC cân bằng (HOBBIES)",
        known_contracts=_SAMPLE_CONTRACTS,
    )
    assert _is_contract_overview_query(
        "Tổng quan phụ lục PL-SĐ01/HĐ-2016/FOOD-BAL",
        matched_contract=_SAMPLE_CONTRACTS[5],
        supplier_val="NCC cân bằng (FOODS)",
        supplier_name="NCC cân bằng (FOODS)",
        known_contracts=_SAMPLE_CONTRACTS,
    )
    assert _is_contract_overview_query(
        "Hợp đồng NCC giá rẻ (HOBBIES) gồm những gì?",
        matched_contract=None,
        supplier_val="NCC giá rẻ (HOBBIES)",
        supplier_name="NCC giá rẻ (HOBBIES)",
        known_contracts=_SAMPLE_CONTRACTS,
    )

    # Không ăn nhầm câu hỏi điều khoản cụ thể (A01, B08, F13)
    assert not _is_contract_overview_query(
        "Hợp đồng với NCC giao nhanh (FOODS) quy định giao hàng trong bao nhiêu ngày?",
        matched_contract=None,
        supplier_val="NCC giao nhanh (FOODS)",
        supplier_name="NCC giao nhanh (FOODS)",
        known_contracts=_SAMPLE_CONTRACTS,
    )
    assert not _is_contract_overview_query(
        "Phụ lục sửa đổi của hợp đồng NCC cân bằng (FOODS) thay đổi những gì?",
        matched_contract=None,
        supplier_val="NCC cân bằng (FOODS)",
        supplier_name="NCC cân bằng (FOODS)",
        known_contracts=_SAMPLE_CONTRACTS,
    )
    assert not _is_contract_overview_query(
        "HĐ-2016/FOOD-FAST có điều khoản bảo hiểm không?",
        matched_contract=_SAMPLE_CONTRACTS[0],
        supplier_val="NCC giao nhanh (FOODS)",
        supplier_name="NCC giao nhanh (FOODS)",
        known_contracts=_SAMPLE_CONTRACTS,
    )

    ov_res = {
        "as_of": "2016-05-22",
        "mode": "CONTRACT_OVERVIEW",
        "contract_overview": {
            "contract_id": 1,
            "contract_no": "HĐ-2016/FOOD-FAST",
            "doc_type": "CONTRACT",
            "supplier_name": "NCC giao nhanh (FOODS)",
            "effective_from": "2016-01-01",
            "effective_to": "2016-12-31",
            "status": "ACTIVE",
            "articles": [{"article_no": i, "heading": f"Điều {i}. Mục {i}"} for i in range(1, 11)],
            "appendix_sku_count": 12,
            "amendments": [],
        },
    }
    txt, cits = build_contract_overview_answer(ov_res)
    assert "HĐ-2016/FOOD-FAST" in txt and "10 điều" in txt and "12 mã hàng" in txt and "còn hiệu lực" in txt
    assert "%" not in txt
    assert len(cits) == 1 and cits[0]["contract_no"] == "HĐ-2016/FOOD-FAST"


def test_e3_list_filters_templates_and_compare_scope():
    """E3: Hằng số 90 ngày, bộ lọc từ khóa, mẫu danh sách và mẫu hướng dẫn phạm vi cho câu so sánh."""
    assert CONTRACT_EXPIRING_SOON_DAYS == 90
    assert _is_contract_list_query("Tổng hợp các hợp đồng hiện có")
    assert _is_contract_list_query("Các hợp đồng nào đã hết hiệu lực?")
    assert _is_contract_list_query("Hợp đồng nào sắp hết hạn?")
    assert _detect_contract_list_filter("Tổng hợp các hợp đồng") == "ALL"
    assert _detect_contract_list_filter("Các hợp đồng nào đã hết hiệu lực?") == "EXPIRED"
    assert _detect_contract_list_filter("Hợp đồng nào đang hiệu lực?") == "ACTIVE"
    assert _detect_contract_list_filter("Hợp đồng nào gần hết hạn?") == "EXPIRING_SOON"

    assert _is_contract_compare_query("Hợp đồng nào phạt giao trễ cao nhất?")
    cmp_msg = build_contract_compare_unsupported_answer()
    assert "từng NCC" in cmp_msg and "từng hợp đồng" in cmp_msg
    assert "Không tìm thấy điều khoản" not in cmp_msg

    # Danh sách sắp hết hạn rỗng tại 22/05/2016
    empty_exp = build_contract_list_answer({
        "as_of": "2016-05-22",
        "mode": "CONTRACT_LIST",
        "contract_list": {
            "filter": "EXPIRING_SOON",
            "expiring_soon_days": 90,
            "active_count": 8,
            "soonest_active_expiry": "2016-12-31",
            "soonest_active_days_remaining": 223,
            "contracts": [],
        },
    })
    assert "90 ngày" in empty_exp and "22/05/2016" in empty_exp and "31/12/2016" in empty_exp


def test_e4_date_detection_ignores_contract_no_year_and_sanitizes_as_of():
    """E4: Năm trong số hợp đồng không bị coi là ngày xét; ngày/tháng/năm rõ ràng (V14, W14) được giữ nguyên."""
    assert _has_explicit_date_or_year("Các điều khoản của hợp đồng HĐ-2016/FOOD-FAST", known_contracts=_SAMPLE_CONTRACTS) is False
    assert _has_explicit_date_or_year("HĐ-2015/FOOD-FAST quy định phạt giao trễ bao nhiêu?", known_contracts=_SAMPLE_CONTRACTS) is False
    assert _has_explicit_date_or_year("Tháng 6/2015 NCC giao nhanh (FOODS) phải giao hàng trong mấy ngày?", known_contracts=_SAMPLE_CONTRACTS) is True
    assert _has_explicit_date_or_year("Năm 2015 NCC giao nhanh (FOODS) cam kết giao đúng hạn bao nhiêu phần trăm?", known_contracts=_SAMPLE_CONTRACTS) is True

    cleaned, overridden = sanitize_contract_tool_args(
        "search_contract_clauses",
        {"query": "HĐ-2016/FOOD-FAST", "supplier": "NCC FAST", "as_of": "2016-01-01"},
        "Các điều khoản của hợp đồng HĐ-2016/FOOD-FAST",
    )
    assert overridden is True and "as_of" not in cleaned

    cleaned_v14, overridden_v14 = sanitize_contract_tool_args(
        "search_contract_clauses",
        {"query": "Tháng 6/2015 giao hàng", "as_of": "2015-06-01"},
        "Tháng 6/2015 NCC giao nhanh (FOODS) phải giao hàng trong mấy ngày?",
    )
    assert overridden_v14 is False and cleaned_v14["as_of"] == "2015-06-01"


def test_e5_startup_preload_does_not_embed_and_survives_error(monkeypatch):
    """E5: Nạp sẵn bộ nhớ đệm lúc khởi động gọi DF + danh sách HĐ, không gọi embed_query, lỗi chỉ ghi log."""
    import backend.main as main_mod
    import backend.core.embeddings as emb_mod

    called = {"stats": 0, "contracts": 0}

    def fake_stats():
        called["stats"] += 1
        return {"acc_df": {"phạt": 10}}

    def fake_contracts():
        called["contracts"] += 1
        return list(_SAMPLE_CONTRACTS)

    def forbid_embed(*_a, **_kw):
        raise AssertionError("Không được gọi mô hình nhúng lúc khởi động!")

    monkeypatch.setattr(main_mod, "get_corpus_topic_stats", fake_stats)
    monkeypatch.setattr(main_mod, "get_known_contracts", fake_contracts)
    monkeypatch.setattr(emb_mod, "embed_query", forbid_embed)

    df_n, c_n = main_mod._preload_contract_caches_sync()
    assert called == {"stats": 1, "contracts": 1}
    assert df_n == 1 and c_n == len(_SAMPLE_CONTRACTS)

    # Nếu lỗi DB thì _preload_contract_caches_background vẫn không ném ngoại lệ
    monkeypatch.setattr(main_mod, "get_corpus_topic_stats", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    asyncio.run(main_mod._preload_contract_caches_background())


def test_e6_grader_for_overview_list_and_contract_not_found():
    """E6: Cách chấm câu tổng quan (đúng số HĐ/điều/tình trạng, không lộ số điều khoản), danh sách và CONTRACT_NOT_FOUND."""
    ov_res = {
        "found": True,
        "reason": None,
        "mode": "CONTRACT_OVERVIEW",
        "as_of": "2016-05-22",
        "contract_overview": {
            "contract_id": 1,
            "contract_no": "HĐ-2016/FOOD-FAST",
            "doc_type": "CONTRACT",
            "supplier_name": "NCC giao nhanh (FOODS)",
            "effective_from": "2016-01-01",
            "effective_to": "2016-12-31",
            "status": "ACTIVE",
            "articles": [{"article_no": i, "heading": f"Điều {i}. Mục {i}"} for i in range(1, 11)],
            "appendix_sku_count": 12,
            "amendments": [],
        },
    }
    q_ov = {
        "id": "F01",
        "group": "OV",
        "expect_mode": "CONTRACT_OVERVIEW",
        "expect_source": "SERVER_TEMPLATE",
        "expect_facts": ["HĐ-2016/FOOD-FAST", "10 điều", "12 mã hàng", "còn hiệu lực"],
        "forbid_facts": ["0,5%"],
    }
    good_ans, cits = build_contract_overview_answer(ov_res)
    n6_ok, _, _, _, fab = grade_contract_qa_item(q_ov, good_ans, "SERVER_TEMPLATE", cits, ov_res)
    assert n6_ok is True and fab == []

    # Lộ số điều khoản (vd phạt 0,5% hoặc MOQ 150) -> trượt!
    bad_ans = good_ans + " Mức phạt giao trễ 0,5% và MOQ 150."
    n6_bad, _, _, forbid_hits, fab_bad = grade_contract_qa_item(q_ov, bad_ans, "SERVER_TEMPLATE", cits, ov_res)
    assert n6_bad is False and ("0,5%" in forbid_hits) and ("num:150" in fab_bad)

    # CONTRACT_NOT_FOUND
    q_nf = {
        "id": "F08",
        "group": "E",
        "expect_found": False,
        "expect_reason": "CONTRACT_NOT_FOUND",
        "expect_facts": ["Không có hợp đồng số", "HĐ-2017/FOOD-FAST"],
        "forbid_any_number": True,
    }
    nf_res = {"found": False, "reason": "CONTRACT_NOT_FOUND", "contract_no_query": "HĐ-2017/FOOD-FAST", "as_of": "2016-05-22"}
    nf_ans = build_contract_not_found_answer(nf_res)
    n6_nf, n5_nf, _, _, fab_nf = grade_contract_qa_item(q_nf, nf_ans, "SERVER_NOT_FOUND", [], nf_res)
    assert n6_nf is True and n5_nf is True and fab_nf == []


def test_e1_to_e3_tool_db_integration():
    """Kiểm tra trực tiếp search_contract_clauses trên DB test (không cần LLM/embedding)."""
    from backend.agent.tools.contract_clauses import clear_known_contracts_cache, search_contract_clauses

    clear_known_contracts_cache()

    # 1. Tổng quan theo số hợp đồng (có supplier sai do mô hình tự đặt -> supplier_overridden_by_contract=True)
    r_ov = search_contract_clauses(
        query="HĐ-2016/FOOD-FAST",
        supplier="NCC FAST",
        as_of="2016-01-01",
        context={"user_prompt": "Các điều khoản của hợp đồng HĐ-2016/FOOD-FAST"},
    )
    assert r_ov["found"] is True and r_ov.get("mode") == "CONTRACT_OVERVIEW"
    assert r_ov.get("supplier_overridden_by_contract") is True
    assert r_ov["as_of"] == "2016-05-22"
    assert r_ov["contract_overview"]["contract_no"] == "HĐ-2016/FOOD-FAST"
    assert len(r_ov["contract_overview"]["articles"]) == 10
    assert r_ov["contract_overview"]["appendix_sku_count"] == 12

    # 2. Tổng quan phụ lục
    r_pl = search_contract_clauses(
        query="Tổng quan phụ lục PL-SĐ01/HĐ-2016/FOOD-BAL",
        context={"user_prompt": "Tổng quan phụ lục PL-SĐ01/HĐ-2016/FOOD-BAL"},
    )
    assert r_pl["found"] is True and r_pl.get("mode") == "CONTRACT_OVERVIEW"
    assert r_pl["contract_overview"]["contract_no"] == "PL-SĐ01/HĐ-2016/FOOD-BAL"
    assert len(r_pl["contract_overview"]["articles"]) == 2

    # 3. Tổng quan theo NCC không còn HĐ hiệu lực -> NO_ACTIVE_CONTRACT
    r_na = search_contract_clauses(
        query="Hợp đồng NCC giá rẻ (HOUSEHOLD) gồm những gì?",
        context={"user_prompt": "Hợp đồng NCC giá rẻ (HOUSEHOLD) gồm những gì?"},
    )
    assert r_na["found"] is False and r_na["reason"] == "NO_ACTIVE_CONTRACT"

    # 4. Số hợp đồng không tồn tại -> CONTRACT_NOT_FOUND
    r_nf = search_contract_clauses(
        query="HĐ-2017/FOOD-FAST quy định thời gian giao hàng bao nhiêu ngày?",
        context={"user_prompt": "HĐ-2017/FOOD-FAST quy định thời gian giao hàng bao nhiêu ngày?"},
    )
    assert r_nf["found"] is False and r_nf["reason"] == "CONTRACT_NOT_FOUND"

    # 5. Danh sách hợp đồng (tất cả / hết hiệu lực / sắp hết hạn) và so sánh nhiều hợp đồng
    r_all = search_contract_clauses(
        query="Tổng hợp các hợp đồng hiện có",
        context={"user_prompt": "Tổng hợp các hợp đồng hiện có"},
    )
    assert r_all["found"] is True and r_all.get("mode") == "CONTRACT_LIST"
    all_nos = {c["contract_no"] for c in r_all["contract_list"]["contracts"]}
    assert len(all_nos) >= 10
    assert {"HĐ-2016/FOOD-FAST", "HĐ-2015/FOOD-FAST", "HĐ-2015/HOUS-CHEAP"}.issubset(all_nos)

    r_exp = search_contract_clauses(
        query="Các hợp đồng nào đã hết hiệu lực?",
        context={"user_prompt": "Các hợp đồng nào đã hết hiệu lực?"},
    )
    exp_nos = {c["contract_no"] for c in r_exp["contract_list"]["contracts"]}
    assert {"HĐ-2015/FOOD-FAST", "HĐ-2015/HOUS-CHEAP"}.issubset(exp_nos)
    assert "HĐ-2016/FOOD-FAST" not in exp_nos
    assert all(c["status"] == "EXPIRED" for c in r_exp["contract_list"]["contracts"])

    r_soon = search_contract_clauses(
        query="Hợp đồng nào sắp hết hạn?",
        context={"user_prompt": "Hợp đồng nào sắp hết hạn?"},
    )
    assert r_soon["contract_list"]["filter"] == "EXPIRING_SOON"
    assert all(
        c["status"] == "ACTIVE" and 0 <= int(c["days_remaining"]) <= CONTRACT_EXPIRING_SOON_DAYS
        for c in r_soon["contract_list"]["contracts"]
    )
    assert "HĐ-2016/FOOD-FAST" not in {c["contract_no"] for c in r_soon["contract_list"]["contracts"]}

    r_cmp = search_contract_clauses(
        query="Hợp đồng nào phạt giao trễ cao nhất?",
        context={"user_prompt": "Hợp đồng nào phạt giao trễ cao nhất?"},
    )
    assert r_cmp["found"] is True and r_cmp.get("mode") == "CONTRACT_COMPARE_UNSUPPORTED"

