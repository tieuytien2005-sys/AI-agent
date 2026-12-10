"""Bộ test Fix 4C (S1) — Phân loại nguồn phiếu (origin), tách nguồn trong kiem_toan.tong_hop và ưu tiên hiển thị."""
from __future__ import annotations

import pytest

from backend.agent.answer_slots import (
    _format_audit_row_line,
    build_audit_slots,
    validate_audit_answer,
)
from backend.agent.tools.audit import get_purchase_request_audit, query_purchase_requests
from backend.core.database import execute_sql
from backend.core.vn_format import fmt_date
from backend.scripts.make_audit_fixture import build_audit_fixture


@pytest.fixture(scope="module")
def fix4c_fixture():
    """Dựng bộ dữ liệu mẫu kiểm toán một lần trên DB test (procurement_test_*) và hoàn nguyên sau module."""
    pending_before = [
        int(r["id"])
        for r in execute_sql("SELECT id FROM contract_terms WHERE status = 'PENDING'")
    ]
    expected = build_audit_fixture(out_path=None, write_file=False)
    created_ids = [
        int(expected["fixture_prs"][k]["id"])
        for k in ("approved_ok", "approved_warn", "approved_changed", "rejected", "pending")
    ]
    try:
        yield expected
    finally:
        if created_ids:
            execute_sql("DELETE FROM purchase_orders WHERE request_id = ANY(%(ids)s)", {"ids": created_ids})
            execute_sql("DELETE FROM request_decisions WHERE request_id = ANY(%(ids)s)", {"ids": created_ids})
            execute_sql("DELETE FROM purchase_requests WHERE id = ANY(%(ids)s)", {"ids": created_ids})
        if pending_before:
            execute_sql(
                """UPDATE contract_terms
                   SET status = 'PENDING', confirmed_by = NULL, confirmed_at = NULL
                   WHERE id = ANY(%(ids)s)""",
                {"ids": pending_before},
            )


# 1. PR-SIM-01878 có origin = SIMULATED_HISTORY và nhãn đúng
def test_pr_sim_01878_origin_and_label(fix4c_fixture):
    detail = get_purchase_request_audit("PR-SIM-01878")
    assert "error" not in detail, detail
    assert detail["origin"] == "SIMULATED_HISTORY"
    assert detail["has_snapshot"] is False
    expected_date = fmt_date(detail["created_at"])
    expected_label = f"phiếu lịch sử mô phỏng (ngày đặt {expected_date}), không qua kiểm tra hợp đồng"

    # Kiểm tra qua query_purchase_requests và định dạng dòng danh sách
    res = query_purchase_requests(status=["APPROVED"], supplier="NCC cân bằng (HOUSEHOLD)", limit=20)
    sim_row = next((r for r in res["rows"] if r["code"] == "PR-SIM-01878"), None)
    assert sim_row is not None, res["rows"]
    assert sim_row["origin"] == "SIMULATED_HISTORY"
    line = _format_audit_row_line(sim_row)
    assert expected_label in line, line

    # Kiểm tra ô chi tiết cho phiếu đơn PR-SIM-01878
    slots_d, _ = build_audit_slots([("get_purchase_request_audit", detail)], user_prompt="Phiếu PR-SIM-01878 có tuân thủ hợp đồng không?")
    assert expected_label in slots_d["kiem_toan.chi_tiet"]["value"]

    # Phiếu OTHER không có ảnh chụp -> nhãn "phiếu lập trước khi có kiểm tra hợp đồng"
    other_line = _format_audit_row_line({
        "code": "PR-T-0001",
        "status": "APPROVED",
        "status_vi": "Đã duyệt",
        "sku_code": "FOODS_1_001",
        "store_code": "CA_1",
        "selected_supplier_name": "NCC giao chậm (FOODS)",
        "has_snapshot": False,
        "origin": "OTHER",
        "total_value": 100.0,
        "currency": "USD",
    })
    assert "phiếu lập trước khi có kiểm tra hợp đồng" in other_line, other_line


