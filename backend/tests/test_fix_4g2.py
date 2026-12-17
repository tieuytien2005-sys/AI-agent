"""Kiểm thử hồi quy 4G2 (H1–H3): alias tham số & **kwargs, tách chủ đề hợp đồng vs tồn kho, câu 2 ý và xếp hạng bổ sung."""
from __future__ import annotations

import json

from backend.agent.answer_slots import (
    build_contract_fallback_answer,
    build_contract_slots,
    validate_contract_answer,
)
from backend.agent.orchestrator import has_contract_intent, run_agent
from backend.agent.tool_registry import TOOL_ARGUMENT_ALIASES, TOOLS, execute_tool
from backend.agent.tools.contract_clauses import search_contract_clauses


# ============================================================================
# H1: Sửa R1 — ánh xạ alias product_id <-> product_ids và giữ hành vi **kwargs
# ============================================================================

def test_h1_get_forecasts_summary_accepts_product_id_alias():
    """H1: get_forecasts_summary nhận product_id (chuỗi) -> chuẩn hóa thành product_ids=[...], trả dự báo bình thường."""
    assert "get_forecasts_summary" in TOOL_ARGUMENT_ALIASES
    raw = execute_tool(
        "get_forecasts_summary",
        {"product_id": "HOUSEHOLD_1_277", "location_id": "TX_1"},
    )
    obj = json.loads(raw)
    assert "error" not in obj
    assert obj.get("products")
    assert obj["products"][0]["sku_code"] == "HOUSEHOLD_1_277"


def test_h1_single_sku_tools_accept_single_item_product_ids_alias():
    """H1: Công cụ 1 SKU (get_stock_risk, get_supplier_quotes) nhận product_ids=[1 mã] -> chuẩn hóa thành product_id."""
    raw_rk = execute_tool(
        "get_stock_risk",
        {"product_ids": ["HOUSEHOLD_1_277"], "location_id": "TX_1"},
    )
    obj_rk = json.loads(raw_rk)
    assert "error" not in obj_rk
    assert obj_rk.get("sku_code") == "HOUSEHOLD_1_277"

    raw_q = execute_tool(
        "get_supplier_quotes",
        {"product_ids": ["HOUSEHOLD_1_277"], "location_id": "TX_1"},
    )
    obj_q = json.loads(raw_q)
    assert isinstance(obj_q, list) and len(obj_q) > 0
    assert not any(isinstance(x, dict) and "error" in x for x in obj_q)


def test_h1_kwargs_tools_allow_extra_args_and_reject_missing_required():
    """H1: Hàm có **kwargs không bị chặn INVALID_ARGUMENT khi có khóa lạ; thiếu khóa bắt buộc vẫn trả MISSING_ARGUMENT."""
    raw_ok = execute_tool(
        "get_forecasts_summary",
        {"product_id": "HOUSEHOLD_1_277", "location_id": "TX_1", "extra_hint": "ignored"},
    )
    obj_ok = json.loads(raw_ok)
    assert "error" not in obj_ok
    assert obj_ok.get("products")

    raw_miss = execute_tool("get_forecasts_summary", {"location_id": "TX_1"})
    obj_miss = json.loads(raw_miss)
    assert obj_miss["error"] == "MISSING_ARGUMENT"
    assert obj_miss["argument"] == "product_ids"

    # Hàm không nhận **kwargs (search_contract_clauses) vẫn trả INVALID_ARGUMENT cho khóa lạ
    raw_bad = execute_tool("search_contract_clauses", {"query": "phạt giao trễ", "bad_param": 123})
    obj_bad = json.loads(raw_bad)
    assert obj_bad["error"] == "INVALID_ARGUMENT"
    assert obj_bad["argument"] == "bad_param"


# ============================================================================
# H2: Sửa R2 & R3 — tách rạch ròi câu hợp đồng và câu tồn kho cửa hàng
# ============================================================================

