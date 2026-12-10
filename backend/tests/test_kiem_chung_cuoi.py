"""Test bước B00: câu chữ kiểm toán khi chỉ có một nguồn phiếu (không gọi mô hình)."""
from __future__ import annotations

from backend.agent.answer_slots import build_audit_slots, validate_audit_answer


def _sim_row(idx: int) -> dict:
    return {
        "id": 2000 - idx,
        "code": f"PR-SIM-{2000 - idx:05d}",
        "status": "APPROVED",
        "status_vi": "Đã duyệt",
        "sku_code": "FOODS_3_090",
        "store_code": "CA_1",
        "selected_supplier_name": "NCC giao chậm (FOODS)",
        "has_snapshot": False,
        "origin": "SIMULATED_HISTORY",
        "total_value": 118.63,
        "currency": "USD",
        "created_at": "2016-05-01T00:00:00",
    }


def _make_query_result(
    total_count: int,
    total_sum: float,
    by_origin: dict | None,
    rows: list[dict],
    snap_count: int = 0,
    snap_sum: float = 0.0,
    supplier: str = "NCC giao chậm (FOODS)",
) -> dict:
    res = {
        "total_count": total_count,
        "total_value_sum": total_sum,
        "all": {"count": total_count, "total_value_sum": total_sum},
        "with_snapshot": {"count": snap_count, "total_value_sum": snap_sum},
        "currency": "USD",
        "legacy_excluded_count": 0,
        "rows": rows,
        "filters_applied": {"status": ["APPROVED"], "supplier": supplier},
    }
    if by_origin is not None:
        res["by_origin"] = by_origin
    return res


def test_single_source_simulated_only_wording_and_validator():
    prompt = "Tổng giá trị phiếu đã duyệt với NCC giao chậm (FOODS) là bao nhiêu?"
    res = _make_query_result(
        total_count=156,
        total_sum=18506.00,
        by_origin={
            "SIMULATED_HISTORY": {
                "count": 156,
                "total_value_sum": 18506.00,
                "year_min": 2011,
                "year_max": 2016,
            },
            "AGENT": {"count": 0, "total_value_sum": 0.0, "with_snapshot_count": 0, "with_snapshot_value_sum": 0.0},
            "OTHER": {"count": 0, "total_value_sum": 0.0},
        },
        rows=[_sim_row(i) for i in range(12)],
    )
    slots, meta = build_audit_slots([("query_purchase_requests", res)], user_prompt=prompt)

    tong_hop = slots["kiem_toan.tong_hop"]["value"]
    assert tong_hop == (
        "156 phiếu, tổng 18.506,00 USD, tất cả là phiếu lịch sử mô phỏng (2011–2016), không qua kiểm tra hợp đồng"
    )
    assert "gồm" not in tong_hop

    danh_sach_lines = slots["kiem_toan.danh_sach"]["value"].splitlines()
    assert danh_sach_lines[0] == "Có 156 phiếu; hiển thị 10 phiếu gần nhất:"
    assert "ưu tiên phiếu lập qua hệ thống" not in danh_sach_lines[0]
    assert "ưu tiên phiếu lập qua hệ thống" not in slots["kiem_toan.danh_sach"]["desc"]

    # Slot mode dùng {kiem_toan.tong_hop} + {kiem_toan.danh_sach} -> hợp lệ
    tpl = "Tổng hợp phiếu đã duyệt với {kiem_toan.ten_ncc}: {kiem_toan.tong_hop}.\n{kiem_toan.danh_sach}"
    assert validate_audit_answer(tpl, slots, meta, user_prompt=prompt, is_slot_mode=True) == []

    # Đối chiếu validator TOTAL_SCOPE_MISMATCH ở nhánh không dùng ô (câu không lặp lại tổng tiền của nhóm mô phỏng)
    rendered_summary = f"Tổng hợp phiếu đã duyệt với NCC giao chậm (FOODS): {tong_hop}."
    assert validate_audit_answer(rendered_summary, slots, meta, user_prompt=prompt, is_slot_mode=False) == []

    # Nếu không nêu nguồn lịch sử mô phỏng ở nhánh không dùng ô -> vẫn bị chặn
    errs = validate_audit_answer(
        "Tổng giá trị phiếu đã duyệt với NCC giao chậm (FOODS) là 156 phiếu, tổng 18.506,00 USD.",
        slots,
        meta,
        user_prompt=prompt,
        is_slot_mode=False,
    )
    assert any("TOTAL_SCOPE_MISMATCH" in e for e in errs), errs