# 2. Tổng theo origin bằng `all` cho A13, A14, A15
@pytest.mark.parametrize(
    "supplier_name,expected_key",
    [
        ("NCC giao chậm (FOODS)", "approved_SUP_FOOD_CHEAP"),
        ("NCC cân bằng (FOODS)", "approved_SUP_FOOD_BAL"),
        ("NCC cân bằng (HOUSEHOLD)", "approved_SUP_HOUS_BAL"),
    ],
)
def test_origin_totals_match_all_for_a13_a14_a15(fix4c_fixture, supplier_name, expected_key):
    res = query_purchase_requests(status=["APPROVED"], supplier=supplier_name)
    by_origin = res.get("by_origin")
    assert isinstance(by_origin, dict), res
    assert set(by_origin.keys()) == {"SIMULATED_HISTORY", "AGENT", "OTHER"}

    sum_cnt = sum(int(by_origin[k]["count"]) for k in ("SIMULATED_HISTORY", "AGENT", "OTHER"))
    sum_val = round(sum(float(by_origin[k]["total_value_sum"]) for k in ("SIMULATED_HISTORY", "AGENT", "OTHER")), 2)
    assert sum_cnt == res["all"]["count"] == fix4c_fixture["queries"][expected_key]["count"]
    assert sum_val == pytest.approx(res["all"]["total_value_sum"], abs=0.01)
    assert sum_val == pytest.approx(fix4c_fixture["queries"][expected_key]["total_value_sum"], abs=0.01)

    assert by_origin["SIMULATED_HISTORY"]["count"] == res["all"]["count"] - 1
    assert by_origin["AGENT"]["count"] == 1
    assert by_origin["OTHER"]["count"] == 0


# 3. Danh sách A15 có PR lập qua hệ thống ở dòng đầu + tong_hop tách nguồn + TOTAL_SCOPE_MISMATCH
def test_a15_priority_first_row_and_tong_hop(fix4c_fixture):
    a15_prompt = "Tổng tiền các phiếu đã duyệt của NCC cân bằng (HOUSEHOLD) là bao nhiêu?"
    res = query_purchase_requests(status=["APPROVED"], supplier="NCC cân bằng (HOUSEHOLD)")
    assert res["rows"], res
    first_row = res["rows"][0]
    expected_pr_code = fix4c_fixture["fixture_prs"]["approved_ok"]["code"]
    assert first_row["origin"] == "AGENT"
    assert first_row["code"] == expected_pr_code

    slots, meta = build_audit_slots([("query_purchase_requests", res)], user_prompt=a15_prompt)
    tong_hop = slots["kiem_toan.tong_hop"]["value"]
    assert tong_hop == (
        "189 phiếu, tổng 24.202,51 USD, gồm 188 phiếu lịch sử mô phỏng (2011–2016, 24.033,50 USD) "
        "và 1 phiếu lập qua hệ thống có kiểm tra hợp đồng (169,01 USD)"
    ), tong_hop

    danh_sach = slots["kiem_toan.danh_sach"]["value"]
    lines = danh_sach.splitlines()
    assert lines[0] == "Có 189 phiếu; hiển thị 10 phiếu, ưu tiên phiếu lập qua hệ thống:"
    assert lines[1].startswith(f"- {expected_pr_code} "), lines[1]
    assert "phiếu lịch sử mô phỏng (ngày đặt " in lines[2], lines[2]

    # Bỏ qua {kiem_toan.tong_hop} ở slot mode (chỉ dùng tong_tien + danh_sach) -> TOTAL_SCOPE_MISMATCH
    errs_missing_slot = validate_audit_answer(
        "Tổng tiền các phiếu đã duyệt của {kiem_toan.ten_ncc}: {kiem_toan.tong_tien}.\n{kiem_toan.danh_sach}",
        slots,
        meta,
        user_prompt=a15_prompt,
        is_slot_mode=True,
    )
    assert any("TOTAL_SCOPE_MISMATCH" in e for e in errs_missing_slot), errs_missing_slot

    # Dùng {kiem_toan.tong_hop} -> hợp lệ
    errs_ok = validate_audit_answer(
        "Tổng hợp phiếu đã duyệt của {kiem_toan.ten_ncc}: {kiem_toan.tong_hop}.\n{kiem_toan.danh_sach}",
        slots,
        meta,
        user_prompt=a15_prompt,
        is_slot_mode=True,
    )
    assert errs_ok == [], errs_ok

    # Non-slot mode không tách nguồn -> TOTAL_SCOPE_MISMATCH
    errs_no_split = validate_audit_answer(
        "Tổng tiền các phiếu đã duyệt của NCC cân bằng (HOUSEHOLD): 24.202,51 USD trên 189 phiếu.",
        slots,
        meta,
        user_prompt=a15_prompt,
        is_slot_mode=False,
    )
    assert any("TOTAL_SCOPE_MISMATCH" in e for e in errs_no_split), errs_no_split