def test_h2_get_stock_risk_description_keeps_contract_and_forecast_exclusion():
    """H2.1: Mô tả get_stock_risk giữ đủ quy tắc c9abaef (không gọi cho giá trần/điều khoản/hợp đồng kể cả có SKU)."""
    risk_tool = next(t for t in TOOLS if t["function"]["name"] == "get_stock_risk")
    desc = risk_tool["function"]["description"]
    assert "KHÔNG gọi cho câu chỉ hỏi dự báo bán hàng" in desc
    assert "giá trần, đơn giá trần, điều khoản, quy định, hợp đồng" in desc
    assert "kể cả khi câu có mã SKU" in desc


def test_h2_has_contract_intent_word_boundary_s01_and_sku_price_ceiling(monkeypatch):
    """H2.2–H2.3: 'hàng tồn không' không khớp nhầm 'ton kho'; server ép S01 & W12 sang search_contract_clauses, không gọi get_stock_risk."""
    from types import SimpleNamespace
    from backend.agent import orchestrator as orch
    from backend.core.database import execute_sql

    # R2 (D1 S01): 'hàng tồn không' có chuỗi con 'ton kho' nhưng KHÔNG phải từ 'tồn kho'
    q_s01 = "Mua của NCC giao nhanh (FOODS) mỗi tháng có được hoàn tiền hàng tồn không?"
    assert has_contract_intent(q_s01) is True

    # Câu tồn kho thật sự vẫn không bị gán nhầm ý định hợp đồng
    assert has_contract_intent("Tồn kho cửa hàng CA_1 hiện nay có mặt hàng nào sắp hết không?") is False

    # R3 (Holdout v3 W12): câu SKU + giá trần nhận ý định hợp đồng
    q_w12 = "gia tran HOBBIES_1_147 cua ncc can bang hobbies"
    assert has_contract_intent(q_w12) is True

    # Giả lập LLM cố gọi get_stock_risk cho S01 và W12 -> server phải chặn và ép sang search_contract_clauses
    class _FakeCompletions:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                tc = SimpleNamespace(
                    id="call_bad_risk",
                    function=SimpleNamespace(name="get_stock_risk", arguments=json.dumps({"location_id": "CA_1"})),
                )
                msg = SimpleNamespace(content="", tool_calls=[tc])
            else:
                msg = SimpleNamespace(content="{khong_tim_thay}", tool_calls=None)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=msg)],
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20),
            )

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=_FakeCompletions())

        def with_options(self, **kwargs):
            return self

    from backend.agent import tool_registry as tr

    def _fake_search_contract(**kwargs):
        return {
            "found": True,
            "clauses": [],
            "topic_terms": ["hoàn tiền"],
            "uncovered_topic_terms": ["hoàn tiền"],
            "topic_covered": False,
            "amendment_changes": [],
        }

    monkeypatch.setattr(orch, "OpenAI", _FakeClient)
    monkeypatch.setitem(tr.TOOL_FUNCTIONS, "search_contract_clauses", _fake_search_contract)

    for q_test in (q_s01, q_w12):
        out = run_agent(q_test)
        tcalls = execute_sql(
            "SELECT tool_name FROM agent_tool_calls WHERE run_id = %(rid)s ORDER BY seq ASC",
            {"rid": out["run_id"]},
        )
        names = [r["tool_name"] for r in tcalls]
        assert "get_stock_risk" not in names
        assert "search_contract_clauses" in names


# ============================================================================
# H3: Sửa R4 — câu hợp đồng 2 ý (T01/#1440 và T04)
# ============================================================================

