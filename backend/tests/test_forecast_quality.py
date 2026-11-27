"""Tests chất lượng dự báo, migration, API và toàn vẹn DB (Part G: G2–G6, G8)."""

import pytest
from fastapi.testclient import TestClient

from backend.core.business_date import get_active_forecast_run
from backend.core.database import execute_sql
from backend.main import app

client = TestClient(app)


@pytest.fixture(scope="module")
def viewer_headers() -> dict:
    resp = client.post("/api/auth/login", data={"username": "viewer@poc.local", "password": "viewer123"})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_quantile_order():
    """G2: Mọi dòng của lần chạy mới thỏa 0 <= p10 <= p50 <= p90 và mean >= 0."""
    active = get_active_forecast_run()
    assert active is not None and active["id"] != 13
    rows = execute_sql(
        """
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN p10 < 0 OR p50 < 0 OR p90 < 0 OR mean < 0
                             OR p10 > p50 OR p50 > p90 THEN 1 ELSE 0 END) AS bad
        FROM demand_forecasts
        WHERE run_id = %(rid)s
        """,
        {"rid": active["id"]},
    )
    assert rows[0]["total"] == 840
    assert int(rows[0]["bad"] or 0) == 0


def test_mean_column_written():
    """G3: Lần chạy mới có mean khác NULL ở 100% dòng; lần chạy #13 vẫn NULL."""
    active = get_active_forecast_run()
    assert active is not None and active["id"] != 13

    new_stats = execute_sql(
        "SELECT COUNT(*) AS total, COUNT(mean) AS non_null FROM demand_forecasts WHERE run_id = %(rid)s",
        {"rid": active["id"]},
    )[0]
    assert new_stats["total"] == 840
    assert new_stats["non_null"] == 840

    r13_stats = execute_sql(
        "SELECT COUNT(*) AS total, COUNT(mean) AS non_null FROM demand_forecasts WHERE run_id = 13",
        {},
    )[0]
    assert r13_stats["total"] == 840
    assert r13_stats["non_null"] == 0


def test_interval_calibration_saved():
    """G4: interval_calibration có đủ khóa cho kỳ 7 và 28 ngày, ghi rõ kỳ kiểm định."""
    active = get_active_forecast_run()
    assert active is not None and active["id"] != 13
    cal = active.get("interval_calibration")
    assert isinstance(cal, dict)
    assert cal.get("calibrated_on") == "2016-04-25..2016-05-22"
    for key in ("h7", "h28"):
        assert key in cal
        assert 0.0 < float(cal[key]["q10"]) < float(cal[key]["q90"])
        assert int(cal[key]["n"]) > 0


def test_total_interval_not_summed_quantiles(viewer_headers: dict):
    """G5: total_high của API khác tổng P90 cộng dồn, và bằng q90 * total_mean theo hệ số đã lưu."""
    active = get_active_forecast_run()
    assert active is not None
    cal = active["interval_calibration"]
    q90_28 = float(cal["h28"]["q90"])
    q10_28 = float(cal["h28"]["q10"])

    resp = client.get(f"/api/forecasts/{active['id']}/skus", headers=viewer_headers)
    assert resp.status_code == 200, resp.text
    skus = resp.json()
    assert len(skus) == 30

    diff_from_summed_p90 = 0
    for sku in skus:
        sum_p90 = round(sum(float(d["p90"]) for d in sku["forecasts"]), 2)
        tm = float(sku["total_mean_28d"])
        assert sku["total_mean"] == pytest.approx(tm, abs=0.01)
        assert sku["total_low"] == pytest.approx(round(q10_28 * tm, 2), abs=0.02)
        assert sku["total_high"] == pytest.approx(round(q90_28 * tm, 2), abs=0.02)
        if abs(float(sku["total_high"]) - sum_p90) > 0.5:
            diff_from_summed_p90 += 1
    assert diff_from_summed_p90 == 30

    sum_resp = client.get("/api/forecasts/latest/summary", headers=viewer_headers)
    assert sum_resp.status_code == 200, sum_resp.text
    body = sum_resp.json()
    assert body["run_id"] == active["id"]
    assert body["total_mean"] is not None
    assert body["total_high"] == pytest.approx(round(q90_28 * float(body["total_mean"]), 2), abs=0.05)


def test_legacy_run_fields_null(viewer_headers: dict):
    """G6: Gọi API trên lần chạy #13 thì total_mean/total_low/total_high = null, field cũ giữ nguyên."""
    resp = client.get("/api/forecasts/13/skus", headers=viewer_headers)
    assert resp.status_code == 200, resp.text
    skus = resp.json()
    assert len(skus) == 30
    for sku in skus:
        assert sku["total_p50_28d"] is not None
        assert sku["total_mean_28d"] is None
        assert sku["total_mean"] is None
        assert sku["total_low"] is None
        assert sku["total_high"] is None
        assert len(sku["forecasts"]) == 28
        assert all(d["mean"] is None for d in sku["forecasts"])
        assert all(d["p50"] is not None for d in sku["forecasts"])


def test_no_eval_data_in_db():
    """G8: Sau toàn bộ quy trình, MAX(sale_date) của demand_history vẫn là 2016-05-22."""
    row = execute_sql("SELECT MAX(sale_date)::text AS max_d FROM demand_history", {})[0]
    assert row["max_d"] == "2016-05-22"
