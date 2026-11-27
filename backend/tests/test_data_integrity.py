import asyncio
import io
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.tools.forecast_summary import get_forecasts_summary
from backend.agent.tools.stock_risk import get_stock_risk
from backend.core.business_date import get_active_forecast_run, get_business_context
from backend.core.database import execute_sql
from backend.core.forecaster import trigger_forecast_rerun
from backend.core.importers import import_sales
from backend.main import app
from ml.features import build_features, create_features
from ml.save_forecasts import DEFAULT_MODEL_DIR, get_model_dir

client = TestClient(app)


def _login(email: str, password: str) -> str:
    resp = client.post("/api/auth/login", data={"username": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


@pytest.fixture(scope="module")
def admin_token() -> str:
    return _login("admin@poc.local", "admin123")


def _active_sku_pairs() -> list[dict]:
    return execute_sql(
        """
        SELECT p.sku_code, l.code AS store_code
        FROM inventory_levels il
        JOIN products p ON p.id = il.product_id
        JOIN locations l ON l.id = il.location_id
        WHERE p.is_active = TRUE
        ORDER BY p.id, l.id
        """,
        {},
    )


def _cleanup_after_m5() -> None:
    execute_sql("DELETE FROM demand_history WHERE sale_date > '2016-05-22'", {})
    execute_sql(
        "UPDATE purchase_request_lines SET forecast_run_id = NULL "
        "WHERE forecast_run_id IN (SELECT id FROM forecast_runs WHERE trained_until > '2016-05-22' AND is_valid = TRUE)",
        {},
    )
    execute_sql("DELETE FROM forecast_runs WHERE trained_until > '2016-05-22' AND is_valid = TRUE", {})


def test_business_date_back_to_m5_end(monkeypatch, admin_token: str):
    """A5.1: business_date = 2016-05-22, active forecast_run trained_until = 2016-05-22, 2016-05-23..2016-06-19."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", None)
    _cleanup_after_m5()

    active = get_active_forecast_run()
    assert active is not None and active["id"] >= 13

    ctx = get_business_context()
    assert ctx["business_date"] == "2016-05-22"
    assert ctx["forecast_run_id"] == active["id"]
    assert ctx["forecast_start"] == "2016-05-23"
    assert ctx["forecast_end"] == "2016-06-19"
    assert ctx["history_end"] == "2016-05-22"
    assert ctx["data_label"] == "Walmart M5 (29/01/2011–22/05/2016)"

    resp = client.get(
        "/api/system/business-date",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["business_date"] == "2016-05-22"
    assert body["forecast_run_id"] == active["id"]
    assert body["forecast_start"] == "2016-05-23"
    assert body["forecast_end"] == "2016-06-19"


def test_invalid_run_ignored(monkeypatch, admin_token: str):
    """A5.2: Lần chạy is_valid = FALSE có trained_until lớn hơn không được chọn ở bất kỳ API hay tool nào."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", None)
    _cleanup_after_m5()

    baseline_active = get_active_forecast_run()
    assert baseline_active is not None
    expected_run_id = int(baseline_active["id"])

    # Tạo 1 lần chạy giả có trained_until rất mới nhưng is_valid = FALSE
    bad_run = execute_sql(
        """
        INSERT INTO forecast_runs
          (model_name, model_version, trained_until, horizon_days, metrics, params, is_valid, invalid_reason)
        VALUES ('lightgbm_global', 'v1.0-full-2016-07-01', '2016-07-01', 28, '{}'::jsonb, '{}'::jsonb, FALSE, 'Test invalid run')
        RETURNING id
        """,
        {},
    )[0]["id"]
    try:
        # Chèn 1 dòng dự báo giả cho bad_run để chắc chắn JOIN demand_forecasts cũng không chọn nó
        p_id = execute_sql("SELECT id FROM products WHERE sku_code = 'FOODS_3_795' LIMIT 1", {})[0]["id"]
        l_id = execute_sql("SELECT id FROM locations WHERE code = 'CA_1' LIMIT 1", {})[0]["id"]
        execute_sql(
            """
            INSERT INTO demand_forecasts (run_id, product_id, location_id, forecast_date, p10, p50, p90)
            VALUES (%(rid)s, %(p)s, %(l)s, '2016-07-02', 1, 99, 150)
            """,
            {"rid": bad_run, "p": p_id, "l": l_id},
        )

        active = get_active_forecast_run()
        assert active is not None
        assert active["id"] == expected_run_id
        assert str(active["trained_until"]) == "2016-05-22"

        ctx = get_business_context()
        assert ctx["forecast_run_id"] == expected_run_id
        assert ctx["business_date"] == "2016-05-22"

        headers = {"Authorization": f"Bearer {admin_token}"}
        latest_resp = client.get("/api/forecasts/runs/latest", headers=headers)
        assert latest_resp.status_code == 200
        assert latest_resp.json()["run"]["id"] == expected_run_id

        summary_resp = client.get("/api/forecasts/latest/summary", headers=headers)
        assert summary_resp.status_code == 200
        assert summary_resp.json()["run_id"] == expected_run_id

        all_runs_resp = client.get("/api/forecasts", headers=headers)
        assert all_runs_resp.status_code == 200
        by_id = {r["id"]: r for r in all_runs_resp.json()}
        assert by_id[bad_run]["is_valid"] is False
        assert by_id[bad_run]["invalid_reason"] == "Test invalid run"
        assert by_id[expected_run_id]["is_valid"] is True

        rk = get_stock_risk(product_id="FOODS_3_795", location_id="CA_1")
        assert rk["forecast_run_id"] == expected_run_id

        fc = get_forecasts_summary(product_ids="FOODS_3_795", location_id="CA_1", horizon_days=7)
        assert fc["products"][0]["run_id"] == expected_run_id
        assert fc["products"][0]["period_start"] == "2016-05-23"

        # Kiểm tra based_on_invalid_forecast trên phiếu trỏ tới run #15 (nếu có trong DB test)
        inv_prs = execute_sql(
            """
            SELECT DISTINCT pr.id
            FROM purchase_requests pr
            JOIN purchase_request_lines prl ON prl.request_id = pr.id
            JOIN forecast_runs fr ON fr.id = prl.forecast_run_id
            WHERE fr.is_valid = FALSE
            LIMIT 1
            """,
            {},
        )
        if inv_prs:
            pr_id = inv_prs[0]["id"]
            det = client.get(f"/api/requests/{pr_id}", headers=headers)
            assert det.status_code == 200
            assert det.json()["based_on_invalid_forecast"] is True
            lst = client.get("/api/requests?limit=100", headers=headers)
            assert lst.status_code == 200
            matched = [it for it in lst.json()["items"] if it["id"] == pr_id]
            assert matched and matched[0]["based_on_invalid_forecast"] is True
    finally:
        execute_sql("DELETE FROM forecast_runs WHERE id = %(rid)s", {"rid": bad_run})


def test_incomplete_day_skips_retrain(admin_token: str):
    """A5.3: Import 10/30 SKU cho 2016-05-23 -> dữ liệu vẫn lưu, không train lại, audit FORECAST_SKIP nêu '10/30 SKU'."""
    _cleanup_after_m5()
    pairs = _active_sku_pairs()[:10]
    assert len(pairs) == 10

    runs_before = execute_sql("SELECT COUNT(*) AS cnt FROM forecast_runs", {})[0]["cnt"]
    lines = ["item_id,store_id,date,qty_sold,sell_price"] + [
        f"{r['sku_code']},{r['store_code']},2016-05-23,5,2.50" for r in pairs
    ]
    csv_bytes = "\n".join(lines).encode("utf-8")

    try:
        resp = client.post(
            "/api/import/sales",
            headers={"Authorization": f"Bearer {admin_token}"},
            files={"file": ("partial_2016_05_23.csv", io.BytesIO(csv_bytes), "text/csv")},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["rows_inserted"] == 10

        saved = execute_sql("SELECT COUNT(*) AS cnt FROM demand_history WHERE sale_date = '2016-05-23'", {})[0]["cnt"]
        assert saved == 10

        runs_after = execute_sql("SELECT COUNT(*) AS cnt FROM forecast_runs", {})[0]["cnt"]
        assert runs_after == runs_before

        ev = execute_sql(
            """
            SELECT action, after_data
            FROM audit_logs
            WHERE entity = 'forecast_runs'
            ORDER BY id DESC LIMIT 1
            """,
            {},
        )[0]
        assert ev["action"] == "FORECAST_SKIP"
        assert "10/30 SKU" in (ev["after_data"] or {}).get("reason", "")
    finally:
        _cleanup_after_m5()


def test_gap_skips_retrain():
    """A5.4: Import đủ 30 SKU cho 2016-05-25 (bỏ trống 23–24/05) -> không train lại, lý do nêu khoảng trống."""
    _cleanup_after_m5()
    pairs = _active_sku_pairs()
    assert len(pairs) == 30

    runs_before = execute_sql("SELECT COUNT(*) AS cnt FROM forecast_runs", {})[0]["cnt"]
    sales_df = pd.DataFrame(
        [
            {
                "item_id": r["sku_code"],
                "store_id": r["store_code"],
                "date": "2016-05-25",
                "qty_sold": 4,
                "sell_price": 2.50,
            }
            for r in pairs
        ]
    )
    try:
        imp_res = import_sales(sales_df, user_id=1)
        assert imp_res.rows_inserted == 30

        asyncio.run(trigger_forecast_rerun())

        runs_after = execute_sql("SELECT COUNT(*) AS cnt FROM forecast_runs", {})[0]["cnt"]
        assert runs_after == runs_before

        ev = execute_sql(
            """
            SELECT action, after_data
            FROM audit_logs
            WHERE entity = 'forecast_runs'
            ORDER BY id DESC LIMIT 1
            """,
            {},
        )[0]
        assert ev["action"] == "FORECAST_SKIP"
        reason = (ev["after_data"] or {}).get("reason", "")
        assert "23/05" in reason and "24/05" in reason
    finally:
        _cleanup_after_m5()


def test_complete_day_retrains():
    """A5.5: Import đủ 30 SKU cho 2016-05-23 (liên tiếp sau 2016-05-22) -> có lần chạy mới trained_until = 2016-05-23."""
    _cleanup_after_m5()
    pairs = _active_sku_pairs()
    assert len(pairs) == 30

    sales_df = pd.DataFrame(
        [
            {
                "item_id": r["sku_code"],
                "store_id": r["store_code"],
                "date": "2016-05-23",
                "qty_sold": 5,
                "sell_price": 2.50,
            }
            for r in pairs
        ]
    )
    try:
        imp_res = import_sales(sales_df, user_id=1)
        assert imp_res.rows_inserted == 30

        asyncio.run(trigger_forecast_rerun())

        runs = execute_sql(
            """
            SELECT id, trained_until::text AS trained_until, is_valid
            FROM forecast_runs
            WHERE trained_until = '2016-05-23'::date AND is_valid = TRUE
            ORDER BY id DESC LIMIT 1
            """,
            {},
        )
        assert len(runs) == 1
        assert runs[0]["trained_until"] == "2016-05-23"
    finally:
        _cleanup_after_m5()


def test_lag_uses_calendar_days():
    """A5.6: Chuỗi có khoảng trống 3 ngày -> lag_7 của ngày t luôn là giá trị ngày t-7 theo lịch (hoặc NaN nếu trống)."""
    all_dates = pd.date_range("2016-01-01", periods=40, freq="D")
    gap_dates = {pd.Timestamp("2016-01-15"), pd.Timestamp("2016-01-16"), pd.Timestamp("2016-01-17")}
    kept_dates = [d for d in all_dates if d not in gap_dates]
    val_by_date = {d: float(idx + 1) for idx, d in enumerate(all_dates)}

    # Kiểm tra build_features (DB path)
    db_df = pd.DataFrame(
        {
            "sku_code": ["SKU_GAP"] * len(kept_dates),
            "store_code": ["CA_1"] * len(kept_dates),
            "sale_date": kept_dates,
            "qty_sold": [val_by_date[d] for d in kept_dates],
            "sell_price": [2.0] * len(kept_dates),
            "is_event": [0] * len(kept_dates),
            "snap": [0] * len(kept_dates),
        }
    )
    feat_db, _ = build_features(db_df, mode="train")
    for _, row in feat_db.iterrows():
        target_d = row["sale_date"] - pd.Timedelta(days=7)
        if target_d in val_by_date and target_d not in gap_dates:
            assert row["lag_7"] == pytest.approx(val_by_date[target_d])
        else:
            assert np.isnan(row["lag_7"]), f"Kỳ vọng NaN tại {row['sale_date'].date()} (t-7={target_d.date()}), nhận {row['lag_7']}"

    # Kiểm tra create_features (CSV path)
    csv_df = pd.DataFrame(
        {
            "store_id": ["CA_1"] * len(kept_dates),
            "item_id": ["SKU_GAP"] * len(kept_dates),
            "cat_id": ["FOODS"] * len(kept_dates),
            "dept_id": ["FOODS_1"] * len(kept_dates),
            "date": kept_dates,
            "sales": [val_by_date[d] for d in kept_dates],
            "sell_price": [2.0] * len(kept_dates),
            "is_event": [0] * len(kept_dates),
            "snap": [0] * len(kept_dates),
        }
    )
    feat_csv = create_features(csv_df)
    for _, row in feat_csv.iterrows():
        target_d = row["date"] - pd.Timedelta(days=7)
        if target_d in val_by_date and target_d not in gap_dates:
            assert row["lag_7"] == pytest.approx(val_by_date[target_d])
        else:
            assert np.isnan(row["lag_7"])


def test_model_dir_isolated():
    """A5.7: Sau khi huấn luyện trong test, ml/saved_models/ không có file mới hay bị sửa đổi."""
    prod_dir = Path(DEFAULT_MODEL_DIR)
    active_model_dir = Path(get_model_dir())
    assert active_model_dir.resolve() != prod_dir.resolve()

    before_snapshot = {
        p.relative_to(prod_dir).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in prod_dir.rglob("*")
        if p.is_file()
    }

    _cleanup_after_m5()
    pairs = _active_sku_pairs()
    sales_df = pd.DataFrame(
        [
            {
                "item_id": r["sku_code"],
                "store_id": r["store_code"],
                "date": "2016-05-23",
                "qty_sold": 5,
                "sell_price": 2.50,
            }
            for r in pairs
        ]
    )
    try:
        import_sales(sales_df, user_id=1)
        asyncio.run(trigger_forecast_rerun())

        # File mô hình được ghi vào thư mục tạm MODEL_DIR
        assert (active_model_dir / "lgbm_full_2016-05-23_p50.txt").exists()

        # Thư mục thật ml/saved_models/ không đổi
        after_snapshot = {
            p.relative_to(prod_dir).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in prod_dir.rglob("*")
            if p.is_file()
        }
        assert after_snapshot == before_snapshot
    finally:
        _cleanup_after_m5()


def test_metrics_have_source():
    """A5.8: metrics của lần chạy #13 có metrics_source và metrics_model_trained_until, giữ nguyên số liệu."""
    rows = execute_sql("SELECT metrics FROM forecast_runs WHERE id = 13", {})
    assert len(rows) == 1
    m = rows[0]["metrics"]
    assert m.get("metrics_source") == "benchmark"
    assert m.get("metrics_model_trained_until") == "2016-03-27"
    assert m.get("wape_overall") == pytest.approx(0.5540)
    assert m.get("rmsse_overall") == pytest.approx(0.6996)
