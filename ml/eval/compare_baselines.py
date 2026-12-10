"""
So sánh 5 mô hình dự báo (Seasonal Naive 7, MA28, ETS, LightGBM mean #16, LightGBM P50 #16)
trên kỳ holdout 23/05–19/06/2016 (840 điểm, 30 SKU) — CHỈ ĐÁNH GIÁ, không ghi vào DB.

Chạy:
  python ml/eval/compare_baselines.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import warnings
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import numpy as np
import pandas as pd
import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

from ml.data_loader import _clean_dsn


def _load_actuals_csv(actuals_csv: Path) -> pd.DataFrame:
    df = pd.read_csv(actuals_csv)
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    df["qty_sold"] = df["qty_sold"].astype(float)
    return df[["item_id", "store_id", "date", "qty_sold"]]


def _load_forecasts_run(dsn: str, run_id: int) -> Tuple[pd.DataFrame, str, dict | None]:
    with psycopg.connect(_clean_dsn(dsn), row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trained_until::text AS trained_until, interval_calibration FROM forecast_runs WHERE id = %(rid)s",
                {"rid": run_id},
            )
            run_row = cur.fetchone()
            if not run_row:
                raise ValueError(f"Không tìm thấy forecast_run id={run_id}")
            cur.execute(
                """
                SELECT p.sku_code AS item_id, l.code AS store_id,
                       df.forecast_date::text AS date,
                       df.p10::float AS p10, df.p50::float AS p50, df.p90::float AS p90,
                       df.mean::float AS mean
                FROM demand_forecasts df
                JOIN products p ON p.id = df.product_id
                JOIN locations l ON l.id = df.location_id
                WHERE df.run_id = %(rid)s
                ORDER BY l.code, p.sku_code, df.forecast_date
                """,
                {"rid": run_id},
            )
            rows = cur.fetchall()
    return pd.DataFrame(rows), run_row["trained_until"], run_row.get("interval_calibration")

MODEL_SPECS: List[Tuple[str, str, str]] = [
    ("M1", "seasonal_naive_7", "Seasonal Naive 7"),
    ("M2", "ma_28", "MA28"),
    ("M3", "ets", "ETS (add, damped, s=7)"),
    ("M4", "lgbm_mean", "LightGBM mean (#16)"),
    ("M5", "lgbm_p50", "LightGBM P50 (#16)"),
]


def compute_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, Any]:
    """Tính 6 chỉ số chuẩn (MAE, RMSE, WAPE, MAPE bỏ y=0, sMAPE (0,0)=0, bias)."""
    yt = np.asarray(y_true, dtype=float)
    yp = np.asarray(y_pred, dtype=float)
    n = int(len(yt))
    if n == 0:
        return {
            "n_points": 0,
            "mae": np.nan,
            "rmse": np.nan,
            "wape": np.nan,
            "mape": np.nan,
            "mape_excluded_zero": 0,
            "smape": np.nan,
            "bias": np.nan,
            "total_actual": 0.0,
            "total_pred": 0.0,
        }

    abs_err = np.abs(yt - yp)
    mae = float(np.mean(abs_err))
    rmse = float(np.sqrt(np.mean((yt - yp) ** 2)))
    sum_y = float(np.sum(yt))
    sum_yp = float(np.sum(yp))
    wape = float(np.sum(abs_err) / sum_y) if sum_y > 0 else np.nan
    bias = float((sum_yp - sum_y) / sum_y) if sum_y > 0 else np.nan

    pos_mask = yt > 0
    excluded_zero = int(np.sum(~pos_mask))
    mape = float(np.mean(abs_err[pos_mask] / yt[pos_mask])) if np.any(pos_mask) else np.nan

    denom = np.abs(yt) + np.abs(yp)
    smape_terms = np.where(denom == 0.0, 0.0, 2.0 * abs_err / np.where(denom == 0.0, 1.0, denom))
    smape = float(np.mean(smape_terms))

    return {
        "n_points": n,
        "mae": mae,
        "rmse": rmse,
        "wape": wape,
        "mape": mape,
        "mape_excluded_zero": excluded_zero,
        "smape": smape,
        "bias": bias,
        "total_actual": sum_y,
        "total_pred": sum_yp,
    }


def predict_ma28(history_values: np.ndarray, horizon: int = 28) -> np.ndarray:
    """Trung bình 28 ngày cuối, đều cho mọi ngày trong kỳ dự báo."""
    arr = np.asarray(history_values, dtype=float)
    val = float(np.mean(arr[-28:])) if len(arr) else 0.0
    return np.full(horizon, val, dtype=float)


def predict_seasonal_naive_7(history_values: np.ndarray, horizon: int = 28) -> np.ndarray:
    """Lặp lại 7 ngày cuối của chuỗi lịch sử."""
    arr = np.asarray(history_values, dtype=float)
    if len(arr) < 7:
        return predict_ma28(arr, horizon)
    last7 = arr[-7:]
    return np.tile(last7, int(np.ceil(horizon / 7)))[:horizon].astype(float)


def fit_predict_ets(series_365: np.ndarray, horizon: int = 28) -> Tuple[np.ndarray | None, str, str | None]:
    """
    Fit ETS trên 365 ngày cuối (add trend damped + add seasonal s=7).
    Lỗi thì dự phòng ETS đơn giản (trend=None, seasonal=None); vẫn lỗi thì trả (None, 'excluded', err).
    """
    from statsmodels.tsa.holtwinters import ExponentialSmoothing

    y = np.asarray(series_365, dtype=float)
    if len(y) > 365:
        y = y[-365:]

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            model = ExponentialSmoothing(
                y,
                trend="add",
                damped_trend=True,
                seasonal="add",
                seasonal_periods=7,
            )
            fit = model.fit(optimized=True)
            pred = np.asarray(fit.forecast(horizon), dtype=float)
            if pred.shape == (horizon,) and np.all(np.isfinite(pred)):
                return np.maximum(0.0, pred), "primary", None
            primary_err = "Dự báo ETS chính chứa NaN/Inf"
        except Exception as exc:
            primary_err = f"{type(exc).__name__}: {exc}"

        try:
            fb_model = ExponentialSmoothing(y, trend=None, seasonal=None)
            fb_fit = fb_model.fit(optimized=True)
            pred = np.asarray(fb_fit.forecast(horizon), dtype=float)
            if pred.shape == (horizon,) and np.all(np.isfinite(pred)):
                return np.maximum(0.0, pred), "fallback_simple", primary_err
            return None, "excluded", f"primary={primary_err}; fallback=NaN/Inf"
        except Exception as exc2:
            return None, "excluded", f"primary={primary_err}; fallback={type(exc2).__name__}: {exc2}"


def load_history_365(dsn: str, trained_until: str, days: int = 365) -> pd.DataFrame:
    sql = """
        SELECT p.sku_code AS item_id, l.code AS store_id,
               dh.sale_date, dh.qty_sold::float AS qty_sold
        FROM demand_history dh
        JOIN products p ON p.id = dh.product_id
        JOIN locations l ON l.id = dh.location_id
        WHERE dh.sale_date <= %(t)s::date
          AND dh.sale_date >= (%(t)s::date - (%(d)s::int - 1) * INTERVAL '1 day')
        ORDER BY l.code, p.sku_code, dh.sale_date
    """
    with psycopg.connect(_clean_dsn(dsn), row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, {"t": trained_until, "d": days})
            rows = cur.fetchall()
    df = pd.DataFrame(rows)
    df["sale_date"] = pd.to_datetime(df["sale_date"])
    return df


def build_statistical_forecasts(
    hist_df: pd.DataFrame,
    trained_until: str,
    horizon: int = 28,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    t_end = pd.Timestamp(trained_until)
    hist_dates = pd.date_range(t_end - pd.Timedelta(days=364), t_end, freq="D")
    future_dates = pd.date_range(t_end + pd.Timedelta(days=1), periods=horizon, freq="D")

    records: List[Dict[str, Any]] = []
    ets_fallback_skus: List[Dict[str, str]] = []
    ets_excluded_skus: List[Dict[str, str]] = []

    for (store_id, item_id), grp in hist_df.groupby(["store_id", "item_id"], sort=True):
        s = grp.set_index("sale_date")["qty_sold"].reindex(hist_dates, fill_value=0.0).to_numpy(dtype=float)
        sn7 = predict_seasonal_naive_7(s, horizon=horizon)
        ma28 = predict_ma28(s, horizon=horizon)
        ets_pred, ets_mode, ets_err = fit_predict_ets(s, horizon=horizon)
        if ets_mode == "fallback_simple":
            ets_fallback_skus.append({"item_id": item_id, "store_id": store_id, "reason": str(ets_err)})
        elif ets_mode == "excluded":
            ets_excluded_skus.append({"item_id": item_id, "store_id": store_id, "reason": str(ets_err)})

        for i, d in enumerate(future_dates):
            records.append(
                {
                    "item_id": item_id,
                    "store_id": store_id,
                    "date": d.strftime("%Y-%m-%d"),
                    "seasonal_naive_7": float(sn7[i]),
                    "ma_28": float(ma28[i]),
                    "ets": float(ets_pred[i]) if ets_pred is not None else np.nan,
                }
            )

    ets_log = {
        "config_primary": "ExponentialSmoothing(trend='add', damped_trend=True, seasonal='add', seasonal_periods=7) on last 365 days, clipped >= 0",
        "config_fallback": "ExponentialSmoothing(trend=None, seasonal=None) clipped >= 0",
        "fallback_count": len(ets_fallback_skus),
        "fallback_skus": ets_fallback_skus,
        "excluded_count": len(ets_excluded_skus),
        "excluded_skus": ets_excluded_skus,
    }
    return pd.DataFrame(records), ets_log


def compute_lgbm_interval_coverage(df: pd.DataFrame, calibration: dict | None) -> Dict[str, Any]:
    y = df["qty_sold"].to_numpy(dtype=float)
    p10 = df["p10"].to_numpy(dtype=float)
    p90 = df["p90"].to_numpy(dtype=float)
    daily_cov = float(np.mean((y >= p10) & (y <= p90)))
    daily_width = float(np.mean(p90 - p10))

    cal = calibration or {}
    wk_df = df.groupby(["store_id", "item_id", "week"], as_index=False).agg(
        actual_sum=("qty_sold", "sum"),
        mean_sum=("lgbm_mean", "sum"),
    )
    h7 = cal["h7"]
    use_by_week = bool(h7.get("use_by_week", False)) and isinstance(h7.get("by_week"), dict)
    lows, highs = [], []
    for _, r in wk_df.iterrows():
        wk_key = str(int(r["week"]))
        if use_by_week and wk_key in h7["by_week"]:
            q10_r, q90_r = float(h7["by_week"][wk_key]["q10"]), float(h7["by_week"][wk_key]["q90"])
        else:
            q10_r, q90_r = float(h7["q10"]), float(h7["q90"])
        lows.append(q10_r * float(r["mean_sum"]))
        highs.append(q90_r * float(r["mean_sum"]))
    wk_df["low"] = lows
    wk_df["high"] = highs
    wk_in = (wk_df["actual_sum"] >= wk_df["low"]) & (wk_df["actual_sum"] <= wk_df["high"])

    m_df = df.groupby(["store_id", "item_id"], as_index=False).agg(
        actual_sum=("qty_sold", "sum"),
        mean_sum=("lgbm_mean", "sum"),
    )
    q10_28 = float(cal["h28"]["q10"])
    q90_28 = float(cal["h28"]["q90"])
    m_df["low"] = q10_28 * m_df["mean_sum"]
    m_df["high"] = q90_28 * m_df["mean_sum"]
    m_in = (m_df["actual_sum"] >= m_df["low"]) & (m_df["actual_sum"] <= m_df["high"])

    return {
        "daily_p10_p90": {
            "n_points": int(len(df)),
            "covered": int(np.sum((y >= p10) & (y <= p90))),
            "coverage": round(daily_cov, 4),
            "avg_width": round(daily_width, 4),
        },
        "weekly_calibrated_80pct": {
            "n_points": int(len(wk_df)),
            "covered": int(wk_in.sum()),
            "below": int((wk_df["actual_sum"] < wk_df["low"]).sum()),
            "above": int((wk_df["actual_sum"] > wk_df["high"]).sum()),
            "coverage": round(float(wk_in.mean()), 4),
            "avg_width": round(float((wk_df["high"] - wk_df["low"]).mean()), 2),
        },
        "total_28d_calibrated_80pct": {
            "n_points": int(len(m_df)),
            "covered": int(m_in.sum()),
            "below": int((m_df["actual_sum"] < m_df["low"]).sum()),
            "above": int((m_df["actual_sum"] > m_df["high"]).sum()),
            "coverage": round(float(m_in.mean()), 4),
            "avg_width": round(float((m_df["high"] - m_df["low"]).mean()), 2),
        },
    }


def _aggregate_tables(df: pd.DataFrame) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Trả về (df_tong, df_sku, df_28d_by_sku)."""
    wk_agg_cols = {"qty_sold": "sum"}
    for _, col, _ in MODEL_SPECS:
        wk_agg_cols[col] = lambda s: s.sum(min_count=1)
    df_week = df.groupby(["store_id", "item_id", "week"], as_index=False).agg(wk_agg_cols)
    df_28d = df.groupby(["store_id", "item_id"], as_index=False).agg(wk_agg_cols)

    levels = [
        ("theo_ngay", df),
        ("theo_tuan", df_week),
        ("tong_28_ngay", df_28d),
    ]

    tong_rows: List[Dict[str, Any]] = []
    sku_rows: List[Dict[str, Any]] = []

    for level_name, ldf in levels:
        for code, col, label in MODEL_SPECS:
            valid = ldf[ldf[col].notna()]
            m = compute_metrics(valid["qty_sold"].to_numpy(dtype=float), valid[col].to_numpy(dtype=float))
            tong_rows.append(
                {
                    "ma_mo_hinh": code,
                    "mo_hinh": label,
                    "col": col,
                    "muc": level_name,
                    "so_sku": int(valid[["store_id", "item_id"]].drop_duplicates().shape[0]),
                    "so_diem": m["n_points"],
                    "mae": round(m["mae"], 4),
                    "rmse": round(m["rmse"], 4),
                    "wape": round(m["wape"], 4),
                    "mape": round(m["mape"], 4) if pd.notna(m["mape"]) else np.nan,
                    "mape_diem_bi_loai": m["mape_excluded_zero"],
                    "smape": round(m["smape"], 4),
                    "bias": round(m["bias"], 4),
                    "tong_thuc": round(m["total_actual"], 2),
                    "tong_du_bao": round(m["total_pred"], 2),
                }
            )
            for (store_id, item_id), sgrp in valid.groupby(["store_id", "item_id"], sort=True):
                sm = compute_metrics(sgrp["qty_sold"].to_numpy(dtype=float), sgrp[col].to_numpy(dtype=float))
                sku_rows.append(
                    {
                        "item_id": item_id,
                        "store_id": store_id,
                        "ma_mo_hinh": code,
                        "mo_hinh": label,
                        "col": col,
                        "muc": level_name,
                        "so_diem": sm["n_points"],
                        "mae": round(sm["mae"], 4),
                        "rmse": round(sm["rmse"], 4),
                        "wape": round(sm["wape"], 4) if pd.notna(sm["wape"]) else np.nan,
                        "mape": round(sm["mape"], 4) if pd.notna(sm["mape"]) else np.nan,
                        "mape_diem_bi_loai": sm["mape_excluded_zero"],
                        "smape": round(sm["smape"], 4),
                        "bias": round(sm["bias"], 4) if pd.notna(sm["bias"]) else np.nan,
                        "tong_thuc": round(sm["total_actual"], 2),
                        "tong_du_bao": round(sm["total_pred"], 2),
                    }
                )

    return pd.DataFrame(tong_rows), pd.DataFrame(sku_rows), df_28d


