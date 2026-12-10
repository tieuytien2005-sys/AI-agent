"""Tests Fix 14C (E1–E6): 4 test không cần LLM + 1 test Qwen giải thích chọn NCC nhanh thay vì NCC rẻ."""
import pytest

from backend.agent.answer_slots import (
    build_answer_slots,
    build_slot_prompt_instruction,
    validate_answer_fragment,
    validate_slot_answer,
)
from backend.agent.orchestrator import build_server_fallback_answer, run_agent
from backend.agent.tools.forecast_summary import get_forecasts_summary
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.database import execute_sql

EXPLAIN_PROMPT = (
    "Giải thích tại sao trong trường hợp cấp bách cần chọn NCC giao nhanh "
    "thay vì NCC giá rẻ cho mặt hàng FOODS_3_795 tại CA_1."
)


def _foods_3_795_history():
    rk = get_stock_risk("FOODS_3_795", "CA_1", context={"business_date": "2016-05-22"})
    fc = get_forecasts_summary("FOODS_3_795", "CA_1", horizon_days=14, context={"business_date": "2016-05-22"})
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context={"business_date": "2016-05-22"})
    return [("get_stock_risk", rk), ("get_forecasts_summary", fc), ("evaluate_supplier_options", ev)]


def test_compare_slots_foods_3_795():
    """14C.1: Với dữ liệu FOODS_3_795 @ CA_1 (giống P4), các ô so_sanh.* khớp 25/05, 29/05, 4 ngày, 22/05, 13 đv, 6,65 USD."""
    hist = _foods_3_795_history()
    slots, _ = build_answer_slots(hist)

    assert "25/05/2016" in slots["so_sanh.ngay_ve"]["value"]
    assert "29/05/2016" in slots["so_sanh.ngay_ve"]["value"]
    assert "NCC giao nhanh (FOODS)" in slots["so_sanh.ngay_ve"]["value"]
    assert "NCC cân bằng (FOODS)" in slots["so_sanh.ngay_ve"]["value"]
    assert slots["so_sanh.chenh_ngay"]["value"] == "về sớm hơn 4 ngày"
    assert slots["so_sanh.het_hang"]["value"] == "dự kiến hết hàng 22/05/2016"
    assert slots["so_sanh.thieu_tranh_duoc"]["value"] == "khoảng 13 đv nhu cầu trong 4 ngày chênh lệch"
    assert slots["so_sanh.chenh_tien"]["value"] == "tổng tiền cao hơn 6,65 USD (194,67 so với 188,02 USD)"

    # Kiểm tra nhánh cùng một nhà cung cấp
    ev_same = {
        "options": {
            "FASTEST": {"supplier_id": 1, "supplier_name": "NCC A", "expected_delivery_date": "2016-05-25", "lead_time_days": 3, "total_value": 100.0, "currency": "USD"},
            "CHEAPEST": {"supplier_id": 1, "supplier_name": "NCC A", "expected_delivery_date": "2016-05-25", "lead_time_days": 3, "total_value": 100.0, "currency": "USD"},
        },
        "recommended_option": "FASTEST",
    }
    s_same, _ = build_answer_slots([("evaluate_supplier_options", ev_same)])
    assert "cùng một nhà cung cấp" in s_same["so_sanh.ngay_ve"]["value"]
    assert "cùng một nhà cung cấp" in s_same["so_sanh.chenh_ngay"]["value"]


def test_answer_fragment_rule():
    """14C.2: Mảnh câu 14B vi phạm ANSWER_FRAGMENT; câu mẫu E5 không vi phạm."""
    hist = _foods_3_795_history()
    slots, _ = build_answer_slots(hist)

    bad_14b = "trạng thái Nháp khẩn cấp: dự kiến hết hàng 22/05/2016, không phương án nào về kịp; chọn phương án về sớm nhất (25/05/2016)"
    errs_bad = validate_answer_fragment(bad_14b, slots=slots, user_prompt=EXPLAIN_PROMPT)
    assert any("ANSWER_FRAGMENT" in e for e in errs_bad), errs_bad

    # Mảnh câu chỉ gồm nguyên giá trị 1 ô cũng vi phạm
    single_slot_val = slots["pa_khuyen_nghi.co_so"]["value"]
    errs_single = validate_answer_fragment(single_slot_val, slots=slots, user_prompt=EXPLAIN_PROMPT)
    assert any("ANSWER_FRAGMENT" in e for e in errs_single), errs_single

    # Câu mẫu E5 đạt sạch
    fb_e5 = build_server_fallback_answer(hist, created_pr_code=None, user_prompt=EXPLAIN_PROMPT)
    assert "FOODS_3_795" in fb_e5
    assert "25/05/2016" in fb_e5 and "29/05/2016" in fb_e5 and "22/05/2016" in fb_e5
    assert "6,65 USD" in fb_e5
    assert validate_answer_fragment(fb_e5, slots=slots, user_prompt=EXPLAIN_PROMPT) == []


