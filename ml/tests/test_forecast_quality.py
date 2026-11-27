"""Tests chất lượng mô hình dự báo (Part G: G1, G7)."""

import json
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

import backend.core.config as config
from backend.core.database import _clean_dsn, execute_sql
from ml.features import DB_FEATURE_COLS, build_features
from ml.save_forecasts import recursive_forecast


class _SpyModel:
    """Mô hình giả lập trả về hằng số khác nhau nhưng ghi lại X_step nhìn thấy mỗi ngày."""

    def __init__(self, const_pred: float):
        self.const_pred = const_pred
        self.seen_lag7: list[float] = []
        self.seen_rm7: list[float] = []

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        self.seen_lag7.append(float(X["lag_7"].iloc[0]))
        self.seen_rm7.append(float(X["rolling_mean_7"].iloc[0]))
        return np.full(len(X), self.const_pred, dtype=float)


def test_single_recursive_path():
    """G1: Với một SKU giả lập, lag_7 mà mô hình P10, P50, P90 nhìn thấy ở ngày thứ 10 bằng nhau."""
    hist_dates = pd.date_range("2016-04-01", periods=35, freq="D")
    fut_dates = pd.date_range("2016-05-06", periods=14, freq="D")

    rows = []
    for i, d in enumerate(hist_dates):
        rows.append(
            {
                "sku_code": "SKU_SIM_1",
                "store_code": "CA_1",
                "category": "FOODS",
                "product_id": 1,
                "location_id": 1,
                "sale_date": d,
                "qty_sold": float((i % 7) + 1),
                "sell_price": 2.5,
                "is_event": 0,
                "snap": 0,
                "is_future": False,
            }
        )
    for d in fut_dates:
        rows.append(
            {
                "sku_code": "SKU_SIM_1",
                "store_code": "CA_1",
                "category": "FOODS",
                "product_id": 1,
                "location_id": 1,
                "sale_date": d,
                "qty_sold": np.nan,
                "sell_price": 2.5,
                "is_event": 0,
                "snap": 0,
                "is_future": True,
            }
        )

    df = pd.DataFrame(rows)
    df_feat, enc = build_features(df, mode="train")

    # Cố tình cho 3 phân vị và mean trả về các số rất khác nhau để kiểm chứng không tách chuỗi
    m10 = _SpyModel(0.5)
    m50 = _SpyModel(3.0)
    m90 = _SpyModel(12.0)
    m_mean = _SpyModel(4.2)

    out = recursive_forecast(
        df_feat,
        {"p10": m10, "p50": m50, "p90": m90, "mean": m_mean},
        enc,
        horizon=14,
    )
    assert len(out) == 14
    # Ngày thứ 10 (index 9): cả 3 mô hình phân vị đều nhìn thấy cùng một lag_7 (= giá trị mean ngày thứ 3 = 4.2)
    assert m10.seen_lag7[9] == m50.seen_lag7[9] == m90.seen_lag7[9] == pytest.approx(4.2)
    assert m10.seen_rm7[9] == m50.seen_rm7[9] == m90.seen_rm7[9]
    assert out.attrs.get("recursive_feed") == "mean"


def test_eval_script_matches_run13(tmp_path):
    """G7: Chạy eval_holdout.py --from-run 13 trên dữ liệu cố định của test khớp đúng chỉ số tính tay."""
    rows = execute_sql(
        """
        SELECT p.sku_code AS item_id, l.code AS store_id,
               df.forecast_date::text AS date,
               df.p10::float AS p10, df.p50::float AS p50, df.p90::float AS p90
        FROM demand_forecasts df
        JOIN products p ON p.id = df.product_id
        JOIN locations l ON l.id = df.location_id
        WHERE df.run_id = 13
        ORDER BY l.code, p.sku_code, df.forecast_date
        """,
        {},
    )
    assert len(rows) == 840
    df13 = pd.DataFrame(rows)

    # Tạo bộ dữ liệu thực tế cố định (deterministic): y = round(p50 + 1) cho từng dòng
    df_act = df13[["item_id", "store_id", "date"]].copy()
    df_act["qty_sold"] = np.round(df13["p50"].to_numpy(dtype=float) + 1.0)
    act_csv = tmp_path / "fixed_actuals.csv"
    df_act.to_csv(act_csv, index=False)

    # Tính tay các chỉ số kỳ vọng
    y = df_act["qty_sold"].to_numpy(dtype=float)
    p10 = df13["p10"].to_numpy(dtype=float)
    p50 = df13["p50"].to_numpy(dtype=float)
    p90 = df13["p90"].to_numpy(dtype=float)
    exp_wape = float(np.sum(np.abs(y - p50)) / np.sum(np.abs(y)))
    exp_rmse = float(np.sqrt(np.mean((y - p50) ** 2)))
    exp_cov = float(np.mean((y >= p10) & (y <= p90)))
    exp_sum_p50 = float(np.sum(p50))

    df_wk = df13.copy()
    df_wk["qty_sold"] = y
    df_wk["date_dt"] = pd.to_datetime(df_wk["date"])
    df_wk["week"] = ((df_wk["date_dt"] - df_wk["date_dt"].min()).dt.days // 7) + 1
    wk = df_wk.groupby(["store_id", "item_id", "week"], as_index=False).agg(
        y_sum=("qty_sold", "sum"), p50_sum=("p50", "sum")
    )
    exp_wape_7d = float(np.sum(np.abs(wk["y_sum"] - wk["p50_sum"])) / np.sum(np.abs(wk["y_sum"])))

    out_dir = tmp_path / "eval_out"
    proc = subprocess.run(
        [
            sys.executable,
            "ml/eval_holdout.py",
            "--dsn",
            _clean_dsn(config.get_database_url()),
            "--from-run",
            "13",
            "--actuals",
            str(act_csv),
            "--out",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"

    res_path = out_dir / "ket_qua_run13.json"
    assert res_path.exists()
    res = json.loads(res_path.read_text(encoding="utf-8"))

    assert res["daily_metrics"]["p50"]["wape"] == pytest.approx(exp_wape, abs=1e-3)
    assert res["daily_metrics"]["p50"]["rmse"] == pytest.approx(exp_rmse, abs=1e-3)
    assert res["daily_metrics"]["p50"]["total_pred"] == pytest.approx(exp_sum_p50, abs=0.2)
    assert res["weekly_7d_wape"]["p50"] == pytest.approx(exp_wape_7d, abs=1e-3)
    assert res["quantile_metrics"]["coverage_p10_p90"] == pytest.approx(exp_cov, abs=1e-3)
