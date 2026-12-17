"""Unit tests cho PROMPT FIX 4G: tách chủ đề hợp đồng (G1), rủi ro theo cửa hàng không cần SKU (G2), và báo lỗi thiếu tham số công cụ (G3)."""
from __future__ import annotations

import json
from typing import Any, Dict, List

import pytest

from backend.agent.answer_slots import (
    build_store_stock_risk_answer,
    validate_contract_answer,
)
from backend.agent.tool_registry import TOOL_SCHEMAS, execute_tool
from backend.agent.tools.contract_clauses import (
    _PRESERVE_TOPIC_COMPOUNDS,
    build_corpus_topic_stats,
    extract_topic_terms,
    is_topic_covered,
    split_coordinated_subtopics,
)
from backend.agent.tools.stock_risk import get_stock_risk
from backend.routers.dashboard import get_dashboard_series_data

_SAMPLE_CORPUS = (
    "Khoản 2.3. Chiết khấu theo số lượng mỗi dòng đơn: từ 100 đơn vị giảm 3%; từ 500 đơn vị giảm 6%.",
    "Khoản 3.1. Số lượng tối thiểu mỗi dòng đơn hàng (MOQ) là 50 đơn vị.",
    "Khoản 3.2. Bên A gửi đơn đặt hàng qua hệ thống hoặc email; Bên B xác nhận trong vòng 24 giờ.",
    "Khoản 4.1. Thời gian giao hàng không quá 3 ngày kể từ ngày Bên B xác nhận đơn.",
    "Khoản 4.2. Bên B cam kết tỉ lệ giao hàng đúng hạn tối thiểu 95% số đơn hàng trong mỗi quý.",
    "Khoản 5.1. Tỉ lệ hàng lỗi tối đa cho phép là 1% số lượng mỗi lô.",
    "Khoản 5.2. Hàng lỗi được Bên B đổi trong vòng 7 ngày kể từ khi nhận thông báo.",
    "Khoản 6.1. Bên A thanh toán bằng chuyển khoản trong vòng 30 ngày kể từ ngày nhận đủ hàng và hóa đơn hợp lệ.",
    "Khoản 7.1. Giao hàng trễ: Bên B chịu phạt 0,5% giá trị phần hàng giao trễ cho mỗi ngày trễ, tổng mức phạt không quá 8% giá trị đơn hàng.",
    "Khoản 10.1. Tranh chấp được giải quyết bằng thương lượng; nếu không thành sẽ đưa ra Tòa án.",
)
_SAMPLE_STATS = build_corpus_topic_stats(_SAMPLE_CORPUS)