def test_nhap_hint_only_with_pr():
    """14C.3: Hướng dẫn viết ô KHÔNG chứa 'trạng thái Nháp' khi không có {phieu.ma}, và CÓ khi đã lập phiếu."""
    hist = _foods_3_795_history()
    slots_no_pr, _ = build_answer_slots(hist, created_pr_code=None)
    assert "phieu.ma" not in slots_no_pr
    sys_no, usr_no = build_slot_prompt_instruction(slots_no_pr, user_prompt=EXPLAIN_PROMPT)
    assert "trạng thái Nháp" not in sys_no
    assert "trạng thái Nháp" not in usr_no

    slots_pr, _ = build_answer_slots(hist, created_pr_code="PR-20261129-0001")
    assert "phieu.ma" in slots_pr
    sys_pr, _ = build_slot_prompt_instruction(slots_pr, created_pr_code="PR-20261129-0001", user_prompt="Lập phiếu FOODS_3_795")
    assert "trạng thái Nháp" in sys_pr


def test_excess_no_duplicate_days():
    """14C.4: Chỉ dùng {rui_ro.ly_do_du} KHÔNG vi phạm EXCESS_WRONG_DAYS; khi on_order=0, ton.du_ban_ngay bỏ '(tính cả hàng đang về)'."""
    rk_oo = get_stock_risk("HOBBIES_1_329", "CA_1", context={"business_date": "2016-05-22"})
    slots_oo, opt_oo = build_answer_slots([("get_stock_risk", rk_oo)])
    raw_clean = (
        "HOBBIES_1_329 tại CA_1 đang ở trạng thái {rui_ro.loai} mức {rui_ro.muc} "
        "do {rui_ro.ly_do_du}. Gợi ý: {de_xuat.hanh_dong}; không lập phiếu."
    )
    errs = validate_slot_answer(
        raw_clean,
        slots_oo,
        opt_oo,
        user_prompt="HOBBIES_1_329 ở CA_1 có bị dư hàng không?",
    )
    assert errs == [], errs
    assert "(tính cả hàng đang về)" in slots_oo["ton.du_ban_ngay"]["value"]

    rk_no = get_stock_risk("HOBBIES_1_201", "TX_1", context={"business_date": "2016-05-22"})
    slots_no, _ = build_answer_slots([("get_stock_risk", rk_no)])
    assert "(tính cả hàng đang về)" not in slots_no["ton.du_ban_ngay"]["value"]
    assert slots_no["ton.du_ban_ngay"]["value"] == "59,6 ngày"


def assert_explain_fast_vs_cheap_ok(res: dict, tools_called: list[str]) -> None:
    """5 điều kiện nghiệm thu X1 / test 5."""
    ans = str(res.get("final_answer") or "")
    assert res["status"] == "SUCCEEDED", res
    assert "evaluate_supplier_options" in tools_called, tools_called
    has_dates = ("25/05/2016" in ans and "29/05/2016" in ans)
    has_lt = ("3 ngày" in ans and "7 ngày" in ans)
    assert has_dates or has_lt, ans
    assert "22/05/2016" in ans, ans
    assert "FOODS_3_795" in ans, ans
    assert res.get("purchase_request_code") is None, res


@pytest.mark.llm
def test_llm_explain_fast_vs_cheap():
    """14C.5 (cần Qwen): Giải thích chọn NCC giao nhanh thay vì NCC giá rẻ cho FOODS_3_795 tại CA_1."""
    res = run_agent(prompt=EXPLAIN_PROMPT, user_id=1)
    tc_rows = execute_sql(
        "SELECT tool_name FROM agent_tool_calls WHERE run_id = %(rid)s ORDER BY seq",
        {"rid": res["run_id"]},
    )
    tools_called = [str(r["tool_name"]) for r in tc_rows]
    assert_explain_fast_vs_cheap_ok(res, tools_called)
