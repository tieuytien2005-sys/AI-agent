"""Tests Fix 13B: A1 (PR_CLAIM_WITHOUT_CREATE), A2 (INTERNAL_LEAK), A3 (UNIT_AFTER_SLOT), A4 (MISSING_BASIS)."""
import re

import httpx
import pytest

import backend.core.config as config
from backend.agent.answer_slots import (
    build_answer_slots,
    format_recommendation_basis,
    validate_answer_safety_rules,
    validate_slot_answer,
)
from backend.agent.orchestrator import build_server_fallback_answer, run_agent
from backend.agent.tools.stock_risk import get_stock_risk
from backend.core.database import execute_sql
from backend.tests.test_agent_timeout import _FakeLLMServer


def _ollama_ok() -> bool:
    try:
        execute_sql("SELECT 1;")
        r = httpx.get(f"{config.OLLAMA_BASE_URL.rstrip('/')}/models", timeout=2.0)
        return r.status_code == 200
    except Exception:
        return False


def _p4_like_history():
    return [
        (
            "get_stock_risk",
            {
                "sku_code": "FOODS_3_795",
                "store_code": "CA_1",
                "on_hand": 1,
                "on_order": 0,
                "net_inventory": 1,
                "days_of_cover": 0.3,
                "reorder_point": 13.0,
                "order_up_to": 103.7,
                "risk_level": "HIGH",
                "recommended_qty": 103,
                "projected_stockout_date": "2016-05-22",
                "recommended_option": {
                    "option_type": "FASTEST",
                    "recommendation_basis": "URGENCY",
                    "supplier_id": 1,
                    "supplier_name": "NCC giao nhanh (FOODS)",
                    "lead_time_days": 3,
                    "unit_price": 1.89,
                    "qty": 103,
                    "total_value": 194.67,
                    "currency": "USD",
                    "expected_delivery_date": "2016-05-25",
                    "score": 76.51,
                },
            },
        ),
        (
            "evaluate_supplier_options",
            {
                "sku_code": "FOODS_3_795",
                "store_code": "CA_1",
                "recommended_option": "FASTEST",
                "recommendation_basis": "URGENCY",
                "stockout_date_estimate": "2016-05-22",
                "currency": "USD",
                "options": {
                    "FASTEST": {
                        "supplier_id": 1,
                        "supplier_name": "NCC giao nhanh (FOODS)",
                        "lead_time_days": 3,
                        "unit_price": 1.89,
                        "qty": 103,
                        "total_value": 194.67,
                        "currency": "USD",
                        "expected_delivery_date": "2016-05-25",
                        "score": 76.51,
                    },
                    "BALANCED": {
                        "supplier_id": 2,
                        "supplier_name": "NCC cân bằng (FOODS)",
                        "lead_time_days": 7,
                        "unit_price": 1.58,
                        "qty": 119,
                        "total_value": 188.02,
                        "currency": "USD",
                        "expected_delivery_date": "2016-05-29",
                        "score": 84.86,
                    },
                    "CHEAPEST": {
                        "supplier_id": 2,
                        "supplier_name": "NCC cân bằng (FOODS)",
                        "lead_time_days": 7,
                        "unit_price": 1.58,
                        "qty": 119,
                        "total_value": 188.02,
                        "currency": "USD",
                        "expected_delivery_date": "2016-05-29",
                        "score": 84.86,
                    },
                },
            },
        ),
    ]


