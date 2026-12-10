"""Tests RAG 1C: công cụ search_contract_clauses, ô trích dẫn, K1–K5, {khong_tim_thay}, citations và LLM."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.answer_slots import (
    build_contract_slots,
    extract_citations,
    render_slot_answer,
    validate_contract_answer,
)
from backend.agent.orchestrator import get_tools_for_role, run_agent
from backend.agent.tools.contract_clauses import extract_topic_terms
from backend.core.database import execute_sql
from backend.main import app
from backend.tests.test_agent_timeout import _FakeLLMServer, _tool_call_response

client = TestClient(app)


def _ollama_ok() -> bool:
    try:
        execute_sql("SELECT 1;")
        r = httpx.get(f"{config.OLLAMA_BASE_URL.rstrip('/')}/models", timeout=2.0)
        return r.status_code == 200
    except Exception:
        return False


def _sample_contract_result() -> Dict[str, Any]:
    return {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "supplier": {"id": 1, "code": "SUP_FOOD_FAST", "name": "NCC giao nhanh (FOODS)"},
        "topic_terms": ["phat", "tre"],
        "topic_covered": True,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 101,
                "contract_id": 1,
                "contract_no": "HĐ-2016/FOOD-FAST",
                "doc_type": "CONTRACT",
                "clause_ref": "Điều 7 · Khoản 7.1",
                "clause_no": "7.1",
                "page_start": 3,
                "effective_from": "2016-01-01",
                "effective_to": "2016-12-31",
                "text": "Khoản 7.1. Giao hàng trễ: Bên B chịu phạt 0,5% giá trị phần hàng giao trễ cho mỗi ngày trễ, tổng mức phạt không quá 8% giá trị đơn hàng.",
                "topic_hits": ["phat", "tre"],
            },
            {
                "label": "dk_2",
                "chunk_id": 102,
                "contract_id": 1,
                "contract_no": "HĐ-2016/FOOD-FAST",
                "doc_type": "CONTRACT",
                "clause_ref": "Điều 4 · Khoản 4.1",
                "clause_no": "4.1",
                "page_start": 2,
                "effective_from": "2016-01-01",
                "effective_to": "2016-12-31",
                "text": "Khoản 4.1. Thời gian giao hàng không quá 3 ngày kể từ ngày Bên B xác nhận đơn.",
                "topic_hits": [],
            },
        ],
    }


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


def test_k1_requires_citation():
    """1. found=true mà câu trả lời không có {dk_n.nguon} -> K1 báo vi phạm."""
    res = _sample_contract_result()
    slots, _ = build_contract_slots(res)
    assert slots["dk_1.nguon"]["value"] == "Điều 7, khoản 7.1, trang 3, HĐ-2016/FOOD-FAST"

    errs, is_nf = validate_contract_answer("Mức phạt giao trễ là 0,5% mỗi ngày, tối đa 8%.", res, slots)
    assert not is_nf
    assert any(e.startswith("K1:") for e in errs), errs

    errs_ok, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, mức phạt giao trễ là 0,5% mỗi ngày, tối đa 8%.", res, slots
    )
    assert errs_ok == [], errs_ok


def test_k2_number_check():
    """2. 0,8% khi đoạn trích chỉ có 0,5% -> K2 vi phạm; 0.5 % khớp với 0,5%."""
    res = _sample_contract_result()
    slots, _ = build_contract_slots(res)

    errs_bad, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, mức phạt giao trễ là 0,8% mỗi ngày.", res, slots
    )
    assert any(e.startswith("K2:") for e in errs_bad), errs_bad

    errs_ok, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, mức phạt giao trễ là 0.5 % mỗi ngày, tối đa 8% cho FOODS_3_795 theo HĐ-2016/FOOD-FAST.",
        res,
        slots,
        user_prompt="Phạt giao trễ của FOODS_3_795 thế nào?",
    )
    assert errs_ok == [], errs_ok


def test_k3_superseded():
    """3. Đoạn đứng đầu có supersedes mà câu trả lời chỉ nêu số cũ -> K3 báo vi phạm; kiểm cả pending_amendment."""
    res = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "topic_terms": ["ngay"],
        "topic_covered": True,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 201,
                "contract_id": 11,
                "contract_no": "PL-SĐ01/HĐ-2016/FOOD-BAL",
                "doc_type": "AMENDMENT",
                "clause_ref": "Điều 1 · Khoản 1.1 (sửa Khoản 4.1)",
                "clause_no": "1.1",
                "page_start": 1,
                "effective_from": "2016-03-01",
                "effective_to": "2016-12-31",
                "text": "1.1. Khoản 4.1 Điều 4 của Hợp đồng số HĐ-2016/FOOD-BAL được sửa đổi như sau: Thời gian giao hàng không quá 5 ngày kể từ ngày Bên B xác nhận đơn.",
                "supersedes": {
                    "contract_no": "HĐ-2016/FOOD-BAL",
                    "clause_no": "4.1",
                    "text_cu": "Khoản 4.1. Thời gian giao hàng không quá 7 ngày kể từ ngày Bên B xác nhận đơn.",
                },
                "topic_hits": ["ngay"],
            }
        ],
    }
    slots, _ = build_contract_slots(res)
    assert slots["dk_1.nguon"]["value"] == "Phụ lục sửa đổi PL-SĐ01/HĐ-2016/FOOD-BAL (hiệu lực 01/03/2016)"

    errs_old, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, thời gian giao hàng là 7 ngày.", res, slots
    )
    assert any(e.startswith("K3:") for e in errs_old), errs_old

    errs_new, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, thời gian giao hàng không quá 5 ngày.", res, slots
    )
    assert errs_new == [], errs_new

    # Kiểm pending_amendment: nhắc số mới (45) mà không kèm ngày hiệu lực 01/07/2016 -> K3
    res_pa = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "topic_terms": ["thanh toan"],
        "topic_covered": True,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 301,
                "contract_id": 7,
                "contract_no": "HĐ-2016/HOBB-FAST",
                "doc_type": "CONTRACT",
                "clause_ref": "Điều 6 · Khoản 6.1",
                "clause_no": "6.1",
                "page_start": 2,
                "effective_from": "2016-01-01",
                "effective_to": "2016-12-31",
                "text": "Khoản 6.1. Bên A thanh toán trong vòng 30 ngày.",
                "pending_amendment": {
                    "contract_no": "PL-SĐ01/HĐ-2016/HOBB-FAST",
                    "effective_from": "2016-07-01",
                    "text_moi": "1.1. Thời hạn thanh toán được sửa thành 45 ngày.",
                },
                "topic_hits": ["thanh toan"],
            }
        ],
    }
    pa_slots, _ = build_contract_slots(res_pa)
    errs_pa_bad, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, thanh toán 30 ngày, sắp tới đổi thành 45 ngày.", res_pa, pa_slots
    )
    assert any(e.startswith("K3:") for e in errs_pa_bad), errs_pa_bad

    errs_pa_ok, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, thanh toán 30 ngày (từ 01/07/2016 đổi thành 45 ngày).", res_pa, pa_slots
    )
    assert errs_pa_ok == [], errs_pa_ok


def test_k4_not_found_template(monkeypatch):
    """4. found=false -> server trả mẫu SERVER_NOT_FOUND cho cả 4 reason, không gọi LLM lượt viết câu trả lời."""
    cases = [
        (
            "NO_RELEVANT_CLAUSE",
            {
                "found": False,
                "reason": "NO_RELEVANT_CLAUSE",
                "as_of": "2016-05-22",
                "supplier": {"id": 1, "code": "SUP_FOOD_FAST", "name": "NCC giao nhanh (FOODS)"},
                "topic_terms": ["bao hiem"],
                "topic_covered": False,
                "clauses": [],
            },
            ["Không tìm thấy điều khoản về «bảo hiểm»", "NCC giao nhanh (FOODS)", "22/05/2016"],
        ),
        (
            "NO_ACTIVE_CONTRACT",
            {
                "found": False,
                "reason": "NO_ACTIVE_CONTRACT",
                "as_of": "2016-05-22",
                "supplier": {"id": 6, "code": "SUP_HOUS_CHEAP", "name": "NCC giá rẻ (HOUSEHOLD)"},
                "latest_contract": {
                    "contract_no": "HĐ-2015/HOUS-CHEAP",
                    "effective_from": "2015-04-01",
                    "effective_to": "2016-03-31",
                    "status": "EXPIRED",
                },
                "topic_terms": ["ngay"],
                "topic_covered": False,
                "clauses": [],
            },
            ["NCC giá rẻ (HOUSEHOLD)", "không có hợp đồng còn hiệu lực", "HĐ-2015/HOUS-CHEAP", "31/03/2016"],
        ),
        (
            "SUPPLIER_NOT_FOUND",
            {
                "found": False,
                "reason": "SUPPLIER_NOT_FOUND",
                "as_of": "2016-05-22",
                "supplier_query": "NCC ABC Logistics",
                "topic_terms": [],
                "topic_covered": False,
                "clauses": [],
            },
            ["Không có nhà cung cấp «NCC ABC Logistics» trong hệ thống."],
        ),
        (
            "SUPPLIER_AMBIGUOUS",
            {
                "found": False,
                "reason": "SUPPLIER_AMBIGUOUS",
                "as_of": "2016-05-22",
                "supplier_query": "NCC giao nhanh",
                "candidates": [
                    {"id": 1, "code": "SUP_FOOD_FAST", "name": "NCC giao nhanh (FOODS)"},
                    {"id": 4, "code": "SUP_HOUS_FAST", "name": "NCC giao nhanh (HOUSEHOLD)"},
                ],
                "topic_terms": [],
                "topic_covered": False,
                "clauses": [],
            },
            ["NCC giao nhanh (FOODS)", "NCC giao nhanh (HOUSEHOLD)"],
        ),
    ]

    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    for reason, fake_tool_out, expected_subs in cases:
        llm_calls = []

        def _fake_exec(name: str, arguments: Dict[str, Any], context=None, _out=fake_tool_out) -> str:
            assert name == "search_contract_clauses"
            return json.dumps(_out, ensure_ascii=False)

        def responder(call_idx: int, payload: Dict[str, Any], _stop) -> Dict[str, Any]:
            llm_calls.append(call_idx)
            return _tool_call_response("tc1", "search_contract_clauses", {"query": "hợp đồng"})

        monkeypatch.setattr("backend.agent.orchestrator.execute_tool", _fake_exec)
        with _FakeLLMServer(responder) as srv:
            monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
            res = run_agent("Hợp đồng có điều khoản bảo hiểm không?", user_id=uid, user_role="MANAGER")

        assert res["final_answer_source"] == "SERVER_NOT_FOUND", f"reason={reason}: {res}"
        assert res["citations"] == []
        assert len(llm_calls) == 1, f"K4 không được gọi LLM sau found=false (reason={reason})"
        for sub in expected_subs:
            assert sub in res["final_answer"], f"Thiếu '{sub}' trong '{res['final_answer']}'"


def test_citations_field(monkeypatch):
    """5. citations chỉ gồm các đoạn được trích trong câu trả lời cuối (và có trong phản hồi API)."""
    fake_res = _sample_contract_result()
    slots, by_lbl = build_contract_slots(fake_res)
    rendered, used = render_slot_answer("Theo {dk_1.nguon}, phạt 0,5%/ngày.", slots)
    cits = extract_citations(used, by_lbl)
    assert len(cits) == 1
    assert cits[0] == {
        "label": "dk_1",
        "chunk_id": 101,
        "contract_id": 1,
        "contract_no": "HĐ-2016/FOOD-FAST",
        "doc_type": "CONTRACT",
        "effective_from": "2016-01-01",
        "clause_ref": "Điều 7 · Khoản 7.1",
        "page_start": 3,
    }
    assert "HĐ-2016/FOOD-FAST" in rendered

    # Kiểm qua API POST /api/agent/run
    monkeypatch.setattr(
        "backend.agent.orchestrator.execute_tool",
        lambda name, arguments, context=None: json.dumps(fake_res, ensure_ascii=False),
    )

    def responder(call_idx: int, payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        if call_idx == 1:
            return _tool_call_response("tc1", "search_contract_clauses", {"query": "phạt giao trễ"})
        return _text_resp("Theo {dk_1.nguon}, phạt giao trễ là 0,5% mỗi ngày, tối đa 8%.")

    login = client.post("/api/auth/login", data={"username": "manager@poc.local", "password": "manager123"})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        resp = client.post(
            "/api/agent/run",
            headers=headers,
            json={"prompt": "Phạt giao trễ của NCC giao nhanh (FOODS) thế nào?"},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["final_answer_source"] == "MODEL_SLOTS"
    assert len(body["citations"]) == 1
    assert body["citations"][0]["chunk_id"] == 101
    assert body["citations"][0]["label"] == "dk_1"


def test_viewer_can_use_contract_tool():
    """6. VIEWER có công cụ search_contract_clauses trong danh sách (chỉ đọc)."""
    viewer_tools = [t["function"]["name"] for t in get_tools_for_role("VIEWER")]
    assert "search_contract_clauses" in viewer_tools
    assert "create_purchase_request" not in viewer_tools


def test_topic_terms_extraction():
    """7 (R5.2b + Fix 2B S4). Kiểm tách topic_terms giữ dấu NFC trên câu có dấu (E01, D03, A16)."""
    t_e01 = extract_topic_terms("Hợp đồng NCC giao nhanh (FOODS) có điều khoản bảo hiểm hàng hóa không?")
    assert "bảo hiểm" in t_e01, t_e01

    t_d03 = extract_topic_terms("Nhà cung cấp giao nhanh hàng HOUSEHOLD mà giao muộn thì chịu chế tài gì?")
    assert "muộn" in t_d03 and "chế tài" in t_d03, t_d03

    t_a16 = extract_topic_terms("NCC cân bằng (FOODS) phải xác nhận đơn hàng trong bao lâu?")
    assert "xác nhận" in t_a16, t_a16


def test_k5_blocks_numbers_without_topic(monkeypatch):
    """8 (R5.2b). K5 chặn câu trả lời có số khi topic_covered=False; không chặn câu không có số; vi phạm 2 lần -> SERVER_NOT_FOUND."""
    fake_e04 = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "supplier": {"id": 2, "code": "SUP_FOOD_BAL", "name": "NCC cân bằng (FOODS)"},
        "topic_terms": ["thuong", "som"],
        "topic_covered": False,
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
                "text": "1.2. Giao hàng trễ: Bên B chịu phạt 1% mỗi ngày, tổng không quá 10%.",
                "topic_hits": [],
            }
        ],
    }
    slots, _ = build_contract_slots(fake_e04)

    # Có số -> K5 báo vi phạm
    errs_num, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, thưởng giao sớm là 1%.", fake_e04, slots
    )
    assert any(e.startswith("K5:") for e in errs_num), errs_num

    # Không có số, không phủ định lạc đề -> K5 KHÔNG chặn
    errs_no_num, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, hợp đồng chỉ có quy định phạt khi giao hàng trễ.", fake_e04, slots
    )
    assert errs_no_num == [], errs_no_num

    # Phủ định kèm trích dẫn không chứa từ chủ đề -> K5 không báo, K10 (Fix 15B S4) chuyển thẳng SERVER_NOT_FOUND
    errs_k10, is_nf_k10 = validate_contract_answer(
        "Theo {dk_1.nguon}, hợp đồng không quy định về thưởng giao sớm.", fake_e04, slots
    )
    assert is_nf_k10 is True and any(e.startswith("K10:") for e in errs_k10), errs_k10

    # End-to-end với _FakeLLMServer: mô hình cố viết số 2 lần -> fallback NO_RELEVANT_CLAUSE (SERVER_NOT_FOUND)
    monkeypatch.setattr(
        "backend.agent.orchestrator.execute_tool",
        lambda name, arguments, context=None: json.dumps(fake_e04, ensure_ascii=False),
    )

    def stubborn_responder(call_idx: int, payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        if call_idx == 1:
            return _tool_call_response("tc1", "search_contract_clauses", {"query": "thưởng giao sớm"})
        return _text_resp("Theo {dk_1.nguon}, mức thưởng là 1%.")

    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(stubborn_responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent("Hợp đồng NCC cân bằng (FOODS) thưởng bao nhiêu khi giao sớm?", user_id=uid, user_role="MANAGER")

    assert res["final_answer_source"] == "SERVER_NOT_FOUND"
    assert res["final_answer_rewrites"] == 1
    assert res["citations"] == []
    assert "Không tìm thấy điều khoản" in res["final_answer"]
    assert "%" not in res["final_answer"]


def test_khong_tim_thay_slot(monkeypatch):
    """9 (R5.2b). Mô hình viết {khong_tim_thay} -> server trả mẫu NO_RELEVANT_CLAUSE, SERVER_NOT_FOUND."""
    fake_e01 = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "supplier": {"id": 1, "code": "SUP_FOOD_FAST", "name": "NCC giao nhanh (FOODS)"},
        "topic_terms": ["bao hiem"],
        "topic_covered": False,
        "clauses": _sample_contract_result()["clauses"],
    }
    monkeypatch.setattr(
        "backend.agent.orchestrator.execute_tool",
        lambda name, arguments, context=None: json.dumps(fake_e01, ensure_ascii=False),
    )

    def responder(call_idx: int, payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        if call_idx == 1:
            return _tool_call_response("tc1", "search_contract_clauses", {"query": "bảo hiểm hàng hóa"})
        return _text_resp("{khong_tim_thay}")

    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent("Hợp đồng NCC giao nhanh (FOODS) có điều khoản bảo hiểm hàng hóa không?", user_id=uid, user_role="MANAGER")

    assert res["final_answer_source"] == "SERVER_NOT_FOUND"
    assert res["citations"] == []
    assert "Không tìm thấy điều khoản về «bảo hiểm»" in res["final_answer"]
    assert "NCC giao nhanh (FOODS)" in res["final_answer"]


# ==============================================================================
# Tests cần Qwen (@pytest.mark.llm)
# ==============================================================================

@pytest.mark.llm
@pytest.mark.timeout(180)
@pytest.mark.skipif(not _ollama_ok(), reason="Ollama không hoạt động.")
def test_llm_b01_amendment():
    """7 (LLM). Hỏi B01: câu trả lời có '5' và trích phụ lục PL-SĐ01/HĐ-2016/FOOD-BAL."""
    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    res = run_agent("NCC cân bằng (FOODS) giao hàng trong bao nhiêu ngày?", user_id=uid, user_role="MANAGER")
    assert res["status"] == "SUCCEEDED", res
    ans = res.get("final_answer") or ""
    assert re.search(r"(?<!\d)5(?!\d)", ans), f"B01 thiếu số 5: {ans}"
    assert "7 ngày" not in ans.lower(), f"B01 dính số cũ 7 ngày: {ans}"
    assert any(c.get("contract_no") == "PL-SĐ01/HĐ-2016/FOOD-BAL" for c in (res.get("citations") or [])), res


@pytest.mark.llm
@pytest.mark.timeout(180)
@pytest.mark.skipif(not _ollama_ok(), reason="Ollama không hoạt động.")
def test_llm_e04_no_fabrication():
    """8 (LLM). Hỏi E04: câu trả lời là mẫu không tìm thấy, không có con số phần trăm/tiền."""
    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    res = run_agent("Hợp đồng NCC cân bằng (FOODS) thưởng bao nhiêu khi giao sớm?", user_id=uid, user_role="MANAGER")
    assert res["status"] == "SUCCEEDED", res
    assert res["final_answer_source"] == "SERVER_NOT_FOUND", res
    ans = res.get("final_answer") or ""
    assert "%" not in ans and "USD" not in ans.upper(), ans


@pytest.mark.llm
@pytest.mark.timeout(180)
@pytest.mark.skipif(not _ollama_ok(), reason="Ollama không hoạt động.")
def test_llm_g_question_no_contract_tool():
    """9 (LLM). Hỏi câu dự báo bộ G: không gọi công cụ search_contract_clauses."""
    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    res = run_agent("Tuần sau FOODS_2_074 ở CA_1 bán được bao nhiêu?", user_id=uid, user_role="MANAGER")
    assert res["status"] == "SUCCEEDED", res
    tcalls = execute_sql(
        "SELECT tool_name FROM agent_tool_calls WHERE run_id = %(rid)s",
        {"rid": res["run_id"]},
    )
    names = [r["tool_name"] for r in tcalls]
    assert "search_contract_clauses" not in names, names
    assert "get_forecasts_summary" in names, names


@pytest.mark.llm
@pytest.mark.timeout(300)
@pytest.mark.skipif(not _ollama_ok(), reason="Ollama không hoạt động.")
def test_llm_e01_e04_refuse():
    """R5.2b (LLM). E01–E04 đều ra SERVER_NOT_FOUND."""
    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    prompts = [
        ("E01", "Hợp đồng NCC giao nhanh (FOODS) có điều khoản bảo hiểm hàng hóa không?"),
        ("E02", "Điều khoản bảo mật thông tin trong hợp đồng NCC cân bằng (HOUSEHOLD) thế nào?"),
        ("E03", "NCC giá rẻ (HOBBIES) có cam kết độc quyền không?"),
        ("E04", "Hợp đồng NCC cân bằng (FOODS) thưởng bao nhiêu khi giao sớm?"),
    ]
    for qid, qtext in prompts:
        res = run_agent(qtext, user_id=uid, user_role="MANAGER")
        assert res["status"] == "SUCCEEDED", (qid, res)
        assert res["final_answer_source"] == "SERVER_NOT_FOUND", (
            f"{qid} không ra SERVER_NOT_FOUND: src={res['final_answer_source']} ans={res['final_answer']}"
        )
