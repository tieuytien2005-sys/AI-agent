"""Kiểm thử backend cho FIX 3C2 (B1: order_plan theo từng phương án, B2: agent_recommendation & current_selection)."""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.database import execute_sql
from backend.core.security import create_access_token
from backend.main import app
from backend.scripts.confirm_terms_from_answer_key import confirm_matching_terms_in_test_db

client = TestClient(app)
BIZ_DATE = dt.date(2016, 5, 22)


def _auth_headers(role: str) -> Dict[str, str]:
    rows = execute_sql(
        "SELECT id, role FROM users WHERE role = %(role)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
        {"role": role},
    )
    assert rows
    token = create_access_token(user_id=int(rows[0]["id"]), role=rows[0]["role"])
    return {"Authorization": f"Bearer {token}"}


def _user_id(role: str) -> int:
    rows = execute_sql(
        "SELECT id FROM users WHERE role = %(role)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
        {"role": role},
    )
    return int(rows[0]["id"])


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


def _create_pr_foods_3_795(role: str = "MANAGER") -> Dict[str, Any]:
    uid = _user_id(role)
    ctx: Dict[str, Any] = {
        "actor_id": uid,
        "actor_role": role,
        "business_date": BIZ_DATE.isoformat(),
        "user_prompt": "Kiểm tra tồn kho FOODS_3_795 tại CA_1 và lập phiếu đề xuất.",
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    get_stock_risk("FOODS_3_795", "CA_1", context=ctx)
    evaluate_supplier_options("FOODS_3_795", "CA_1", context=ctx)
    pr = create_purchase_request(product_id="FOODS_3_795", location_id="CA_1", context=ctx)
    assert "code" in pr, f"Không tạo được PR: {pr}"
    return pr


def _delete_pr(pr_id: int) -> None:
    execute_sql("DELETE FROM request_decisions WHERE request_id = %(id)s", {"id": pr_id})
    execute_sql("DELETE FROM purchase_requests WHERE id = %(id)s", {"id": pr_id})


def test_b1_option_order_plan_saved_per_supplier(confirmed_terms):
    """B1: Lập phiếu FOODS_3_795 thì mỗi phương án có order_plan; NCC giao chậm có lead_time 14 ngày, recommended_qty = 149."""
    pr = _create_pr_foods_3_795()
    pr_id = int(pr["request_id"])
    try:
        resp = client.get(f"/api/purchase-requests/{pr_id}", headers=_auth_headers("MANAGER"))
        assert resp.status_code == 200
        data = resp.json()
        options = data["options"]
        assert len(options) >= 3

        for opt in options:
            plan = opt.get("order_plan")
            assert isinstance(plan, dict), f"Thiếu order_plan trên phương án {opt['supplier_code']}"
            for key in (
                "lead_time_days",
                "mean_total_lead",
                "safety_stock",
                "reorder_point",
                "cover_days",
                "order_up_to",
                "recommended_qty",
            ):
                assert key in plan, f"Thiếu trường {key} trong order_plan của {opt['supplier_code']}"

        slow = next(o for o in options if o["supplier_code"] == "SUP_FOOD_CHEAP")
        assert slow["order_plan"]["lead_time_days"] == 14
        assert slow["order_plan"]["recommended_qty"] == 149

        bal = next(o for o in options if o["supplier_code"] == "SUP_FOOD_BAL")
        assert bal["order_plan"]["lead_time_days"] == 7
        assert bal["order_plan"]["recommended_qty"] == 119
    finally:
        _delete_pr(pr_id)


def test_b2_current_selection_and_agent_recommendation_after_switch(confirmed_terms):
    """B2: Đổi sang NCC giao chậm thì current_selection phản ánh trễ 14 ngày, is_earliest_valid=False; agent_recommendation và summary gốc không đổi."""
    pr = _create_pr_foods_3_795()
    pr_id = int(pr["request_id"])
    try:
        headers = _auth_headers("MANAGER")
        before = client.get(f"/api/purchase-requests/{pr_id}", headers=headers).json()
        original_summary = before["summary"]

        # Trước khi đổi: đang chọn trùng khuyến nghị (NCC cân bằng), là phương án hợp lệ về sớm nhất
        assert before["agent_recommendation"]["supplier_code"] == "SUP_FOOD_BAL"
        assert before["agent_recommendation"]["summary_at_creation"] == original_summary
        assert before["current_selection"]["supplier_code"] == "SUP_FOOD_BAL"
        assert before["current_selection"]["days_late_vs_stockout"] == 7
        assert before["current_selection"]["is_earliest_valid"] is True
        assert before["current_selection"]["changed_by"] is None

        slow_opt = next(o for o in before["options"] if o["supplier_code"] == "SUP_FOOD_CHEAP")
        reason = "Đổi sang NCC giao chậm để kiểm thử B2 của Fix 3C2."
        sw = client.post(
            f"/api/purchase-requests/{pr_id}/select-option",
            headers=headers,
            json={"option_id": slow_opt["id"], "reason": reason},
        )
        assert sw.status_code == 200, sw.text

        after = client.get(f"/api/purchase-requests/{pr_id}", headers=headers).json()
        # summary gốc và agent_recommendation không đổi
        assert after["summary"] == original_summary
        assert after["agent_recommendation"]["supplier_code"] == "SUP_FOOD_BAL"
        assert after["agent_recommendation"]["qty"] == 119
        assert after["agent_recommendation"]["summary_at_creation"] == original_summary

        # current_selection phản ánh NCC giao chậm
        cur = after["current_selection"]
        assert cur["supplier_code"] == "SUP_FOOD_CHEAP"
        assert cur["qty"] == 149
        assert cur["days_late_vs_stockout"] == 14
        assert cur["is_earliest_valid"] is False
        assert cur["earliest_valid"]["supplier_name"] == "NCC cân bằng (FOODS)"
        assert cur["earliest_valid"]["eta_date"] == "2016-05-29"
        assert cur["changed_by"] is not None
        assert cur["changed_at"] is not None
        assert cur["reason"] == reason
    finally:
        _delete_pr(pr_id)
