"""Bộ 4 test không cần mô hình cho FIX 3B2 (S1–S3)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

from backend.agent.answer_slots import (
    build_answer_slots,
    format_option_unit_price,
    validate_forecast_answered,
)
from backend.agent.orchestrator import build_server_fallback_answer
from backend.agent.tools.forecast_summary import get_forecasts_summary
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.database import execute_sql
from backend.scripts.confirm_terms_from_answer_key import confirm_matching_terms_in_test_db

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
P1_PROMPT = "Tuần sau FOODS_3_795 ở CA_1 bán bao nhiêu, nếu thiếu hàng thì lập phiếu đề xuất"


@pytest.fixture
def confirmed_terms():
    pending_before = [
        int(r["id"])
        for r in execute_sql("SELECT id FROM contract_terms WHERE status = 'PENDING'")
    ]
    res = confirm_matching_terms_in_test_db()
    assert res["confirmed"] > 0 or not pending_before
    try:
        yield res
    finally:
        if pending_before:
            execute_sql(
                """UPDATE contract_terms
                   SET status = 'PENDING', confirmed_by = NULL, confirmed_at = NULL
                   WHERE id = ANY(%(ids)s)""",
                {"ids": pending_before},
            )


# 1. Phiên P1 (có dự báo 7 ngày, có phương án bị loại) -> mẫu server bắt buộc mở đầu bằng câu dự báo có "22,9"
def test_template_includes_forecast(confirmed_terms):
    fc = get_forecasts_summary(product_ids=["FOODS_3_795"], location_id="CA_1", horizon_days=7)
    rk = get_stock_risk("FOODS_3_795", "CA_1")
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1")
    fake_pr: Dict[str, Any] = {
        "code": "PR-20160522-9001",
        "status": "DRAFT",
        "recommended_option": ev["recommended_option"],
        "qty": 119,
        "unit_price": 1.58,
        "total_value": 188.15,
        "currency": "USD",
    }
    history = [
        ("get_forecasts_summary", fc),
        ("get_stock_risk", rk),
        ("evaluate_supplier_options", ev),
        ("create_purchase_request", fake_pr),
    ]
    fb = build_server_fallback_answer(
        history,
        created_pr_code="PR-20160522-9001",
        user_prompt=P1_PROMPT,
        has_pr_intent=True,
    )
    assert fb.startswith("Dự báo nhu cầu FOODS_3_795 tại CA_1 tuần sau"), fb
    assert "22,9" in fb, fb
    assert "15,3–34,9" in fb, fb
    assert "PR-20160522-9001" in fb and "1,95" in fb and "1,85" in fb, fb


# 2. Câu K1 nguyên văn từ báo cáo 3B (thiếu số dự báo) với câu hỏi P1 -> vi phạm FORECAST_NOT_ANSWERED
def test_forecast_not_answered_validator(confirmed_terms):
    fc = get_forecasts_summary(product_ids=["FOODS_3_795"], location_id="CA_1", horizon_days=7)
    rk = get_stock_risk("FOODS_3_795", "CA_1")
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1")
    history = [("get_forecasts_summary", fc), ("get_stock_risk", rk), ("evaluate_supplier_options", ev)]
    slots, _ = build_answer_slots(history, created_pr_code="PR-20261204-0001", has_pr_intent=True)

    # Nguyên văn câu K1 từ báo cáo 3B (không có số dự báo 22,9)
    k1_old_3b = (
        "Tồn kho FOODS_3_795 tại CA_1 hiện còn 1 đv, rủi ro mức Cao. "
        "Đã lập phiếu PR-20261204-0001 (trạng thái Nháp, cần người quản lý phê duyệt) theo phương án khuyến nghị "
        "NCC cân bằng (FOODS), giao 7 ngày, đơn giá 1,63 USD (sau chiết khấu 3%: 1,58 USD), 119 đv, tổng 188,15 USD, "
        "giao dự kiến 29/05/2016. NCC giao nhanh (FOODS) bị loại vì đơn giá 1,95 USD vượt giá trần 1,85 USD "
        "(Phụ lục 01, HĐ-2016/FOOD-FAST)."
    )
    errs_model = validate_forecast_answered(
        k1_old_3b,
        k1_old_3b,
        slots=slots,
        tool_results=history,
        user_prompt=P1_PROMPT,
        is_slot_mode=False,
    )
    assert any("FORECAST_NOT_ANSWERED" in e for e in errs_model), errs_model

    # Kiểm tra cả chế độ MODEL_SLOTS (không dùng ô {du_bao_7.*})
    raw_no_fc = "Đã lập phiếu {phieu.ma} theo phương án {pa_khuyen_nghi.ten}, {hop_dong.loai_tru}."
    errs_slot = validate_forecast_answered(
        raw_no_fc,
        raw_no_fc,
        slots=slots,
        user_prompt=P1_PROMPT,
        is_slot_mode=True,
    )
    assert any("FORECAST_NOT_ANSWERED" in e for e in errs_slot), errs_slot

    # Có ô {du_bao_7.tb} thì hợp lệ
    raw_with_fc = "Dự báo tuần sau là {du_bao_7.tb}. Đã lập phiếu {phieu.ma}."
    assert validate_forecast_answered(raw_with_fc, raw_with_fc, slots=slots, user_prompt=P1_PROMPT, is_slot_mode=True) == []


# 3. Định dạng giá thống nhất S3.1 cho cả 3 nguồn chiết khấu + NCC giao chậm (FOODS) trên FOODS_3_795
def test_price_format_consistent(confirmed_terms):
    assert format_option_unit_price({"base_unit_price": 2.22, "net_unit_price": 2.22, "discount_source": "NONE"}) == "2,22 USD"
    assert (
        format_option_unit_price(
            {
                "base_unit_price": 2.22,
                "net_unit_price": 2.15,
                "discount_source": "CONTRACT",
                "discount_pct": 3,
                "discount_clause": "khoản 2.3 HĐ-2016/FOOD-CHEAP",
            }
        )
        == "2,22 USD (chiết khấu 3% theo khoản 2.3: 2,15 USD)"
    )
    assert (
        format_option_unit_price(
            {
                "base_unit_price": 1.95,
                "net_unit_price": 1.89,
                "discount_source": "QUOTE_BREAK",
                "discount_pct": 3.1,
            }
        )
        == "1,95 USD (giá theo bậc số lượng trong báo giá: 1,89 USD)"
    )

    # Kiểm tra trực tiếp trên FOODS_3_795 @ CA_1 (đã xác nhận): NCC giao chậm (FOODS) có 2,22 USD -> 2,15 USD (3% khoản 2.3)
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1")
    rk = get_stock_risk("FOODS_3_795", "CA_1")
    cheap = next(s for s in ev["all_ranked_suppliers"] if s["supplier_code"] == "SUP_FOOD_CHEAP")
    cheap_fmt = format_option_unit_price(cheap)
    assert cheap_fmt == "2,22 USD (chiết khấu 3% theo khoản 2.3: 2,15 USD)", cheap_fmt

    fb_p4 = build_server_fallback_answer([("get_stock_risk", rk), ("evaluate_supplier_options", ev)])
    assert "2,22 USD (chiết khấu 3% theo khoản 2.3: 2,15 USD)" in fb_p4, fb_p4
    assert "1,63 USD (chiết khấu 3% theo khoản 2.3: 1,58 USD)" in fb_p4, fb_p4


# 4. Script confirm_terms_from_answer_key.py từ chối DB tên 'procurement' khi không có cờ --i-know-this-is-production
def test_confirm_script_refuses_production():
    script_path = ROOT_DIR / "backend" / "scripts" / "confirm_terms_from_answer_key.py"
    env = dict(os.environ)
    env["DATABASE_URL"] = "postgresql+psycopg://app:postgreSQL123@localhost:5432/procurement"
    env["POSTGRES_DB"] = "procurement"

    proc = subprocess.run(
        [sys.executable, str(script_path)],
        cwd=str(ROOT_DIR),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode != 0, f"Script phải thoát lỗi khi DB là procurement! stdout={proc.stdout}"
    combined = (proc.stderr + "\n" + proc.stdout).lower()
    assert "procurement" in combined and "--i-know-this-is-production" in combined, combined
