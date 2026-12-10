"""Tests Fix 13C: C1 (co_so đúng theo ngày), C2 (de_xuat.ly_do + bỏ dấu cuối ô), C3 (pa_*.ten không chứa thời gian giao)."""
import re

from backend.agent.answer_slots import build_answer_slots, format_recommendation_basis
from backend.agent.orchestrator import build_server_fallback_answer
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options


def test_basis_urgency_late():
    """1. Ngày hết hàng 22/05/2016, ngày giao 25/05/2016 -> có 'không phương án nào về kịp' và '25/05/2016', không có 'về kịp trước'."""
    val = format_recommendation_basis("URGENCY", "2016-05-22", "2016-05-25")
    assert val is not None
    assert "không phương án nào về kịp" in val
    assert "25/05/2016" in val
    assert "22/05/2016" in val
    assert "về kịp trước" not in val


def test_basis_urgency_in_time():
    """2. Ngày hết hàng 28/05/2016, ngày giao 25/05/2016 -> 'về kịp trước ngày dự kiến hết hàng 28/05/2016'."""
    val = format_recommendation_basis("URGENCY", "2016-05-28", "2016-05-25")
    assert val == "khẩn cấp: về kịp trước ngày dự kiến hết hàng 28/05/2016"


def test_basis_missing_dates():
    """3. Thiếu ngày hết hàng hoặc ngày giao -> 'khẩn cấp: chọn phương án về sớm nhất'."""
    assert format_recommendation_basis("URGENCY", None, "2016-05-25") == "khẩn cấp: chọn phương án về sớm nhất"
    assert format_recommendation_basis("URGENCY", "2016-05-22", None) == "khẩn cấp: chọn phương án về sớm nhất"
    assert format_recommendation_basis("URGENCY", None, None) == "khẩn cấp: chọn phương án về sớm nhất"


def test_ly_do_slot_clean():
    """4. Với số liệu FOODS_3_625 (tồn 4, đang về 100, mức cần 60,4, đủ 2,2 ngày): de_xuat.ly_do viết thường đầu câu, không '.' cuối, có '100 đv đang về'."""
    rk = {
        "sku_code": "FOODS_3_625",
        "store_code": "CA_1",
        "on_hand": 4,
        "on_order": 100,
        "net_inventory": 104,
        "days_of_cover": 2.2,
        "reorder_point": 14.8,
        "order_up_to": 60.4,
        "risk_level": "MEDIUM",
        "recommended_qty": 0,
        "qty_note": (
            "Không cần đặt thêm: tổng tồn 104 ≥ mức đặt lên tới 60,4. "
            "Rủi ro do tồn tại kho chỉ đủ 2,2 ngày, cần kiểm tra ngày về của 100 đv đang về."
        ),
    }
    slots, _ = build_answer_slots([("get_stock_risk", rk)], created_pr_code=None, has_pr_intent=True)
    assert "de_xuat.ly_do" in slots
    val = slots["de_xuat.ly_do"]["value"]
    assert val[0].islower(), val
    assert not val.endswith((".", ";")), val
    assert "100 đv đang về" in val, val
    assert "104 đv" in val and "60,4 đv" in val and "2,2 ngày" in val, val


def test_slot_values_no_trailing_period():
    """5. Không có ô nào trong danh mục có giá trị kết thúc bằng '.' hoặc ';'."""
    rk = get_stock_risk("FOODS_3_625", "CA_1", context={"business_date": "2016-05-22"})
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context={"business_date": "2016-05-22"})
    for hist in (
        [("get_stock_risk", rk)],
        [("get_stock_risk", rk), ("evaluate_supplier_options", ev)],
    ):
        slots, _ = build_answer_slots(
            hist,
            created_pr_code=None,
            pr_skipped_reason="Không cần lập phiếu vì tồn kho đủ.",
            has_pr_intent=True,
        )
        assert slots
        for name, obj in slots.items():
            assert not obj["value"].endswith((".", ";")), f"Ô {name} còn dấu cuối: {obj['value']!r}"


def test_option_name_without_lead_time():
    """6. pa_*.ten không khớp mẫu 'giao \\d+ ngày'; mẫu server vẫn có thời gian giao."""
    rk = get_stock_risk("FOODS_3_795", "CA_1", context={"business_date": "2016-05-22"})
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context={"business_date": "2016-05-22"})
    hist = [("get_stock_risk", rk), ("evaluate_supplier_options", ev)]
    slots, _ = build_answer_slots(hist)

    for key in ("pa_khuyen_nghi.ten", "pa_nhanh_nhat.ten", "pa_can_bang.ten", "pa_re_nhat.ten"):
        assert key in slots
        assert not re.search(r"giao\s+\d+\s+ngày", slots[key]["value"]), f"{key}={slots[key]['value']!r}"

    fb_ev = build_server_fallback_answer(hist, created_pr_code=None)
    assert re.search(r"giao\s+\d+\s+ngày", fb_ev), fb_ev

    fb_pr = build_server_fallback_answer(
        hist + [("create_purchase_request", {"code": "PR-20261128-0001", "recommended_option": "FASTEST", "total_value": 194.67, "currency": "USD"})],
        created_pr_code="PR-20261128-0001",
    )
    assert re.search(r"giao\s+\d+\s+ngày", fb_pr), fb_pr