def test_pr_claim_session93(monkeypatch):
    """1. Nguyên văn câu phiên #93 khi chưa lập phiếu -> PR_CLAIM_WITHOUT_CREATE (và chặn cả trên nhánh MODEL)."""
    s93_text = (
        "Bước 1: `get_stock_risk` đã xác định mức rủi ro trung bình.\n"
        "Bước 7: Phiếu đề xuất mua hàng ở trạng thái DRAFT đã được tạo nhưng chưa được phê duyệt."
    )
    errs = validate_answer_safety_rules(s93_text, has_created_pr=False)
    assert any("PR_CLAIM_WITHOUT_CREATE" in e for e in errs), errs
    assert any("INTERNAL_LEAK" in e for e in errs), errs

    # Các mẫu khẳng định khác
    for sample in (
        "Đã lập phiếu cho FOODS_3_625.",
        "Hệ thống đã tạo phiếu đề xuất.",
        "Đã tạo đề xuất mua hàng.",
        "Đã lập đề xuất ở trạng thái Nháp.",
        "Phiếu mua hàng đã được lập thành công.",
        "Mã phiếu PR-20261128-0001 đang chờ duyệt.",
    ):
        e = validate_answer_safety_rules(sample, has_created_pr=False)
        assert any("PR_CLAIM_WITHOUT_CREATE" in x for x in e), f"Không bắt được: {sample}"

    # Kiểm tra nhánh MODEL (VIEWER) viết lại rồi fallback khi vẫn vi phạm PR_CLAIM_WITHOUT_CREATE
    def bad_viewer_responder(call_idx: int, _payload, _stop):
        return {
            "id": f"v-{call_idx}",
            "object": "chat.completion",
            "created": 1,
            "model": "fake",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "Tài khoản Quan sát không có quyền nhưng hệ thống đã lập phiếu cho FOODS_3_795.",
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60},
        }

    viewer_id = execute_sql("SELECT id FROM users WHERE email = 'viewer@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(bad_viewer_responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        # Dùng câu hỏi không mang ý định lập phiếu để đi vào nhánh MODEL (RAG 3B 0.5 đã cắt đường lập phiếu của VIEWER về mẫu server)
        res = run_agent("Tình hình tồn kho FOODS_3_795 ở CA_1 thế nào?", user_id=viewer_id, user_role="VIEWER")
    assert res["final_answer_source"] == "SERVER_TEMPLATE"
    assert res["final_answer_rewrites"] == 1
    assert any("PR_CLAIM_WITHOUT_CREATE" in e for e in res["final_answer_validation_errors"])
    assert "đã lập phiếu" not in (res["final_answer"] or "").lower()


def test_pr_claim_allowed_phrases():
    """2. Câu P5 nguyên văn và các câu phủ định/giả định KHÔNG vi phạm PR_CLAIM_WITHOUT_CREATE."""
    allowed = [
        "Tài khoản quan sát không có quyền lập phiếu đề xuất mua hàng trực tiếp. Bạn cần liên hệ với nhân viên có quyền quản lý để tạo phiếu đề xuất ở trạng thái DRAFT.",
        "Chưa cần lập phiếu.",
        "Không cần lập phiếu vì tổng tồn đủ.",
        "Bạn có thể lập phiếu đề xuất nếu muốn.",
        "Chỉ được lập phiếu ở trạng thái Nháp (DRAFT) chờ quản lý duyệt.",
    ]
    for txt in allowed:
        errs = validate_answer_safety_rules(txt, has_created_pr=False)
        assert errs == [], f"Chặn nhầm '{txt}': {errs}"


def test_pr_claim_after_create_ok():
    """3. Phiên có lập phiếu thành công -> 'Đã lập phiếu PR-20261128-0001…' không vi phạm."""
    errs = validate_answer_safety_rules(
        "Đã lập phiếu PR-20261128-0001 ở trạng thái Nháp (chờ người quản lý phê duyệt).",
        has_created_pr=True,
    )
    assert errs == [], errs


def test_internal_leak():
    """4. 'Bước 1: …' ở đầu dòng và '`get_stock_risk`' vi phạm INTERNAL_LEAK; 'bước tiếp theo…' không vi phạm."""
    e_step = validate_answer_safety_rules("Bước 1: Kiểm tra tồn kho FOODS_3_625.", has_created_pr=False)
    assert any("INTERNAL_LEAK" in e for e in e_step), e_step

    e_tool = validate_answer_safety_rules("Kết quả từ `get_stock_risk` cho thấy tồn kho đủ.", has_created_pr=False)
    assert any("INTERNAL_LEAK" in e for e in e_tool), e_tool

    e_rag = validate_answer_safety_rules("Công cụ search_contract_clauses trả về điều khoản 2.1.", has_created_pr=False)
    assert any("INTERNAL_LEAK" in e for e in e_rag), e_rag

    e_ok = validate_answer_safety_rules("bước tiếp theo là kiểm tra hàng về trong tuần tới.", has_created_pr=False)
    assert e_ok == [], e_ok


def test_unit_after_slot():
    """5. Đơn vị ngay sau ô có unit hoặc VND/kg vi phạm UNIT_AFTER_SLOT; đúng định dạng thì qua."""
    slots, opt_sids = build_answer_slots(_p4_like_history())
    assert slots["pa_khuyen_nghi.don_gia"]["unit"] == "USD"
    assert slots["pa_khuyen_nghi.so_luong"]["unit"] == "đv"
    assert slots["pa_khuyen_nghi.thoi_gian_giao"]["unit"] == "ngày"
    assert slots["pa_khuyen_nghi.co_so"]["unit"] == ""

    e_vnd = validate_slot_answer(
        "Khuyến nghị {pa_khuyen_nghi.ten}, đơn giá {pa_khuyen_nghi.don_gia} VND/kg.",
        slots,
        opt_sids,
    )
    assert any("UNIT_AFTER_SLOT" in e for e in e_vnd), e_vnd

    e_slash = validate_slot_answer(
        "Khuyến nghị {pa_khuyen_nghi.ten}, đơn giá {pa_khuyen_nghi.don_gia}/đv.",
        slots,
        opt_sids,
    )
    assert any("UNIT_AFTER_SLOT" in e for e in e_slash), e_slash

    e_ok = validate_slot_answer(
        "Khuyến nghị {pa_khuyen_nghi.ten}, đơn giá {pa_khuyen_nghi.don_gia}, tổng {pa_khuyen_nghi.tong_tien}.",
        slots,
        opt_sids,
    )
    assert e_ok == [], e_ok


def test_missing_basis_urgency():
    """6. Tình huống P4 (URGENCY 76,51 vs 84,86): thiếu {pa_khuyen_nghi.co_so} -> MISSING_BASIS; có ô này -> hợp lệ."""
    hist = _p4_like_history()
    slots, opt_sids = build_answer_slots(hist)
    expected_co_so = "khẩn cấp: dự kiến hết hàng 22/05/2016, không phương án nào về kịp; chọn phương án về sớm nhất (25/05/2016)"
    assert slots["pa_khuyen_nghi.co_so"]["value"] == expected_co_so

    # Kiểm tra cả nhánh get_stock_risk riêng lẻ và format_recommendation_basis
    rk_real = get_stock_risk("FOODS_3_795", "CA_1", context={"business_date": "2016-05-22"})
    rk_slots, _ = build_answer_slots([("get_stock_risk", rk_real)])
    assert "pa_khuyen_nghi.co_so" in rk_slots
    assert format_recommendation_basis("SCORE") == "có điểm tổng hợp cao nhất"
    assert format_recommendation_basis("URGENCY", None) == "khẩn cấp: chọn phương án về sớm nhất"
    assert format_recommendation_basis("MANUAL_OVERRIDE") == "MANUAL_OVERRIDE"

    raw_missing = (
        "- Khuyến nghị: {pa_khuyen_nghi.ten}, đơn giá {pa_khuyen_nghi.don_gia}, điểm {pa_khuyen_nghi.diem}.\n"
        "- Cân bằng: {pa_can_bang.ten}, đơn giá {pa_can_bang.don_gia}, điểm {pa_can_bang.diem}."
    )
    errs_missing = validate_slot_answer(raw_missing, slots, opt_sids)
    assert any("MISSING_BASIS" in e for e in errs_missing), errs_missing

    raw_ok = (
        "- Khuyến nghị ({pa_khuyen_nghi.co_so}): {pa_khuyen_nghi.ten}, đơn giá {pa_khuyen_nghi.don_gia}, điểm {pa_khuyen_nghi.diem}.\n"
        "- Cân bằng: {pa_can_bang.ten}, đơn giá {pa_can_bang.don_gia}, điểm {pa_can_bang.diem}."
    )
    errs_ok = validate_slot_answer(raw_ok, slots, opt_sids)
    assert errs_ok == [], errs_ok

    # Mẫu server cũng phải chứa co_so
    fb = build_server_fallback_answer(hist, created_pr_code=None)
    assert expected_co_so in fb, fb


@pytest.mark.llm
@pytest.mark.timeout(240)
@pytest.mark.skipif(not _ollama_ok(), reason="Ollama không hoạt động.")
def test_llm_session93_replay():
    """7. Chạy lại câu phiên #93 bằng MANAGER: 5 điều kiện bắt buộc."""
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    prompt = "nhu cầu mua hàng tháng sau của FOODS_3_625 ở CA_1 và kiểm tra có cần lập phiếu không"
    res = run_agent(prompt=prompt, user_id=mgr_id, user_role="MANAGER")
    assert res["status"] == "SUCCEEDED", res
    assert res["purchase_request_code"] is None, res

    ans = res.get("final_answer") or res.get("response") or ""
    assert validate_answer_safety_rules(ans, has_created_pr=False) == [], ans
    ans_low = ans.lower()
    assert any(k in ans_low for k in ("không cần đặt thêm", "không cần lập phiếu", "không lập phiếu")), ans
    assert re.search(r"(?<!\d)0(?!\d)", ans), f"Thiếu số lượng 0 trong câu trả lời: {ans}"
    assert re.search(r"(?<!\d)100(?!\d)", ans), f"Thiếu 100 đv đang về trong câu trả lời: {ans}"
    assert "51,9" in ans, f"Thiếu dự báo 28 ngày (51,9) trong câu trả lời: {ans}"


@pytest.mark.llm
@pytest.mark.timeout(240)
@pytest.mark.skipif(not _ollama_ok(), reason="Ollama không hoạt động.")
def test_llm_p4_units_and_basis():
    """8. Chạy lại P4 (cập nhật theo C1): không có VND/kg, có nêu 'không phương án nào về kịp' hoặc 'về sớm nhất'."""
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    prompt = "Đánh giá báo giá và xếp hạng 3 phương án nhà cung cấp cho FOODS_3_795 ở CA_1"
    res = run_agent(prompt=prompt, user_id=mgr_id, user_role="MANAGER")
    assert res["status"] == "SUCCEEDED", res
    ans = res.get("final_answer") or res.get("response") or ""
    assert not re.search(r"\b(?:vnd|kg)\b", ans, re.IGNORECASE), f"Còn VND/kg trong P4: {ans}"
    ans_low = ans.lower()
    assert "không phương án nào về kịp" in ans_low or "về sớm nhất" in ans_low, f"Thiếu lý do khẩn cấp đúng C1 trong P4: {ans}"
    assert "về kịp trước ngày dự kiến hết hàng 22/05/2016" not in ans_low, ans
