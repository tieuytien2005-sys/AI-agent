"""Tests Fix 15B (S2–S5): 5 test không cần mô hình + 1 test @pytest.mark.llm."""
from __future__ import annotations

import json
from typing import Any, Dict, List

import httpx
import pytest

import backend.core.config as config
from backend.agent.answer_slots import (
    build_contract_slots,
    validate_contract_answer,
)
from backend.agent.orchestrator import (
    check_no_tool_data_numbers,
    parse_text_tool_call,
    run_agent,
    verify_answer_numbers,
)
from backend.core.database import execute_sql
from backend.tests.test_agent_timeout import _FakeLLMServer, _tool_call_response


def _ollama_ok() -> bool:
    try:
        execute_sql("SELECT 1;")
        r = httpx.get(f"{config.OLLAMA_BASE_URL.rstrip('/')}/models", timeout=2.0)
        return r.status_code == 200
    except Exception:
        return False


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


def test_no_tool_numbers_blocked(monkeypatch):
    """1 (S3). Câu G13 nguyên văn (275, 225–325), phiên không có công cụ -> chặn NO_TOOL_DATA_NUMBERS; unverified chứa 275, 225, 325."""
    g13_prompt = "hobbies 1 014 ca1 tuần sau bán được không, khoảng bao nhiêu?"
    g13_bad = 'Dự báo trung bình tuần sau (23/05–29/05/2016) cho SKU "Hobbies 1 014" tại CA_1 là 275 đơn vị, khoảng 225–325 đơn vị.'

    unv_direct = verify_answer_numbers(g13_bad, [], user_prompt=g13_prompt)
    assert 275 in unv_direct and 225 in unv_direct and 325 in unv_direct, unv_direct

    errs_direct, unv_chk = check_no_tool_data_numbers(g13_bad, has_data_tool=False, user_prompt=g13_prompt)
    assert any(e.startswith("NO_TOOL_DATA_NUMBERS:") for e in errs_direct), errs_direct
    assert {275, 225, 325}.issubset(set(unv_chk)), unv_chk

    seen_tool_choices: List[Any] = []

    def stubborn_no_tool(call_idx: int, payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        seen_tool_choices.append(payload.get("tool_choice"))
        return _text_resp(g13_bad, cid=f"bad-{call_idx}")

    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(stubborn_no_tool) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent(g13_prompt, user_id=uid, user_role="MANAGER")

    assert res["status"] == "SUCCEEDED"
    assert res["final_answer_source"] == "SERVER_TEMPLATE"
    assert "required" in seen_tool_choices
    assert any(e.startswith("NO_TOOL_DATA_NUMBERS:") for e in (res.get("final_answer_validation_errors") or [])), res
    assert {275, 225, 325}.issubset(set(res.get("final_answer_unverified_numbers") or [])), res
    assert "Chưa lấy được dữ liệu" in (res.get("final_answer") or "")
    assert "275" not in (res.get("final_answer") or "")
    assert "225" not in (res.get("final_answer") or "")
    assert "325" not in (res.get("final_answer") or "")


def test_text_tool_call_detected(monkeypatch):
    """2 (S2). content dạng get_forecasts_summary({...}) được parse & thực thi thành công, không đi vào nhánh viết lại vì INTERNAL_LEAK."""
    raw_tc = 'get_forecasts_summary({"product_ids":["HOBBIES_1_014"],"location_id":"CA_1","horizon_days":7})'
    parsed = parse_text_tool_call(raw_tc, {"get_forecasts_summary", "get_stock_risk"})
    assert parsed == (
        "get_forecasts_summary",
        {"product_ids": ["HOBBIES_1_014"], "location_id": "CA_1", "horizon_days": 7},
    )

    def responder(call_idx: int, payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        if call_idx == 1:
            return _text_resp(raw_tc, cid="txt-tc")
        return _text_resp(
            "Dự báo tuần sau cho HOBBIES_1_014 tại CA_1 là {du_bao_7.tb}, khoảng thấp–cao {du_bao_7.khoang}.",
            cid="slot-ok",
        )

    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent(
            "hobbies 1 014 ca1 tuần sau bán được không, khoảng bao nhiêu?",
            user_id=uid,
            user_role="MANAGER",
        )

    tc_rows = execute_sql(
        "SELECT tool_name FROM agent_tool_calls WHERE run_id = %(id)s ORDER BY seq",
        {"id": res["run_id"]},
    )
    assert [r["tool_name"] for r in tc_rows] == ["get_forecasts_summary"]
    assert res["final_answer_source"] == "MODEL_SLOTS"
    assert res["final_answer_rewrites"] == 0
    assert not any("INTERNAL_LEAK" in e for e in (res.get("final_answer_validation_errors") or []))
    assert "11,2" in (res.get("final_answer") or "")


def test_k10_negative_with_unrelated_citation(monkeypatch):
    """3 (S4). Câu V19 nguyên văn với đoạn trích 10.1 (tranh chấp) -> K10 chuyển thẳng SERVER_NOT_FOUND, không viết lại."""
    v19_prompt = "Hợp đồng NCC cân bằng (HOUSEHOLD) có yêu cầu bảo lãnh thực hiện hợp đồng không?"
    fake_v19 = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "supplier": {"id": 5, "code": "SUP_HOUS_BAL", "name": "NCC cân bằng (HOUSEHOLD)"},
        "topic_terms": ["bao lanh"],
        "topic_covered": False,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 501,
                "contract_id": 5,
                "contract_no": "HĐ-2016/HOUS-BAL",
                "doc_type": "CONTRACT",
                "clause_ref": "Điều 10 · Khoản 10.1",
                "clause_no": "10.1",
                "page_start": 3,
                "effective_from": "2016-01-01",
                "text": "Khoản 10.1. Mọi tranh chấp phát sinh từ hợp đồng này trước hết được giải quyết thông qua thương lượng giữa hai bên.",
                "topic_hits": [],
            }
        ],
    }
    slots, _ = build_contract_slots(fake_v19)
    errs, is_nf = validate_contract_answer(
        "{dk_1.nguon} không yêu cầu bảo lãnh thực hiện hợp đồng.",
        fake_v19,
        slots,
        user_prompt=v19_prompt,
    )
    assert is_nf is True
    assert any(e.startswith("K10:") for e in errs), errs

    # End-to-end: chuyển thẳng SERVER_NOT_FOUND, 0 lần viết lại, citations=[]
    monkeypatch.setattr(
        "backend.agent.orchestrator.execute_tool",
        lambda name, arguments, context=None: json.dumps(fake_v19, ensure_ascii=False),
    )

    def responder(call_idx: int, payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        if call_idx == 1:
            return _tool_call_response("tc1", "search_contract_clauses", {"query": v19_prompt})
        return _text_resp("{dk_1.nguon} không yêu cầu bảo lãnh thực hiện hợp đồng.")

    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent(v19_prompt, user_id=uid, user_role="MANAGER")

    assert res["final_answer_source"] == "SERVER_NOT_FOUND"
    assert res["final_answer_rewrites"] == 0
    assert res["citations"] == []
    assert "Không tìm thấy điều khoản" in (res.get("final_answer") or "")


def test_k10_allows_true_negative():
    """4 (S4). Câu 'Giá chưa bao gồm thuế GTGT' với đoạn trích 2.2 KHÔNG vi phạm K10."""
    res_22 = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "topic_terms": ["gia", "thue gtgt"],
        "topic_covered": True,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 102,
                "contract_id": 1,
                "contract_no": "HĐ-2016/FOOD-FAST",
                "doc_type": "CONTRACT",
                "clause_ref": "Điều 2 · Khoản 2.2",
                "clause_no": "2.2",
                "page_start": 1,
                "effective_from": "2016-01-01",
                "text": "Khoản 2.2. Đơn giá đã bao gồm chi phí vận chuyển đến kho cửa hàng, chưa bao gồm thuế GTGT.",
                "topic_hits": ["gia", "thue gtgt"],
            }
        ],
    }
    slots, _ = build_contract_slots(res_22)
    errs, is_nf = validate_contract_answer(
        "Theo {dk_1.nguon}, giá chưa bao gồm thuế GTGT.",
        res_22,
        slots,
        user_prompt="Giá trong hợp đồng NCC giao nhanh (FOODS) đã gồm thuế GTGT chưa?",
    )
    assert is_nf is False
    assert errs == [], errs


