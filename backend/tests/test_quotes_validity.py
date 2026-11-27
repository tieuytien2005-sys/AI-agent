import pytest
from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.agent.tools.supplier_quotes import get_supplier_quotes
from backend.core.business_date import get_business_context
from backend.core.database import execute_sql
from backend.main import app

client = TestClient(app)


@pytest.fixture(scope="module")
def viewer_token() -> str:
    resp = client.post(
        "/api/auth/login",
        data={"username": "viewer@poc.local", "password": "viewer123"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _create_pr_for_foods_3_795(biz_date: str) -> tuple[dict, dict]:
    ctx = {
        "user_prompt": "Phân tích rủi ro tồn kho cho SKU FOODS_3_795 tại kho CA_1 và tạo đề xuất mua hàng.",
        "business_date": biz_date,
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    rk = get_stock_risk(product_id="FOODS_3_795", location_id="CA_1", context=ctx)
    ev = evaluate_supplier_options(
        product_id=rk["product_id"],
        location_id=rk["location_id"],
        qty=76,
        context=ctx,
    )
    pr = create_purchase_request(
        product_id=rk["product_id"],
        location_id=rk["location_id"],
        recommended_option=ev["recommended_option"],
        summary="Bổ sung tồn kho khẩn cấp.",
        context=ctx,
    )
    assert "error" not in pr, pr
    return ev, pr


def test_quote_id_saved_on_lines(monkeypatch, viewer_token: str):
    """Phiếu mới có quote_id khác null ở cả 3 dòng và GET /api/requests/{id} trả đủ 4 field báo giá."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", None)

    biz_date = get_business_context()["business_date"]
    _, pr = _create_pr_for_foods_3_795(biz_date)
    try:
        db_lines = execute_sql(
            "SELECT quote_id FROM purchase_request_lines WHERE request_id = %(rid)s",
            {"rid": pr["request_id"]},
        )
        assert len(db_lines) == 3
        assert all(row["quote_id"] is not None for row in db_lines)

        resp = client.get(
            f"/api/requests/{pr['request_id']}",
            headers={"Authorization": f"Bearer {viewer_token}"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert len(body["lines"]) == 3
        for line in body["lines"]:
            assert line["quote_id"] is not None
            assert line["quote_valid_from"] is not None
            assert line["quote_valid_to"] is not None
            assert isinstance(line["quote_is_stale"], bool)
    finally:
        execute_sql("DELETE FROM purchase_requests WHERE id = %(rid)s", {"rid": pr["request_id"]})


def test_june_quotes_not_stale(monkeypatch, viewer_token: str):
    """Với ngày nghiệp vụ 2016-06-01 và đã có báo giá tháng 6 -> quote_is_stale = false."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", "2016-06-01")

    quotes = get_supplier_quotes(product_id="FOODS_3_795", location_id="CA_1", qty=76)
    assert len(quotes) == 3
    for q in quotes:
        assert q["quote_id"] is not None
        assert q["quote_valid_from"] == "2016-06-01"
        assert q["quote_valid_to"] == "2016-06-30"
        assert q["quote_is_stale"] is False

    ev, pr = _create_pr_for_foods_3_795("2016-06-01")
    try:
        assert "đã hết hạn" not in (ev["recommendation_reason"] or "")
        resp = client.get(
            f"/api/requests/{pr['request_id']}",
            headers={"Authorization": f"Bearer {viewer_token}"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert all(line["quote_is_stale"] is False for line in body["lines"])
        assert "đã hết hạn" not in (body["recommendation_reason"] or "")
    finally:
        execute_sql("DELETE FROM purchase_requests WHERE id = %(rid)s", {"rid": pr["request_id"]})


def test_stale_flag_when_no_quote(monkeypatch, viewer_token: str):
    """Ghi đè SIMULATION_TODAY_OVERRIDE = 2016-07-15 (chưa có báo giá tháng 7) -> quote_is_stale = true và reason có 'đã hết hạn'."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", "2016-07-15")

    quotes = get_supplier_quotes(product_id="FOODS_3_795", location_id="CA_1", qty=76)
    assert len(quotes) == 3
    for q in quotes:
        assert q["quote_is_stale"] is True
        assert q["quote_valid_to"] < "2016-07-15"

    ev, pr = _create_pr_for_foods_3_795("2016-07-15")
    try:
        assert "đã hết hạn" in (ev["recommendation_reason"] or "")
        assert "01/06/2016–30/06/2016" in (ev["recommendation_reason"] or "")

        resp = client.get(
            f"/api/requests/{pr['request_id']}",
            headers={"Authorization": f"Bearer {viewer_token}"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert all(line["quote_is_stale"] is True for line in body["lines"])
        assert "đã hết hạn" in (body["recommendation_reason"] or "")
    finally:
        execute_sql("DELETE FROM purchase_requests WHERE id = %(rid)s", {"rid": pr["request_id"]})