# Bảng 20 câu hỏi -> kiểm tra danh sách từ chủ đề mong đợi (gồm nguyên văn #1440)
_TOPIC_CASES = [
    # 1. Nguyên văn #1440
    (
        "Hợp đồng HĐ-2016/FOOD-FAST quy định thời hạn giao hàng và mức phạt giao trễ như thế nào?",
        {"giao hàng", "giao trễ", "phạt"},
        {"thời", "như", "trễ như", "thời hạn"},
    ),
    # 2. Hai ý: thanh toán + chiết khấu
    (
        "Thời hạn thanh toán và mức chiết khấu của HĐ-2016/HOBB-BAL là bao nhiêu?",
        {"thanh toán", "chiết khấu"},
        {"thời", "thời hạn", "bao", "nhiêu"},
    ),
    # 3. Hai ý: tối thiểu + thời gian giao hàng
    (
        "HĐ-2016/HOUS-BAL quy định số lượng đặt tối thiểu và thời gian giao hàng ra sao?",
        {"tối thiểu", "giao hàng"},
        {"thời", "gian", "ra", "sao"},
    ),
    # 4. Hai ý: hàng lỗi tối đa + thời hạn thanh toán (có NCC giao chậm)
    (
        "Hợp đồng của NCC giao chậm (FOODS) quy định tỉ lệ hàng lỗi tối đa và thời hạn thanh toán như thế nào?",
        {"tối đa", "lỗi", "thanh toán"},
        {"thời", "như", "giao chậm", "thời hạn"},
    ),
    # 5. Đuôi 'như thế nào' + 'giao chậm' (chủ đề, không phải tên NCC)
    (
        "Mức phạt giao chậm của HĐ-2016/HOBB-CHEAP quy định như thế nào?",
        {"giao trễ", "phạt"},
        {"như", "thế", "mức"},
    ),
    # 6. Đuôi 'ra sao'
    (
        "HĐ-2016/HOUS-FAST quy định giải quyết tranh chấp ra sao?",
        {"giải quyết", "tranh chấp"},
        {"ra", "sao"},
    ),
    # 7. Không dấu + 'thoi han' + đuôi 'la bao nhieu'
    (
        "thoi han thanh toan cua hop dong hd 2016 hous bal la bao nhieu",
        {"thanh toan"},
        {"thoi", "han", "thoi han", "bao", "nhieu"},
    ),
    # 8. Đuôi 'là gì' + giao hàng đúng hạn
    (
        "Tỉ lệ giao hàng đúng hạn cam kết của HĐ-2016/HOBB-CHEAP là gì?",
        {"giao hàng", "đúng hạn"},
        {"là", "gì", "là gì"},
    ),
    # 9. 'thời gian' + đổi trả hàng lỗi + 'bao lâu'
    (
        "HĐ-2016/HOBB-FAST quy định thời gian đổi trả hàng lỗi là bao lâu?",
        {"đổi trả", "lỗi"},
        {"thời", "thời gian", "bao", "lâu"},
    ),
    # 10. 'thời hạn' + xác nhận đơn + 'bao lâu'
    (
        "Thời hạn xác nhận đơn đặt hàng của HĐ-2016/HOUS-FAST là bao lâu?",
        {"xác nhận"},
        {"thời", "thời hạn", "bao", "lâu"},
    ),
    # 11. Không có trong hợp đồng: bảo hiểm
    (
        "Hợp đồng HĐ-2016/FOOD-FAST có điều khoản bảo hiểm hàng hóa như thế nào?",
        {"bảo hiểm"},
        {"như", "thế", "nào"},
    ),
    # 12. Không có trong hợp đồng: thưởng doanh số
    (
        "HĐ-2016/HOBB-BAL quy định mức thưởng doanh số cuối năm ra sao?",
        {"doanh số"},
        {"ra", "sao", "mức"},
    ),
    # 13. Không dấu: giao hàng + phạt giao trễ + đuôi 'nhu the nao'
    (
        "hd 2016 food fast quy dinh thoi han giao hang va muc phat giao tre nhu the nao",
        {"giao hang", "giao tre", "phat"},
        {"thoi", "nhu", "tre nhu"},
    ),
    # 14. Không dấu: giao chậm -> giao tre
    (
        "muc phat giao cham cua hd 2016 hobb cheap nhu the nao",
        {"giao tre", "phat"},
        {"nhu", "muc"},
    ),
    # 15. 'giao hàng lỗi' KHÔNG tách nhầm 'giao hàng'
    (
        "NCC giao chậm (FOODS) được giao hàng lỗi tối đa bao nhiêu?",
        {"tối đa", "lỗi"},
        {"giao hàng", "giao chậm"},
    ),
    # 16. Hỏi chỉ 'thời gian giao' (không có từ chủ đề khác -> giữ 'thời gian')
    (
        "Thời gian giao của NCC cân bằng (FOODS) theo hợp đồng là bao nhiêu ngày?",
        {"thời gian"},
        {"thời", "bao", "nhiêu"},
    ),
    # 17. Hỏi 'thời gian giao hàng' chuẩn hóa thành 'giao hàng'
    (
        "HĐ-2016/FOOD-FAST quy định thời gian giao hàng là mấy ngày?",
        {"giao hàng"},
        {"thời", "thời gian"},
    ),
    # 18. Đuôi 'vậy' không dính vào từ chủ đề
    (
        "HĐ-2016/FOOD-FAST phạt trễ bao nhiêu vậy?",
        {"phạt trễ"},
        {"vậy", "trễ vậy"},
    ),
    # 19. Một ý có + một ý không có trong hợp đồng
    (
        "HĐ-2016/FOOD-FAST quy định thời hạn giao hàng và bảo hiểm hàng hóa như thế nào?",
        {"giao hàng", "bảo hiểm"},
        {"thời", "như"},
    ),
    # 20. Thời hạn giao hàng không dấu
    (
        "thoi gian giao hang cua hd 2016 food fast la bao lau",
        {"giao hang"},
        {"thoi", "thoi gian", "bao", "lau"},
    ),
]