def test_duplicate_slot():
    """5 (S5). Câu V11 dạng ô dùng {phu_luc.thay_doi} 2 lần -> vi phạm DUPLICATE_SLOT; > 3 trích dẫn cũng vi phạm."""
    res_v11 = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "topic_terms": ["phu luc"],
        "topic_covered": True,
        "clauses": [
            {
                "label": f"dk_{i}",
                "chunk_id": 700 + i,
                "contract_id": 7,
                "contract_no": "HĐ-2016/HOBB-FAST",
                "doc_type": "CONTRACT",
                "clause_ref": f"Điều {i} · Khoản {i}.1",
                "clause_no": f"{i}.1",
                "page_start": 1,
                "effective_from": "2016-01-01",
                "text": f"Khoản {i}.1. Quy định về phụ lục.",
                "topic_hits": ["phu luc"],
            }
            for i in range(1, 5)
        ],
        "amendment_changes": [
            {
                "contract_no": "PL-SĐ01/HĐ-2016/HOBB-FAST",
                "effective_from": "2016-07-01",
                "is_effective": False,
                "target_clause_no": "6.1",
                "new_text": "Bên A thanh toán bằng chuyển khoản trong vòng 45 ngày.",
            }
        ],
    }
    slots, _ = build_contract_slots(res_v11)
    errs_dup, is_nf = validate_contract_answer(
        "Theo {dk_1.nguon}, {phu_luc.thay_doi} {phu_luc.thay_doi}.",
        res_v11,
        slots,
        user_prompt="NCC giao nhanh (HOBBIES) có phụ lục nào sắp áp dụng không?",
    )
    assert is_nf is False
    assert any(e.startswith("DUPLICATE_SLOT:") for e in errs_dup), errs_dup

    errs_many, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, {dk_2.nguon}, {dk_3.nguon}, {dk_4.nguon}, {phu_luc.thay_doi}.",
        res_v11,
        slots,
        user_prompt="NCC giao nhanh (HOBBIES) có phụ lục nào sắp áp dụng không?",
    )
    assert any(e.startswith("TOO_MANY_CITATIONS:") for e in errs_many), errs_many


