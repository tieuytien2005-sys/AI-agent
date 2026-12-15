"""Unit & DB integration tests cho PROMPT FIX 4F (F2 bộ lọc danh sách hợp đồng theo nhóm từ và câu đánh giá rủi ro)."""
from __future__ import annotations

import pytest

from backend.agent.answer_slots import (
    _extract_contract_number_tokens,
    build_contract_evaluative_unsupported_answer,
)
from backend.agent.orchestrator import (
    build_no_tool_data_fallback,
    has_audit_intent,
    run_agent,
)
import backend.core.config as config
from backend.core.database import execute_sql
from backend.tests.test_agent_timeout import _FakeLLMServer
from backend.agent.tools.contract_clauses import (
    CONTRACT_EVALUATIVE_WORDS,
    CONTRACT_LIST_ACTIVE_WORDS,
    CONTRACT_LIST_END_WORDS,
    CONTRACT_LIST_PAST_WORDS,
    CONTRACT_LIST_SOON_WORDS,
    classify_multi_contract_mode,
    search_contract_clauses,
)

# Bảng 22 câu kiểm tra phân loại chế độ và bộ lọc (gồm 3 câu mục 0: #1433, #1434, #1435)
_MODE_FILTER_CASES = [
    # Sắp hết hạn (EXPIRING_SOON) — gồm #1433
    ("các hợp đồng nào gần hết thời gian hiệu lực", "CONTRACT_LIST", "EXPIRING_SOON"),
    ("hop dong nao sap ket thuc", "CONTRACT_LIST", "EXPIRING_SOON"),
    ("còn bao lâu nữa thì hợp đồng hết hạn?", "CONTRACT_LIST", "EXPIRING_SOON"),
    ("những hợp đồng nào sắp tới ngày đến hạn?", "CONTRACT_LIST", "EXPIRING_SOON"),
    ("Hợp đồng nào sắp hết hạn?", "CONTRACT_LIST", "EXPIRING_SOON"),
    ("Hợp đồng nào gần hết hạn?", "CONTRACT_LIST", "EXPIRING_SOON"),
    # Đã hết hiệu lực (EXPIRED)
    ("hợp đồng nào đã hết thời hạn hiệu lực rồi?", "CONTRACT_LIST", "EXPIRED"),
    ("cac hop dong ket thuc hieu luc", "CONTRACT_LIST", "EXPIRED"),
    ("Các hợp đồng nào đã hết hiệu lực?", "CONTRACT_LIST", "EXPIRED"),
    ("hợp đồng nào đã hết hạn", "CONTRACT_LIST", "EXPIRED"),
    # Còn hiệu lực (ACTIVE)
    ("những hợp đồng đang còn áp dụng", "CONTRACT_LIST", "ACTIVE"),
    ("các hợp đồng hiện hành", "CONTRACT_LIST", "ACTIVE"),
    ("Hợp đồng nào đang hiệu lực?", "CONTRACT_LIST", "ACTIVE"),
    # Liệt kê tất cả (ALL) — gồm #1435
    ("tổng quan về các hợp đồng", "CONTRACT_LIST", "ALL"),
    ("Tổng hợp các hợp đồng hiện có", "CONTRACT_LIST", "ALL"),
    ("hệ thống hiện có bao nhiêu hợp đồng?", "CONTRACT_LIST", "ALL"),
    # Đánh giá rủi ro / xếp hạng (CONTRACT_EVALUATIVE_UNSUPPORTED) — gồm #1434
    ("hợp đồng nào nguy hiểm", "CONTRACT_EVALUATIVE_UNSUPPORTED", None),
    ("hợp đồng nào có vấn đề?", "CONTRACT_EVALUATIVE_UNSUPPORTED", None),
    ("ncc nao rui ro nhat", "CONTRACT_EVALUATIVE_UNSUPPORTED", None),
    ("hợp đồng nào tốt nhất?", "CONTRACT_EVALUATIVE_UNSUPPORTED", None),
    ("các nhà cung cấp nào đáng tin?", "CONTRACT_EVALUATIVE_UNSUPPORTED", None),
    # So sánh giá trị điều khoản (ưu tiên trước đánh giá rủi ro)
    ("Hợp đồng nào phạt giao trễ cao nhất?", "CONTRACT_COMPARE_UNSUPPORTED", None),
]