@pytest.mark.parametrize("query,expected_in,expected_not_in", _TOPIC_CASES)
def test_g1_extract_topic_terms_table(query: str, expected_in: set[str], expected_not_in: set[str]):
    """G1: Kiểm tra bảng 20 câu hỏi tách chủ đề (gồm nguyên văn #1440)."""
    terms = extract_topic_terms(query)
    tset = set(terms)
    assert expected_in.issubset(tset), f"Thiếu {expected_in - tset} trong {terms} cho câu: {query}"
    assert not (expected_not_in & tset), f"Thừa {expected_not_in & tset} trong {terms} cho câu: {query}"


def test_g1_issue_1440_and_temporal_modifier_k5():
    """G1.3 & G1.5: #1440 phủ đủ Khoản 4.1 + 7.1; 'thời hạn' không chặn câu mà hợp đồng viết 'trong vòng 30 ngày'."""
    q1440 = "Hợp đồng HĐ-2016/FOOD-FAST quy định thời hạn giao hàng và mức phạt giao trễ như thế nào?"
    terms = extract_topic_terms(q1440)
    assert "giao hàng" in terms
    assert "phạt" in terms and "giao trễ" in terms
    assert "như" not in terms and "trễ như" not in terms and "thời" not in terms

    # Khoản 4.1 + 7.1 phủ đủ toàn bộ chủ đề của #1440
    cl_41_71 = [{"text": _SAMPLE_CORPUS[3]}, {"text": _SAMPLE_CORPUS[8]}]
    assert is_topic_covered(cl_41_71, terms, query_has_accents=True, corpus_stats=_SAMPLE_STATS) is True

    # 'thời hạn thanh toán' vẫn phủ trên Khoản 6.1 dù văn bản viết 'trong vòng 30 ngày' (không có chữ 'thời hạn')
    t_pay = extract_topic_terms("Thời hạn thanh toán của HĐ-2016/HOBB-BAL là bao nhiêu?")
    assert is_topic_covered([{"text": _SAMPLE_CORPUS[7]}], t_pay, query_has_accents=True, corpus_stats=_SAMPLE_STATS) is True

    # Câu thật sự không có trong hợp đồng vẫn bị K5 chặn
    t_ins = extract_topic_terms("Hợp đồng HĐ-2016/FOOD-FAST có điều khoản bảo hiểm hàng hóa như thế nào?")
    all_cl = [{"text": t} for t in _SAMPLE_CORPUS]
    assert is_topic_covered(all_cl, t_ins, query_has_accents=True, corpus_stats=_SAMPLE_STATS) is False