def _plot_charts(df_tong: pd.DataFrame, df_28d: pd.DataFrame, out_dir: Path) -> Tuple[Path, Path]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.family"] = "DejaVu Sans"

    # Biểu đồ 1: WAPE theo tuần của 5 mô hình
    wk_df = df_tong[df_tong["muc"] == "theo_tuan"].copy()
    fig, ax = plt.subplots(figsize=(8.5, 4.8), dpi=150)
    colors = ["#7B8794", "#2E7D32", "#1565C0", "#C62828", "#EF6C00"]
    bars = ax.bar(wk_df["mo_hinh"], wk_df["wape"], color=colors[: len(wk_df)], width=0.58, edgecolor="#222222", linewidth=0.6)
    ax.set_ylabel("WAPE theo tuần (thấp hơn là tốt hơn)")
    ax.set_title("So sánh WAPE theo tuần của 5 mô hình (23/05–19/06/2016, 30 SKU × 4 tuần)")
    ax.set_ylim(0, max(wk_df["wape"]) * 1.22)
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    ax.set_axisbelow(True)
    plt.xticks(rotation=12, ha="right")
    for b, v in zip(bars, wk_df["wape"]):
        ax.text(b.get_x() + b.get_width() / 2, v + 0.006, f"{v:.4f}", ha="center", va="bottom", fontsize=9, fontweight="bold")
    fig.tight_layout()
    chart1 = out_dir / "wape_theo_tuan_5_mo_hinh.png"
    fig.savefig(chart1)
    plt.close(fig)

    # Biểu đồ 2: Tổng 28 ngày thực so với dự báo theo SKU
    s28 = df_28d.sort_values("qty_sold", ascending=True).reset_index(drop=True)
    labels = [f"{r['item_id']} ({r['store_id']})" for _, r in s28.iterrows()]
    y_pos = np.arange(len(labels))
    fig, ax = plt.subplots(figsize=(11.0, 9.5), dpi=150)
    ax.barh(y_pos, s28["qty_sold"], height=0.65, color="#CFD8DC", edgecolor="#455A64", linewidth=0.6, label="Thực tế (28 ngày)")
    ax.scatter(s28["ma_28"], y_pos, color="#2E7D32", marker="o", s=38, zorder=4, label="MA28")
    ax.scatter(s28["ets"], y_pos, color="#1565C0", marker="s", s=36, zorder=4, label="ETS")
    ax.scatter(s28["lgbm_mean"], y_pos, color="#C62828", marker="^", s=46, zorder=5, label="LightGBM mean (#16)")
    ax.set_yticks(y_pos)
    ax.set_yticklabels(labels, fontsize=8)
    ax.set_xlabel("Tổng số lượng 28 ngày (đơn vị)")
    ax.set_title("Tổng 28 ngày thực tế so với dự báo theo từng SKU (23/05–19/06/2016)")
    ax.grid(axis="x", linestyle="--", alpha=0.4)
    ax.set_axisbelow(True)
    ax.legend(loc="lower right", frameon=True)
    fig.tight_layout()
    chart2 = out_dir / "tong_28_ngay_thuc_vs_du_bao.png"
    fig.savefig(chart2)
    plt.close(fig)

    return chart1, chart2


