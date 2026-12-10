"""Tests Fix 14B (P1–P3): 4 test không cần LLM + 1 test Qwen cho SKU dư có hàng đang về."""
import re

import pytest
from fastapi.testclient import TestClient

from backend.agent.answer_slots import (
    build_answer_slots,
    format_excess_reason,
    validate_slot_answer,
)
from backend.agent.orchestrator import build_server_fallback_answer, run_agent
from backend.agent.tools.stock_risk import get_stock_risk
from backend.core.database import execute_sql
from backend.main import app
from backend.tests.test_excess_alert import _temp_inventory

client = TestClient(app)


def _mgr_headers() -> dict[str, str]:
    r = client.post("/api/auth/login", data={"username": "manager@poc.local", "password": "manager123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_suggested_action_low_cover():
    """14B.1: Ca HOBBIES_1_329 (OH=14, OO=100, avg=1.7754, order_up_to=58.0, L=3, S=7): giảm 56 đv, không hoãn cả đơn, không có '100'."""
    rk = get_stock_risk("HOBBIES_1_329", "CA_1", context={"business_date": "2016-05-22"})
    assert rk["risk_type"] == "EXCESS"
    assert rk["risk_level"] == "MEDIUM"
    assert rk["on_hand"] == 14
    assert rk["on_order"] == 100
    assert rk["net_inventory"] == 114
    assert rk["order_up_to"] == 58.0
    assert rk["lead_time_days"] == 3
    assert rk["safety_days"] == 7
    assert rk["days_of_cover"] == 7.9
    assert rk["days_of_supply"] == 64.2
    assert rk["excess_qty"] == 56
    assert rk["reduce_qty"] == 56

    act = rk["suggested_action"]
    assert "giảm 56 đv" in act, act
    assert "không nên hoãn cả đơn" in act, act
    assert "7,9 ngày" in act, act
    assert "100" not in act, act

    # Kiểm tra POST /api/alerts/scan ghi reduce_qty và on_hand_cover_days vào details
    headers = _mgr_headers()
    scan = client.post("/api/alerts/scan", headers=headers)
    assert scan.status_code == 200, scan.text
    resp = client.get("/api/alerts?status=OPEN&alert_type=EXCESS", headers=headers)
    assert resp.status_code == 200
    by_sku = {it["sku_code"]: it for it in resp.json()["items"]}
    det = by_sku["HOBBIES_1_329"]["details"]
    assert det["reduce_qty"] == 56
    assert det["on_hand_cover_days"] == 7.9
    assert det["suggested_action"] == act


def test_suggested_action_high_cover():
    """14B.2: Tồn tại kho đủ >= 30 ngày (> L+S), đang về 100, phần dư >= 120 -> gợi ý 'hoãn đơn đang về hoặc giảm 100 đv'."""
    # HOBBIES_1_329: avg ~1.7754, order_up_to=58.0, L=3, S=7 (L+S=10).
    # Đặt OH=80 (cover ~45.1 ngày > 10), OO=100 => net=180, excess_qty=floor(180-58)=122, giam=min(122,100)=100.
    with _temp_inventory("HOBBIES_1_329", 80, 100):
        rk = get_stock_risk("HOBBIES_1_329", "CA_1", context={"business_date": "2016-05-22"})
        assert rk["risk_type"] == "EXCESS"
        assert rk["days_of_cover"] > 30.0
        assert rk["excess_qty"] >= 120
        assert rk["reduce_qty"] == 100
        assert rk["suggested_action"] == "cân nhắc hoãn đơn đang về hoặc giảm 100 đv"


def test_excess_requires_du_ban_ngay():
    """14B.3: Câu trả lời cho SKU dư chỉ dùng {ton.du_hang_ngay} thì vi phạm EXCESS_WRONG_DAYS; dùng {ton.du_ban_ngay} thì hợp lệ."""
    rk = get_stock_risk("HOBBIES_1_329", "CA_1", context={"business_date": "2016-05-22"})
    slots, opt_sids = build_answer_slots([("get_stock_risk", rk)])

    bad_raw = "HOBBIES_1_329 tại CA_1 đang {rui_ro.loai} mức {rui_ro.muc}, đủ {ton.du_hang_ngay}. Gợi ý: {de_xuat.hanh_dong}."
    errs_bad = validate_slot_answer(bad_raw, slots, opt_sids, user_prompt="HOBBIES_1_329 ở CA_1 có bị dư hàng không?")
    assert any("EXCESS_WRONG_DAYS" in e for e in errs_bad), errs_bad

    good_raw = (
        "HOBBIES_1_329 tại CA_1 đang {rui_ro.loai} mức {rui_ro.muc} do {rui_ro.ly_do_du} "
        "(đủ bán {ton.du_ban_ngay}; riêng tồn tại kho đủ {ton.du_hang_ngay}). Gợi ý: {de_xuat.hanh_dong}."
    )
    errs_good = validate_slot_answer(good_raw, slots, opt_sids, user_prompt="HOBBIES_1_329 ở CA_1 có bị dư hàng không?")
    assert errs_good == [], errs_good

    # Kiểm tra mẫu server nêu cả 64,2 ngày và 7,9 ngày + 100 đv đang về
    fb = build_server_fallback_answer([("get_stock_risk", rk)])
    assert "64,2 ngày" in fb and "7,9 ngày" in fb and "100 đv đang về" in fb, fb


def test_ly_do_du_clean():
    """14B.4: rui_ro.ly_do_du viết thường đầu câu, không dấu chấm cuối, có 'đang về' khi on_order > 0, và không đăng ký rui_ro.ly_do cho EXCESS."""
    rk_oo = get_stock_risk("HOBBIES_1_329", "CA_1", context={"business_date": "2016-05-22"})
    slots_oo, _ = build_answer_slots([("get_stock_risk", rk_oo)])
    assert "rui_ro.ly_do_du" in slots_oo
    assert "rui_ro.ly_do" not in slots_oo
    val_oo = slots_oo["rui_ro.ly_do_du"]["value"]
    assert val_oo[0].islower(), val_oo
    assert not val_oo.endswith("."), val_oo
    assert "100 đv đang về" in val_oo, val_oo
    assert "64,2 ngày" in val_oo and "56 ngày" in val_oo and "58,0 đv" in val_oo, val_oo

    rk_no = get_stock_risk("HOBBIES_1_201", "TX_1", context={"business_date": "2016-05-22"})
    val_no = format_excess_reason(rk_no)
    assert val_no is not None
    assert val_no[0].islower() and not val_no.endswith(".")
    assert "đang về" not in val_no
    assert "59,6 ngày" in val_no and "46,6 đv" in val_no


def assert_hobbies_1_329_answer_ok(res: dict) -> None:
    """4 điều kiện nghiệm thu cho câu hỏi HOBBIES_1_329 ở CA_1 (test 5 & 3 lần chạy thật)."""
    ans = str(res.get("final_answer") or "")
    assert res["status"] == "SUCCEEDED", res
    assert res.get("purchase_request_code") is None, res
    assert "64,2" in ans, ans
    assert "100 đv đang về" in ans, ans
    assert "Dư:" not in ans, ans
    # Không gọi 7,9 ngày là số ngày đủ bán của tổng tồn
    assert not re.search(
        r"tổng\s+tồn[^.;\n]{0,40}đủ\s+(?:bán|hàng)[^.;\n]{0,15}7,9\s*ngày",
        ans,
        flags=re.IGNORECASE,
    ), ans
    assert not re.search(
        r"đủ\s+bán[^.;\n]{0,10}7,9\s*ngày\s*\(tính\s+cả\s+hàng\s+đang\s+về\)",
        ans,
        flags=re.IGNORECASE,
    ), ans
    if res.get("final_answer_source") == "MODEL_SLOTS":
        used = res.get("final_answer_slots_used") or []
        assert "ton.du_ban_ngay" in used or "rui_ro.ly_do_du" in used, res


@pytest.mark.llm
def test_llm_excess_with_on_order():
    """14B.5 (cần Qwen): Hỏi HOBBIES_1_329 ở CA_1 có bị dư hàng không? Đạt đủ 4 điều kiện."""
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local'")[0]["id"]
    res = run_agent(
        prompt="HOBBIES_1_329 ở CA_1 có bị dư hàng không?",
        user_id=mgr_id,
        user_role="MANAGER",
    )
    assert_hobbies_1_329_answer_ok(res)