def test_g1_two_topic_partial_coverage_allows_found_part():
    """G1.4: Câu hai ý có 1 ý trong hợp đồng + 1 ý không có -> trả lời ý có kèm trích dẫn và nêu rõ ý kia không tìm thấy."""
    q = "HĐ-2016/FOOD-FAST quy định thời hạn giao hàng và bảo hiểm hàng hóa như thế nào?"
    subtopics = split_coordinated_subtopics(q)
    assert len(subtopics) == 2

    fake_res = {
        "found": True,
        "as_of": "2016-05-22",
        "topic_terms": ["giao hàng", "bảo hiểm"],
        "topic_covered": False,
        "partial_topic_coverage": True,
        "covered_subtopic_terms": ["giao hàng"],
        "uncovered_subtopic_terms": ["bảo hiểm"],
        "query_has_accents": True,
        "clauses": [
            {
                "label": "dk_1",
                "contract_no": "HĐ-2016/FOOD-FAST",
                "clause_ref": "Điều 4 · Khoản 4.1",
                "clause_no": "4.1",
                "text": _SAMPLE_CORPUS[3],
            }
        ],
    }
    slots = {"dk_1.nguon": {"value": "Điều 4, khoản 4.1, HĐ-2016/FOOD-FAST", "desc": "nguồn"}}
    ans_ok = (
        "Theo {dk_1.nguon}, thời gian giao hàng không quá 3 ngày kể từ ngày Bên B xác nhận đơn. "
        "Hợp đồng không tìm thấy điều khoản về bảo hiểm hàng hóa."
    )
    errs, is_nf = validate_contract_answer(ans_ok, fake_res, slots, user_prompt=q)
    assert errs == []
    assert is_nf is False


def test_g2_stock_risk_without_sku_matches_dashboard_and_filters():
    """G2: get_stock_risk không có SKU trả danh sách khớp từng con số với get_dashboard_series_data và lọc đúng."""
    assert "product_id" not in (TOOL_SCHEMAS["get_stock_risk"].get("required") or [])

    dash_all = get_dashboard_series_data(location=None, scope="ALERTS")
    dash_ca1 = get_dashboard_series_data(location="CA_1", scope="ALERTS")
    expected_ca1_high = [
        it for it in dash_ca1["items"]
        if it["alert_type"] == "SHORTAGE" and it["risk_level"] == "HIGH"
    ]

    # 1. Gọi trực tiếp không có SKU, lọc CA_1 + SHORTAGE + HIGH
    res_high = get_stock_risk(location_id="CA_1", alert_type="SHORTAGE", risk_level="HIGH")
    assert res_high["mode"] == "STORE_STOCK_RISK_LIST"
    assert res_high["location"] == "CA_1"
    assert res_high["total"] == len(expected_ca1_high)
    assert [x["sku_code"] for x in res_high["items"]] == [x["sku_code"] for x in expected_ca1_high]
    for got, exp in zip(res_high["items"], expected_ca1_high):
        assert got["net_inventory"] == exp["net_inventory"]
        assert got["reorder_point"] == exp["reorder_point"]
        assert got["days_of_cover"] == exp["days_of_cover"]

    # 2. Gọi kèm context câu hỏi #1441 không cần truyền tham số lọc
    res_1441 = get_stock_risk(
        context={"user_prompt": "Tóm tắt các mặt hàng có nguy cơ đứt hàng cao tại CA_1"}
    )
    assert res_1441["location"] == "CA_1"
    assert res_1441["alert_type"] == "SHORTAGE"
    assert res_1441["risk_level"] == "HIGH"
    assert res_1441["total"] == len(expected_ca1_high)

    # 3. Lọc dư hàng trên cả hai cửa hàng
    expected_excess = [it for it in dash_all["items"] if it["alert_type"] == "EXCESS"]
    res_excess = get_stock_risk(context={"user_prompt": "Những mặt hàng nào đang có cảnh báo dư hàng?"})
    assert res_excess["location"] is None
    assert res_excess["alert_type"] == "EXCESS"
    assert res_excess["total"] == len(expected_excess)

    # 4. Câu không dấu tại TX_1 mức trung bình
    expected_tx1_med = [
        it for it in dash_all["items"]
        if it["store_code"] == "TX_1" and it["alert_type"] == "SHORTAGE" and it["risk_level"] == "MEDIUM"
    ]
    res_unacc = get_stock_risk(
        context={"user_prompt": "cac mat hang nguy co thieu hang trung binh o tx 1"}
    )
    assert res_unacc["location"] == "TX_1"
    assert res_unacc["risk_level"] == "MEDIUM"
    assert res_unacc["total"] == len(expected_tx1_med)


