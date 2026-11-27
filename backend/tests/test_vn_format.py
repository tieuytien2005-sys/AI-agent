"""Tests định dạng số kiểu Việt Nam và chuẩn hóa câu trả lời Agent (Part C1: #6, #7)."""

from backend.agent.orchestrator import normalize_answer_numbers
from backend.core.vn_format import format_vn_number


def test_format_vn_number():
    """C1.6: 22.9 -> '22,9', 15.27 -> '15,3', 1234.5 -> '1.234,5', 0 -> '0,0'."""
    assert format_vn_number(22.9, 1) == "22,9"
    assert format_vn_number(15.27, 1) == "15,3"
    assert format_vn_number(1234.5, 1) == "1.234,5"
    assert format_vn_number(0, 1) == "0,0"
    assert format_vn_number(None, 1) is None


def test_normalize_answer_tokens():
    """C1.7: Chuẩn hóa số thập phân kiểu Anh khớp dữ liệu tool; giữ nguyên ngày tháng và số nguyên vi-VN (3.421)."""
    refs = [
        {
            "total_mean": 22.9,
            "total_mean_display": "22,9",
            "total_low": 15.27,
            "total_low_display": "15,3",
            "total_high": 34.9,
            "total_high_display": "34,9",
        }
    ]
    raw = "bán được 22.9 đơn vị, khoảng 15.27 đến 34.9"
    norm, changed, tokens = normalize_answer_numbers(raw, refs)
    assert changed is True
    assert norm == "bán được 22,9 đơn vị, khoảng 15,3 đến 34,9"
    assert tokens == [
        {"from": "22.9", "to": "22,9"},
        {"from": "15.27", "to": "15,3"},
        {"from": "34.9", "to": "34,9"},
    ]

    # Ngày dd/MM/yyyy giữ nguyên
    date_txt = "ngày 23/05/2016"
    norm_d, changed_d, tokens_d = normalize_answer_numbers(date_txt, refs)
    assert changed_d is False
    assert norm_d == date_txt
    assert tokens_d == []

    # Số nguyên phân cách nghìn kiểu vi-VN (3.421 với ref 3421 nguyên) phải giữ nguyên
    int_refs = [{"total_actual": 3421, "lead_time_days": 3}]
    int_txt = "tổng 3.421 đơn vị"
    norm_i, changed_i, tokens_i = normalize_answer_numbers(int_txt, int_refs)
    assert changed_i is False
    assert norm_i == "tổng 3.421 đơn vị"
    assert tokens_i == []