def test_two_origins_a15_unchanged():
    prompt = "Tổng tiền các phiếu đã duyệt của NCC cân bằng (HOUSEHOLD) là bao nhiêu?"
    agent_row = {
        "id": 2068,
        "code": "PR-20261205-9999",
        "status": "APPROVED",
        "status_vi": "Đã duyệt",
        "sku_code": "HOUSEHOLD_1_001",
        "store_code": "CA_1",
        "selected_supplier_name": "NCC cân bằng (HOUSEHOLD)",
        "has_snapshot": True,
        "selected_compliance": "OK",
        "origin": "AGENT",
        "total_value": 169.01,
        "currency": "USD",
        "created_at": "2026-12-05T10:00:00",
    }
    res = _make_query_result(
        total_count=189,
        total_sum=24202.51,
        snap_count=1,
        snap_sum=169.01,
        supplier="NCC cân bằng (HOUSEHOLD)",
        by_origin={
            "SIMULATED_HISTORY": {
                "count": 188,
                "total_value_sum": 24033.50,
                "year_min": 2011,
                "year_max": 2016,
            },
            "AGENT": {
                "count": 1,
                "total_value_sum": 169.01,
                "with_snapshot_count": 1,
                "with_snapshot_value_sum": 169.01,
            },
            "OTHER": {"count": 0, "total_value_sum": 0.0},
        },
        rows=[agent_row] + [_sim_row(i) for i in range(11)],
    )
    slots, _ = build_audit_slots([("query_purchase_requests", res)], user_prompt=prompt)
    assert slots["kiem_toan.tong_hop"]["value"] == (
        "189 phiếu, tổng 24.202,51 USD, gồm 188 phiếu lịch sử mô phỏng (2011–2016, 24.033,50 USD) "
        "và 1 phiếu lập qua hệ thống có kiểm tra hợp đồng (169,01 USD)"
    )
    assert slots["kiem_toan.danh_sach"]["value"].splitlines()[0] == (
        "Có 189 phiếu; hiển thị 10 phiếu, ưu tiên phiếu lập qua hệ thống:"
    )


def test_single_year_and_no_year_and_legacy_no_by_origin():
    # Chỉ 1 năm: (2016)
    res_1y = _make_query_result(
        total_count=5,
        total_sum=500.0,
        by_origin={
            "SIMULATED_HISTORY": {"count": 5, "total_value_sum": 500.0, "year_min": 2016, "year_max": 2016},
            "AGENT": {"count": 0, "total_value_sum": 0.0, "with_snapshot_count": 0, "with_snapshot_value_sum": 0.0},
            "OTHER": {"count": 0, "total_value_sum": 0.0},
        },
        rows=[_sim_row(i) for i in range(5)],
    )
    slots_1y, _ = build_audit_slots([("query_purchase_requests", res_1y)])
    assert slots_1y["kiem_toan.tong_hop"]["value"] == (
        "5 phiếu, tổng 500,00 USD, tất cả là phiếu lịch sử mô phỏng (2016), không qua kiểm tra hợp đồng"
    )

    # Không có năm: bỏ ngoặc
    res_ny = _make_query_result(
        total_count=3,
        total_sum=300.0,
        by_origin={
            "SIMULATED_HISTORY": {"count": 3, "total_value_sum": 300.0, "year_min": None, "year_max": None},
            "AGENT": {"count": 0, "total_value_sum": 0.0, "with_snapshot_count": 0, "with_snapshot_value_sum": 0.0},
            "OTHER": {"count": 0, "total_value_sum": 0.0},
        },
        rows=[_sim_row(i) for i in range(3)],
    )
    slots_ny, _ = build_audit_slots([("query_purchase_requests", res_ny)])
    assert slots_ny["kiem_toan.tong_hop"]["value"] == (
        "3 phiếu, tổng 300,00 USD, tất cả là phiếu lịch sử mô phỏng, không qua kiểm tra hợp đồng"
    )

    # Không có by_origin (dữ liệu cũ) và total_count > 10 -> "hiển thị 10 phiếu gần nhất:"
    res_old = _make_query_result(
        total_count=15,
        total_sum=1500.0,
        by_origin=None,
        rows=[_sim_row(i) for i in range(12)],
    )
    slots_old, _ = build_audit_slots([("query_purchase_requests", res_old)])
    assert slots_old["kiem_toan.danh_sach"]["value"].splitlines()[0] == (
        "Có 15 phiếu; hiển thị 10 phiếu gần nhất:"
    )