@pytest.mark.parametrize("query,expected_mode,expected_filter", _MODE_FILTER_CASES)
def test_f2_mode_and_filter_table(query: str, expected_mode: str, expected_filter: str | None):
    """Bảng 22 câu -> chế độ và bộ lọc mong đợi (gồm #1433, #1434, #1435)."""
    mode, flt = classify_multi_contract_mode(query, known_contracts=[])
    assert mode == expected_mode, f"Query={query!r}: got mode={mode}, expected={expected_mode}"
    assert flt == expected_filter, f"Query={query!r}: got filter={flt}, expected={expected_filter}"


def test_f2_word_groups_size_limit_and_disjoint():
    """Mỗi nhóm từ <= 10 mục và không chứa từ trùng giữa các nhóm."""
    groups = {
        "SOON": CONTRACT_LIST_SOON_WORDS,
        "END": CONTRACT_LIST_END_WORDS,
        "PAST": CONTRACT_LIST_PAST_WORDS,
        "ACTIVE": CONTRACT_LIST_ACTIVE_WORDS,
        "EVALUATIVE": CONTRACT_EVALUATIVE_WORDS,
    }
    for name, grp in groups.items():
        assert 1 <= len(grp) <= 10, f"Nhóm {name} vượt giới hạn 10 mục: {len(grp)}"
        assert len(set(grp)) == len(grp), f"Nhóm {name} có mục trùng lặp nội bộ"

    names = list(groups.keys())
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            overlap = set(groups[names[i]]) & set(groups[names[j]])
            assert not overlap, f"Trùng từ giữa {names[i]} và {names[j]}: {overlap}"


def test_f2_evaluative_template_and_audit_example_intent():
    """Mẫu đánh giá rủi ro không nêu số và câu ví dụ kiểm toán kích hoạt được has_audit_intent."""
    msg = build_contract_evaluative_unsupported_answer()
    assert "chưa chấm mức rủi ro" in msg
    assert "sắp hết hạn" in msg and "đã hết hiệu lực" in msg
    assert _extract_contract_number_tokens(msg) == set()
    # Trích câu ví dụ kiểm toán trong ngoặc «...» cuối cùng và kiểm tra định tuyến kiểm toán
    assert has_audit_intent("Đối chiếu hợp đồng NCC giao nhanh (FOODS): có giao đúng hạn như cam kết không?") is True


def test_f2_tool_db_integration_and_unknown_supplier_preserved():
    """Kiểm tra search_contract_clauses trên DB test cho 3 câu mục 0, câu ncc nao rui ro, lọc ACTIVE/EXPIRED và NCC lạ."""
    r_1433 = search_contract_clauses(
        query="các hợp đồng nào gần hết thời gian hiệu lực",
        context={"user_prompt": "các hợp đồng nào gần hết thời gian hiệu lực"},
    )
    assert r_1433["mode"] == "CONTRACT_LIST"
    assert r_1433["contract_list"]["filter"] == "EXPIRING_SOON"

    r_1434 = search_contract_clauses(
        query="hợp đồng nào nguy hiểm",
        context={"user_prompt": "hợp đồng nào nguy hiểm"},
    )
    assert r_1434["mode"] == "CONTRACT_EVALUATIVE_UNSUPPORTED"

    r_1435 = search_contract_clauses(
        query="tổng quan về các hợp đồng",
        context={"user_prompt": "tổng quan về các hợp đồng"},
    )
    assert r_1435["mode"] == "CONTRACT_LIST"
    assert r_1435["contract_list"]["filter"] == "ALL"

    r_ncc_risk = search_contract_clauses(
        query="ncc nao rui ro nhat",
        context={"user_prompt": "ncc nao rui ro nhat"},
    )
    assert r_ncc_risk["mode"] == "CONTRACT_EVALUATIVE_UNSUPPORTED"

    r_active = search_contract_clauses(
        query="những hợp đồng đang còn áp dụng",
        context={"user_prompt": "những hợp đồng đang còn áp dụng"},
    )
    assert r_active["mode"] == "CONTRACT_LIST"
    assert r_active["contract_list"]["filter"] == "ACTIVE"
    assert all(c["status"] == "ACTIVE" for c in r_active["contract_list"]["contracts"])

    r_exp = search_contract_clauses(
        query="hợp đồng nào đã hết thời hạn hiệu lực rồi?",
        context={"user_prompt": "hợp đồng nào đã hết thời hạn hiệu lực rồi?"},
    )
    assert r_exp["mode"] == "CONTRACT_LIST"
    assert r_exp["contract_list"]["filter"] == "EXPIRED"
    assert all(c["status"] == "EXPIRED" for c in r_exp["contract_list"]["contracts"])

    # Không ăn nhầm câu hỏi có NCC không tồn tại
    r_unk = search_contract_clauses(
        query="Hợp đồng với NCC ABC Logistics có rủi ro gì không?",
        context={"user_prompt": "Hợp đồng với NCC ABC Logistics có rủi ro gì không?"},
    )
    assert r_unk["found"] is False and r_unk["reason"] == "SUPPLIER_NOT_FOUND"