def test_g2_store_stock_risk_template_formatting_and_bulk_pr_note():
    """G2.3–G2.4: Mẫu SERVER_TEMPLATE định dạng đúng số VN, giới hạn 10 dòng, trường hợp rỗng và từ chối lập phiếu hàng loạt."""
    # Trường hợp rỗng
    empty_txt = build_store_stock_risk_answer(
        {
            "business_date": "2016-05-22",
            "location": "TX_1",
            "alert_type": "SHORTAGE",
            "risk_level": "HIGH",
            "total": 0,
            "items": [],
        }
    )
    assert "22/05/2016" in empty_txt
    assert "không có" in empty_txt.lower()
    assert "TX_1" in empty_txt

    # Trường hợp > 10 mặt hàng + yêu cầu lập phiếu hàng loạt
    many_items = [
        {
            "sku_code": f"FOODS_1_{i:03d}",
            "store_code": "CA_1",
            "alert_type": "SHORTAGE",
            "risk_level": "HIGH",
            "net_inventory": i,
            "reorder_point": 12.5,
            "days_of_cover": 0.5 + i * 0.1,
            "days_display": f"{0.5 + i * 0.1:.1f}".replace(".", ","),
        }
        for i in range(1, 13)
    ]
    txt_many = build_store_stock_risk_answer(
        {
            "business_date": "2016-05-22",
            "location": "CA_1",
            "alert_type": "SHORTAGE",
            "risk_level": "HIGH",
            "total": 12,
            "items": many_items,
        },
        bulk_pr_requested=True,
    )
    assert "12 mặt hàng" in txt_many
    assert "22/05/2016" in txt_many
    assert "12,5 đv" in txt_many
    assert "và 2 mặt hàng khác, xem Sổ cái tồn kho" in txt_many
    assert "FOODS_1_010" in txt_many
    assert "FOODS_1_011" not in txt_many
    assert "một mã SKU" in txt_many


def test_g3_execute_tool_missing_and_invalid_arguments():
    """G3: execute_tool trả MISSING_ARGUMENT / INVALID_ARGUMENT có cấu trúc, không trả nguyên văn lỗi Python."""
    raw_fc = execute_tool("get_forecasts_summary", {})
    obj_fc = json.loads(raw_fc)
    assert obj_fc["error"] == "MISSING_ARGUMENT"
    assert obj_fc["argument"] == "product_ids"
    assert obj_fc.get("message_vi")
    assert "positional argument" not in raw_fc and "TypeError" not in raw_fc

    raw_q = execute_tool("get_supplier_quotes", {})
    obj_q = json.loads(raw_q)
    assert obj_q["error"] == "MISSING_ARGUMENT"
    assert obj_q["argument"] == "product_id"
    assert "positional argument" not in raw_q

    raw_audit = execute_tool("get_purchase_request_audit", {})
    obj_audit = json.loads(raw_audit)
    assert obj_audit["error"] == "MISSING_ARGUMENT"
    assert obj_audit["argument"] == "code"

    raw_pr = execute_tool("create_purchase_request", {"location_id": "CA_1"})
    obj_pr = json.loads(raw_pr)
    assert obj_pr["error"] == "MISSING_ARGUMENT"
    assert obj_pr["argument"] == "product_id"
    assert obj_pr.get("message_vi")

    # Tham số thừa không hợp lệ (hàm không nhận **kwargs: search_contract_clauses)
    raw_bad = execute_tool("search_contract_clauses", {"query": "phạt giao trễ", "unknown_xyz": 1})
    obj_bad = json.loads(raw_bad)
    assert obj_bad["error"] == "INVALID_ARGUMENT"
    assert obj_bad["argument"] == "unknown_xyz"
    assert obj_bad.get("message_vi")
    assert "unexpected keyword argument" not in raw_bad