@pytest.mark.llm
@pytest.mark.timeout(240)
@pytest.mark.skipif(not _ollama_ok(), reason="Ollama không hoạt động.")
def test_llm_g13_g22_use_tool():
    """6 (LLM). G13 và G22 mỗi câu 3 lần -> cả 6 lần đều gọi get_forecasts_summary và trả đúng 11,2 và 14,8."""
    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    cases = [
        ("G13", "hobbies 1 014 ca1 tuần sau bán được không, khoảng bao nhiêu?", "11,2"),
        ("G22", "household 1 153 tx 1 tuần sau", "14,8"),
    ]
    for code, prompt, expected_mean in cases:
        for attempt in range(1, 4):
            res = run_agent(prompt=prompt, user_id=uid, user_role="MANAGER")
            tc_rows = execute_sql(
                "SELECT tool_name FROM agent_tool_calls WHERE run_id = %(id)s ORDER BY seq",
                {"id": res["run_id"]},
            )
            tools = [str(r["tool_name"]) for r in tc_rows]
            ans = str(res.get("final_answer") or "")
            assert res["status"] == "SUCCEEDED", (code, attempt, res)
            assert "get_forecasts_summary" in tools, f"{code} #{attempt} không gọi get_forecasts_summary: tools={tools} ans={ans}"
            assert expected_mean in ans, f"{code} #{attempt} thiếu {expected_mean}: ans={ans}"
            assert res.get("final_answer_unverified_numbers") == [], (code, attempt, res)