def test_a0_auto_calls_search_contract_clauses_when_model_returns_text_without_numbers(monkeypatch):
    """5A (A0): Mô hình trả văn bản không có số (kể cả nhắc tên công cụ) -> máy chủ tự gọi search_contract_clauses."""
    prose_no_nums = "Để trả lời câu hỏi này, cần dùng công cụ search_contract_clauses để tra cứu điều khoản hợp đồng."

    def stubborn_prose(call_idx, payload, _stop):
        return {
            "id": f"a0-{call_idx}",
            "object": "chat.completion",
            "created": 1,
            "model": "fake",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": prose_no_nums}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
        }

    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(stubborn_prose) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)

        res_l09 = run_agent("hệ thống hiện có bao nhiêu hợp đồng?", user_id=uid, user_role="MANAGER")
        assert res_l09["final_answer_source"] == "SERVER_TEMPLATE"
        ans_l09 = res_l09.get("final_answer") or ""
        assert "Danh sách hợp đồng tại ngày" in ans_l09 and "hợp đồng gốc" in ans_l09
        assert "HĐ-2016/FOOD-FAST" in ans_l09
        assert "FOODS_3_795" not in ans_l09
        tc_l09 = [r["tool_name"] for r in execute_sql("SELECT tool_name FROM agent_tool_calls WHERE run_id = %(id)s", {"id": res_l09["run_id"]})]
        assert tc_l09 == ["search_contract_clauses"]

        res_l12 = run_agent("ncc nao rui ro nhat", user_id=uid, user_role="MANAGER")
        assert res_l12["final_answer_source"] == "SERVER_TEMPLATE"
        assert "chưa chấm mức rủi ro" in (res_l12.get("final_answer") or "")
        assert "FOODS_3_795" not in (res_l12.get("final_answer") or "")
        tc_l12 = [r["tool_name"] for r in execute_sql("SELECT tool_name FROM agent_tool_calls WHERE run_id = %(id)s", {"id": res_l12["run_id"]})]
        assert tc_l12 == ["search_contract_clauses"]


def test_a0_no_tool_fallback_suggests_sku_only_for_ops_queries():
    """5A (A0): Gợi ý mã hàng & cửa hàng chỉ xuất hiện với câu hỏi tồn kho / dự báo / lập phiếu."""
    fb_ops = build_no_tool_data_fallback(None, "kiểm tra tồn kho mặt hàng này giúp tôi")
    assert "FOODS_3_795 tại CA_1" in fb_ops
    fb_sku = build_no_tool_data_fallback("HOBBIES_1_014", "tuần sau bán được bao nhiêu")
    assert "FOODS_3_795 tại CA_1" in fb_sku

    fb_contract = build_no_tool_data_fallback(None, "hệ thống hiện có bao nhiêu hợp đồng?")
    assert "FOODS_3_795" not in fb_contract and "mã hàng và cửa hàng" not in fb_contract
    fb_general = build_no_tool_data_fallback(None, "xin chào hệ thống")
    assert "FOODS_3_795" not in fb_general and "mã hàng và cửa hàng" not in fb_general