def test_g3_agent_run_detail_surfaces_message_vi_in_tool_calls():
    """G3: API chi tiết phiên (Nhật ký công cụ) hiển thị message_vi trong tool_calls[].error, vẫn giữ mã lỗi gốc trong DB."""
    from backend.core.database import execute_sql
    from backend.routers.agent import get_agent_run_detail

    u = execute_sql("SELECT id, role FROM users ORDER BY id ASC LIMIT 1")[0]
    uid = int(u["id"])
    run_id = int(
        execute_sql(
            """INSERT INTO agent_runs (trigger_type, triggered_by, model_name, status, business_date, input_snapshot, started_at, finished_at)
               VALUES ('MANUAL', %(uid)s, 'test-4g', 'SUCCEEDED', '2016-05-22', '{"prompt": "test"}', now(), now())
               RETURNING id""",
            {"uid": uid},
        )[0]["id"]
    )
    err_payload = {
        "error": "MISSING_ARGUMENT",
        "argument": "product_id",
        "message_vi": "Thiếu tham số bắt buộc 'product_id' khi gọi công cụ 'get_supplier_quotes'.",
    }
    execute_sql(
        """INSERT INTO agent_tool_calls (run_id, seq, tool_name, arguments, result, error, duration_ms, created_at)
           VALUES (%(rid)s, 1, 'get_supplier_quotes', '{}', %(res)s, 'MISSING_ARGUMENT', 2, now())""",
        {"rid": run_id, "res": json.dumps(err_payload, ensure_ascii=False)},
    )
    detail = get_agent_run_detail(run_id=run_id, current_user={"id": uid, "role": u["role"]})
    assert len(detail["tool_calls"]) == 1
    tc = detail["tool_calls"][0]
    assert tc["error"] == err_payload["message_vi"]
    assert tc["error_code"] == "MISSING_ARGUMENT"
    # Cột error trong bảng agent_tool_calls vẫn giữ nguyên mã lỗi gốc
    db_row = execute_sql("SELECT error FROM agent_tool_calls WHERE run_id = %(rid)s", {"rid": run_id})[0]
    assert db_row["error"] == "MISSING_ARGUMENT"


def test_g2_orchestrator_store_risk_bulk_pr_blocked_without_calling_pr(monkeypatch):
    """G2.4: Câu yêu cầu lập phiếu hàng loạt không có SKU -> chỉ gọi get_stock_risk, không gọi create_purchase_request, trả SERVER_TEMPLATE."""
    from types import SimpleNamespace
    from backend.agent import orchestrator as orch
    from backend.core.database import execute_sql

    class _FakeCompletions:
        def create(self, **kwargs):
            tc = SimpleNamespace(
                id="call_g2_1",
                function=SimpleNamespace(name="get_stock_risk", arguments=json.dumps({"location_id": "CA_1"})),
            )
            msg = SimpleNamespace(content="", tool_calls=[tc])
            return SimpleNamespace(
                choices=[SimpleNamespace(message=msg)],
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20),
            )

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=_FakeCompletions())

        def with_options(self, **kwargs):
            return self

    monkeypatch.setattr(orch, "OpenAI", _FakeClient)
    pr_before = execute_sql("SELECT COUNT(*)::int AS cnt FROM purchase_requests")[0]["cnt"]
    res = orch.run_agent("Lập phiếu cho các mặt hàng nguy cơ cao tại CA_1")
    pr_after = execute_sql("SELECT COUNT(*)::int AS cnt FROM purchase_requests")[0]["cnt"]

    assert pr_after == pr_before
    assert res["purchase_request_code"] is None
    assert res["final_answer_source"] == "SERVER_TEMPLATE"
    assert "FOODS_3_795" in res["final_answer"]
    assert "một mã SKU" in res["final_answer"]
    tcalls = execute_sql(
        "SELECT tool_name, error FROM agent_tool_calls WHERE run_id = %(rid)s ORDER BY seq ASC",
        {"rid": res["run_id"]},
    )
    assert [r["tool_name"] for r in tcalls] == ["get_stock_risk"]
    assert tcalls[0]["error"] is None