def run_comparison(
    dsn: str,
    actuals_csv: Path,
    out_dir: Path,
    run_id: int = 16,
    trained_until: str = "2016-05-22",
    settings_meta: dict | None = None,
) -> Dict[str, Any]:
    np.random.seed(42)
    out_dir.mkdir(parents=True, exist_ok=True)

    df_actual = _load_actuals_csv(actuals_csv)
    df_lgbm, run_trained_until, calibration = _load_forecasts_run(dsn, run_id)
    df_lgbm = df_lgbm.rename(columns={"mean": "lgbm_mean", "p50": "lgbm_p50"})

    hist_df = load_history_365(dsn, trained_until, days=365)
    df_stat, ets_log = build_statistical_forecasts(hist_df, trained_until=trained_until, horizon=28)

    df = (
        df_actual.merge(df_lgbm, on=["item_id", "store_id", "date"], how="inner")
        .merge(df_stat, on=["item_id", "store_id", "date"], how="inner")
    )
    df["date_dt"] = pd.to_datetime(df["date"])
    df = df.sort_values(["store_id", "item_id", "date_dt"]).reset_index(drop=True)
    min_d = df["date_dt"].min()
    df["week"] = ((df["date_dt"] - min_d).dt.days // 7) + 1

    df_tong, df_sku, df_28d = _aggregate_tables(df)
    coverage = compute_lgbm_interval_coverage(df, calibration)

    tong_path = out_dir / "baseline_tong.csv"
    sku_path = out_dir / "baseline_theo_sku.csv"
    df_tong.to_csv(tong_path, index=False, encoding="utf-8")
    df_sku.to_csv(sku_path, index=False, encoding="utf-8")
    chart1, chart2 = _plot_charts(df_tong, df_28d, out_dir)

    wk = df_tong[df_tong["muc"] == "theo_tuan"].set_index("col")["wape"].to_dict()
    cross_check = {
        "ma28_weekly_wape": round(float(wk["ma_28"]), 4),
        "ma28_expected": 0.234,
        "ma28_diff": round(abs(float(wk["ma_28"]) - 0.234), 4),
        "ma28_ok": abs(float(wk["ma_28"]) - 0.234) <= 0.005,
        "lgbm_mean_weekly_wape": round(float(wk["lgbm_mean"]), 4),
        "lgbm_mean_expected": 0.279,
        "lgbm_mean_diff": round(abs(float(wk["lgbm_mean"]) - 0.279), 4),
        "lgbm_mean_ok": abs(float(wk["lgbm_mean"]) - 0.279) <= 0.005,
    }

    meta = {
        "settings_version": (settings_meta or {}).get("settings_version"),
        "settings_hash": (settings_meta or {}).get("settings_hash"),
        "settings_is_default": (settings_meta or {}).get("is_default"),
        "trained_until": trained_until,
        "run_trained_until": run_trained_until,
        "forecast_run_id": run_id,
        "actuals_csv": str(actuals_csv),
        "n_rows": int(len(df)),
        "total_actual": float(df["qty_sold"].sum()),
        "ets_log": ets_log,
        "lgbm_interval_coverage": coverage,
        "cross_check": cross_check,
        "outputs": {
            "baseline_tong_csv": str(tong_path),
            "baseline_theo_sku_csv": str(sku_path),
            "chart_weekly_wape": str(chart1),
            "chart_28d_by_sku": str(chart2),
        },
    }
    meta_path = out_dir / "baseline_meta.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def main() -> None:
    load_dotenv(ROOT_DIR / ".env")
    from backend.core.config import get_database_url

    parser = argparse.ArgumentParser(description="So sánh 5 mô hình baseline trên kỳ holdout 23/05-19/06/2016")
    parser.add_argument("--actuals", default=str(ROOT_DIR / "ml" / "eval" / "data" / "m5_that_2305_1906.csv"))
    parser.add_argument("--out", default=str(ROOT_DIR / "docs" / "evidence" / "FIX_14"))
    parser.add_argument("--run-id", type=int, default=16)
    parser.add_argument("--trained-until", default="2016-05-22")
    parser.add_argument("--allow-nondefault-settings", action="store_true", help="Cho phép chạy baseline khi cấu hình khác mặc định")
    args = parser.parse_args()

    from backend.core.settings import assert_default_settings_or_exit

    settings_meta = assert_default_settings_or_exit(allow_nondefault=args.allow_nondefault_settings)

    meta = run_comparison(
        dsn=get_database_url(),
        actuals_csv=Path(args.actuals),
        out_dir=Path(args.out),
        run_id=args.run_id,
        trained_until=args.trained_until,
        settings_meta=settings_meta,
    )
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