def test_h3_fallback_template_renders_both_subtopics_and_preserves_partial():
    """H3.1–H3.2: Mẫu dự phòng hợp đồng dựng đủ cả 2 vế khi có 2 subtopic_best_labels và giữ nguyên phủ một phần G1.4."""
    cl_1 = {
        "label": "dk_1",
        "chunk_id": 101,
        "contract_id": 1,
        "contract_no": "HĐ-2016/FOOD-FAST",
        "doc_type": "CONTRACT",
        "clause_ref": "Khoản 4.1",
        "clause_no": "4.1",
        "page_start": 2,
        "effective_from": "2016-01-01",
        "text": "Khoản 4.1. Thời gian giao hàng không quá 3 ngày kể từ ngày Bên B xác nhận đơn.",
        "topic_hits": ["giao hàng"],
    }
    cl_2 = {
        "label": "dk_2",
        "chunk_id": 102,
        "contract_id": 1,
        "contract_no": "HĐ-2016/FOOD-FAST",
        "doc_type": "CONTRACT",
        "clause_ref": "Khoản 7.1",
        "clause_no": "7.1",
        "page_start": 3,
        "effective_from": "2016-01-01",
        "text": "Khoản 7.1. Giao hàng trễ: Bên B chịu phạt 0,5% giá trị phần hàng giao trễ cho mỗi ngày trễ, tối đa 8% giá trị đơn hàng.",
        "topic_hits": ["giao trễ", "phạt"],
    }
    res_both = {
        "found": True,
        "clauses": [cl_1, cl_2],
        "topic_terms": ["giao hàng", "giao trễ", "phạt"],
        "topic_covered": True,
        "subtopic_groups": [["giao hàng"], ["giao trễ", "phạt"]],
        "subtopic_best_labels": ["dk_1", "dk_2"],
        "amendment_changes": [],
    }
    slots, by_lbl = build_contract_slots(res_both)
    ans, used, cits = build_contract_fallback_answer(res_both, slots, by_lbl)
    assert "Khoản 4.1" in ans and "3 ngày" in ans
    assert "Khoản 7.1" in ans and "0,5%" in ans and "8%" in ans
    assert [c["clause_ref"] for c in cits] == ["Khoản 4.1", "Khoản 7.1"]

    # Validator báo MULTI_TOPIC_INCOMPLETE nếu mô hình chỉ trích 1 vế
    errs, is_nf = validate_contract_answer(
        "Theo {dk_2.nguon}, phạt giao trễ là 0,5%/ngày và tối đa 8%.",
        res_both,
        slots,
        user_prompt="Thời hạn giao hàng và phạt giao trễ của NCC giao nhanh (FOODS) là bao nhiêu?",
    )
    assert is_nf is False
    assert any(e.startswith("MULTI_TOPIC_INCOMPLETE:") for e in errs)

    # Phủ một phần (G1.4): giữ đúng hành vi trả vế có + báo không tìm thấy vế thiếu
    res_partial = {
        "found": True,
        "clauses": [cl_2],
        "topic_terms": ["giao trễ", "phạt", "bảo hành"],
        "topic_covered": False,
        "partial_topic_coverage": True,
        "covered_subtopic_terms": ["giao trễ", "phạt"],
        "uncovered_subtopic_terms": ["bảo hành"],
        "subtopic_best_labels": ["dk_1"],
        "amendment_changes": [],
    }
    cl_2_partial = dict(cl_2, label="dk_1")
    res_partial["clauses"] = [cl_2_partial]
    p_slots, p_by_lbl = build_contract_slots(res_partial)
    p_ans, _, p_cits = build_contract_fallback_answer(res_partial, p_slots, p_by_lbl)
    assert "Khoản 7.1" in p_ans
    assert "Không tìm thấy điều khoản về «bảo hành»" in p_ans
    assert len(p_cits) == 1


def test_h3_two_topic_retrieval_ranks_primary_clauses_for_t01_and_t04(monkeypatch):
    """H3.3: T01 đưa đủ Khoản 4.1 & 7.1 lên đầu; T04 xếp Khoản 6.1 (Điều 6. Thanh toán) trên Khoản 8.2 dù RRF trả 8.2 trước."""
    from backend.agent.tools import contract_clauses as cc_mod

    cl_41 = {
        "label": "dk_5",
        "chunk_id": 41,
        "contract_id": 1,
        "contract_no": "HĐ-2016/FOOD-FAST",
        "doc_type": "CONTRACT",
        "clause_ref": "Khoản 4.1",
        "clause_no": "4.1",
        "page_start": 2,
        "effective_from": "2016-01-01",
        "text": "Khoản 4.1. Thời gian giao hàng không quá 3 ngày kể từ ngày Bên B xác nhận đơn.",
    }
    cl_61 = {
        "label": "dk_2",
        "chunk_id": 61,
        "contract_id": 1,
        "contract_no": "HĐ-2016/FOOD-FAST",
        "doc_type": "CONTRACT",
        "clause_ref": "Khoản 6.1",
        "clause_no": "6.1",
        "page_start": 2,
        "effective_from": "2016-01-01",
        "text": "Khoản 6.1. Bên A thanh toán bằng chuyển khoản trong vòng 30 ngày kể từ ngày nhận đủ hàng và hóa đơn hợp lệ.",
    }
    cl_71 = {
        "label": "dk_1",
        "chunk_id": 71,
        "contract_id": 1,
        "contract_no": "HĐ-2016/FOOD-FAST",
        "doc_type": "CONTRACT",
        "clause_ref": "Khoản 7.1",
        "clause_no": "7.1",
        "page_start": 3,
        "effective_from": "2016-01-01",
        "text": "Khoản 7.1. Giao hàng trễ: Bên B chịu phạt 0,5% giá trị phần hàng giao trễ cho mỗi ngày trễ, tối đa 8% giá trị đơn hàng.",
    }
    cl_82 = {
        "label": "dk_1",
        "chunk_id": 82,
        "contract_id": 1,
        "contract_no": "HĐ-2016/FOOD-FAST",
        "doc_type": "CONTRACT",
        "clause_ref": "Khoản 8.2",
        "clause_no": "8.2",
        "page_start": 3,
        "effective_from": "2016-01-01",
        "text": "Khoản 8.2. Bên muốn chấm dứt hợp đồng trước hạn phải thông báo bằng văn bản trước 30 ngày. Việc chấm dứt trước hạn không làm miễn trừ nghĩa vụ thanh toán.",
    }
    headings = {
        41: "Điều 4. Giao hàng",
        61: "Điều 6. Thanh toán",
        71: "Điều 7. Phạt vi phạm",
        82: "Điều 8. Hiệu lực hợp đồng",
    }

    def _fake_core_search(query="", **kwargs):
        ql = (query or "").lower()
        # Giả lập RRF trả 8.2 trước 6.1 cho 'thanh toán' và trả 7.1 trước 4.1 cho câu tổng
        if "thanh toán" in ql and "phạt" not in ql:
            cands = [dict(cl_82), dict(cl_61)]
        elif "giao hàng" in ql and "phạt" not in ql:
            cands = [dict(cl_71), dict(cl_41)]
        elif "phạt" in ql and "giao hàng" not in ql and "thanh toán" not in ql:
            cands = [dict(cl_71)]
        else:
            cands = [dict(cl_71), dict(cl_82), dict(cl_61), dict(cl_41)]
        return {
            "found": True,
            "reason": None,
            "as_of": "2016-05-22",
            "supplier": {"id": 1, "code": "SUP_FOODS_FAST", "name": "NCC giao nhanh (FOODS)"},
            "clauses": cands,
        }

    monkeypatch.setattr(cc_mod, "_core_search_contract_clauses", _fake_core_search)
    monkeypatch.setattr(cc_mod, "_fetch_chunk_headings", lambda ids: headings)

    q_t01 = "Thời hạn giao hàng và phạt giao trễ của NCC giao nhanh (FOODS) là bao nhiêu?"
    r_t01 = search_contract_clauses(
        query=q_t01,
        supplier="NCC giao nhanh (FOODS)",
        context={"user_prompt": q_t01},
    )
    assert r_t01["found"] is True
    assert r_t01["topic_covered"] is True
    assert r_t01.get("subtopic_best_labels") == ["dk_1", "dk_2"]
    assert [cl.get("clause_no") for cl in r_t01["clauses"][:2]] == ["4.1", "7.1"]

    q_t04 = "HĐ-2016/FOOD-FAST quy định thời hạn thanh toán và phạt giao trễ thế nào?"
    r_t04 = search_contract_clauses(
        query=q_t04,
        context={"user_prompt": q_t04},
    )
    assert r_t04["found"] is True
    assert r_t04["topic_covered"] is True
    assert r_t04.get("subtopic_best_labels") == ["dk_1", "dk_2"]
    assert [cl.get("clause_no") for cl in r_t04["clauses"][:2]] == ["6.1", "7.1"]
