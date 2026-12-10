"""
Module lưu kết quả dự báo và đánh giá mô hình vào PostgreSQL:
- Bảng forecast_runs: lưu thông tin mô hình, phiên bản, metrics (WAPE, RMSSE), params.
- Bảng demand_forecasts: lưu chi tiết dự báo phân vị (p10, p50, p90).

Hỗ trợ 2 nguồn dữ liệu (--source):
1. 'db' (mặc định production): Đọc trực tiếp từ bảng demand_history trong PostgreSQL đến --train-until,
   huấn luyện cho mọi SKU đủ --min-history ngày và áp dụng fallback_forecast cho SKU mới ít lịch sử.
2. 'csv' (backward compatible): Đọc từ output/sales_clean_long.csv (30 SKU M5).
"""

import argparse
import copy
import json
import os
import sys

# Đảm bảo import được module ml khi chạy trực tiếp file script
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import lightgbm as lgb
import numpy as np
import pandas as pd
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ml.data_loader import (
    _clean_dsn,
    get_calendar_features,
    get_eligible_skus,
    load_from_db,
)
from ml.evaluate import evaluate_lgbm
from ml.features import (
    ALL_FEATURES,
    CATEGORICAL_FEATURES,
    DB_FEATURE_COLS,
    TARGET_COL,
    build_features,
    create_features,
    get_splits,
    load_raw_data,
)
from ml.train_lgbm import recursive_forecast as csv_recursive_forecast


DEFAULT_MODEL_DIR = os.path.join(BASE_DIR, "ml", "saved_models")
DEFAULT_TWEEDIE_POWER = 1.5
DEFAULT_INTERVAL_CALIBRATION = {
    "calibrated_on": "2016-04-25..2016-05-22",
    "tweedie_variance_power": 1.5,
    "h7": {
        "q10": 0.6669,
        "q90": 1.5238,
        "n": 120,
        "excluded_zero_mean": 0,
        "split_by_week": False,
        "split_by_week_reason": "Chỉ có 30 mẫu/tuần không đủ ổn định cho phân vị đuôi q10/q90 và không có xu hướng phình theo tuần (w4/w1=0.98); gộp 120 cặp SKU x tuần.",
    },
    "h28": {
        "q10": 0.8019,
        "q90": 1.3357,
        "n": 30,
        "excluded_zero_mean": 0,
    },
}


def get_model_dir() -> str:
    return os.environ.get("MODEL_DIR") or DEFAULT_MODEL_DIR


DEFAULT_TEST_METRICS = {
    "metrics_source": "benchmark",
    "metrics_model_trained_until": "2016-03-27",
    "eval_split": "test_out_of_sample",
    "eval_period": "2016-04-25 đến 2016-05-22",
    "description": "Kết quả kiểm định độc lập out-of-sample trên tập Test (không đánh giá lại in-sample)",
    "wape_overall": 0.5540,
    "rmsse_overall": 0.6996,
    "mae_overall": 2.1545,
    "bias_overall": 0.8917,
    "by_category": {
        "FOODS": {"wape": 0.4982, "rmsse": 0.6583},
        "HOUSEHOLD": {"wape": 0.5137, "rmsse": 0.6691},
        "HOBBIES": {"wape": 0.6732, "rmsse": 0.7851},
    },
}


def get_db_connection(dsn: str = None):
    return psycopg.connect(_clean_dsn(dsn))


def load_best_params() -> dict:
    return {
        "n_estimators": 200,
        "learning_rate": 0.03,
        "max_depth": 6,
        "num_leaves": 31,
        "objective": "regression_l1",
    }


def train_quantile_models(
    df_feat: pd.DataFrame,
    best_params: dict = None,
    tweedie_variance_power: float = None,
) -> dict:
    """
    Huấn luyện 4 mô hình LightGBM (p10, p50, p90, mean/Tweedie) trên dữ liệu từ DB.
    """
    params = best_params or load_best_params()
    train_clean = df_feat.dropna(subset=["lag_28"]).copy()
    if train_clean.empty:
        return {}

    X_train = train_clean[DB_FEATURE_COLS]
    y_train = train_clean["qty_sold"]

    m50 = lgb.LGBMRegressor(**params, random_state=42, verbosity=-1, n_jobs=-1)
    m50.fit(X_train, y_train)

    q_params = copy.deepcopy(params)
    q_params["objective"] = "quantile"

    m10 = lgb.LGBMRegressor(**q_params, alpha=0.10, random_state=42, verbosity=-1, n_jobs=-1)
    m10.fit(X_train, y_train)

    m90 = lgb.LGBMRegressor(**q_params, alpha=0.90, random_state=42, verbosity=-1, n_jobs=-1)
    m90.fit(X_train, y_train)

    power = DEFAULT_TWEEDIE_POWER if tweedie_variance_power is None else float(tweedie_variance_power)
    t_params = copy.deepcopy(params)
    t_params["objective"] = "tweedie"
    t_params["tweedie_variance_power"] = power
    m_mean = lgb.LGBMRegressor(**t_params, random_state=42, verbosity=-1, n_jobs=-1)
    m_mean.fit(X_train, y_train)

    return {"p10": m10, "p50": m50, "p90": m90, "mean": m_mean}


def save_models(models: dict, label_encoders: dict, suffix: str = "full"):
    """
    Lưu bộ mô hình LightGBM (p10, p50, p90, mean) kèm label_encoders vào MODEL_DIR (mặc định ml/saved_models).
    """
    model_dir = get_model_dir()
    os.makedirs(model_dir, exist_ok=True)
    if models:
        for q_name, model in models.items():
            if q_name == "mean":
                date_tag = suffix[5:] if suffix.startswith("full_") else suffix
                path = os.path.join(model_dir, f"lgbm_mean_{date_tag}.txt")
            else:
                path = os.path.join(model_dir, f"lgbm_{suffix}_{q_name}.txt")
            model.booster_.save_model(path)

    enc_path = os.path.join(model_dir, f"label_encoders_{suffix}.json")
    with open(enc_path, "w", encoding="utf-8") as f:
        json.dump(label_encoders or {}, f, ensure_ascii=False, indent=2)


def build_future_frame(
    eligible: list,
    train_until: str,
    horizon: int,
    dsn: str,
    label_encoders: dict,
) -> pd.DataFrame:
    """
    Tạo DataFrame khung ngày tương lai cho tất cả SKU đủ điều kiện,
    kèm 35 ngày lịch sử gần nhất để seed lag và rolling features.
    """
    if not eligible:
        return pd.DataFrame()

    clean_url = _clean_dsn(dsn)
    eligible_pairs = {(int(e["product_id"]), int(e["location_id"])) for e in eligible}

    # Lấy lịch sử 40 ngày gần nhất của từng SKU đến train_until
    sql = """
        SELECT
            p.sku_code,     l.code AS store_code,
            p.category,     dh.product_id, dh.location_id,
            dh.sale_date,   dh.qty_sold,
            dh.sell_price,  dh.is_event,  0 AS snap
        FROM demand_history dh
        JOIN products  p ON p.id = dh.product_id
        JOIN locations l ON l.id = dh.location_id
        WHERE dh.sale_date <= %(train_until)s::date
          AND dh.sale_date >= (%(train_until)s::date - INTERVAL '60 days')
        ORDER BY dh.product_id, dh.location_id, dh.sale_date
    """
    with psycopg.connect(clean_url, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, {"train_until": train_until})
            hist_rows = cur.fetchall()

    hist_df = pd.DataFrame(hist_rows) if hist_rows else pd.DataFrame()
    if not hist_df.empty:
        hist_df["sale_date"] = pd.to_datetime(hist_df["sale_date"])
        hist_df["qty_sold"] = hist_df["qty_sold"].astype(float)
        hist_df["sell_price"] = pd.to_numeric(hist_df["sell_price"], errors="coerce")
        mask = hist_df.apply(
            lambda r: (int(r["product_id"]), int(r["location_id"])) in eligible_pairs,
            axis=1,
        )
        hist_df = hist_df[mask].copy()
        hist_df["is_future"] = False

    last_prices = {}
    if not hist_df.empty:
        sorted_hist = hist_df.sort_values("sale_date")
        for (pid, lid), grp in sorted_hist.groupby(["product_id", "location_id"]):
            valid_p = grp["sell_price"].dropna()
            last_prices[(int(pid), int(lid))] = float(valid_p.iloc[-1]) if len(valid_p) > 0 else 1.0

    start_date = pd.Timestamp(train_until) + pd.Timedelta(days=1)
    future_dates = pd.date_range(start_date, periods=horizon, freq="D")

    future_rows = []
    for e in eligible:
        pid = int(e["product_id"])
        lid = int(e["location_id"])
        price = last_prices.get((pid, lid), 1.0)
        for d in future_dates:
            future_rows.append(
                {
                    "sku_code": e["sku_code"],
                    "store_code": e["store_code"],
                    "category": None,
                    "product_id": pid,
                    "location_id": lid,
                    "sale_date": d,
                    "qty_sold": np.nan,
                    "sell_price": price,
                    "is_event": 0,
                    "snap": 0,
                    "is_future": True,
                }
            )

    fut_only_df = pd.DataFrame(future_rows)
    combined = pd.concat([hist_df, fut_only_df], ignore_index=True)

    # Reindex từng chuỗi về lịch ngày liên tục (ngày lịch sử thiếu để NaN, không điền 0)
    # để shift/rolling trong build_features và recursive_forecast luôn tính theo ngày lịch.
    reindexed_parts = []
    for (pid, lid), grp in combined.groupby(["product_id", "location_id"], sort=False):
        grp = grp.sort_values("sale_date").drop_duplicates(subset=["sale_date"], keep="last")
        full_dates = pd.date_range(grp["sale_date"].min(), grp["sale_date"].max(), freq="D")
        g = grp.set_index("sale_date").reindex(full_dates).reset_index().rename(columns={"index": "sale_date"})
        g["product_id"] = int(pid)
        g["location_id"] = int(lid)
        g["sku_code"] = grp["sku_code"].iloc[0]
        g["store_code"] = grp["store_code"].iloc[0]
        g["is_future"] = g["is_future"].fillna(False).astype(bool)
        g["is_event"] = g["is_event"].fillna(0)
        g["snap"] = g["snap"].fillna(0)
        reindexed_parts.append(g)

    combined = pd.concat(reindexed_parts, ignore_index=True)
    combined, _ = build_features(combined, mode="predict", label_encoders=label_encoders)
    return combined


def recursive_forecast(
    future_df: pd.DataFrame,
    models: dict,
    label_encoders: dict,
    horizon: int = 28,
) -> pd.DataFrame:
    """
    Dự báo đệ quy từng ngày trong horizon trên MỘT chuỗi đệ quy chung.
    Ghi dự báo trung bình (mean) vào lịch sử cho ngày kế tiếp (nếu chưa có mean thì dùng p50).
    """
    out_cols = [
        "product_id",
        "location_id",
        "sku_code",
        "store_code",
        "forecast_date",
        "p10",
        "p50",
        "p90",
        "mean",
    ]
    if future_df.empty or not models:
        return pd.DataFrame(columns=out_cols)

    combined = future_df.sort_values(["store_code", "sku_code", "sale_date"]).reset_index(drop=True)
    combined["p10"] = np.nan
    combined["p50"] = np.nan
    combined["p90"] = np.nan
    combined["mean"] = np.nan

    has_mean = "mean" in models and models["mean"] is not None
    future_dates = sorted(combined[combined["is_future"] == True]["sale_date"].unique())
    reorder_count = 0

    for step_date in future_dates:
        grouped = combined.groupby(["store_code", "sku_code"])
        combined["lag_7"] = grouped["qty_sold"].shift(7)
        combined["lag_14"] = grouped["qty_sold"].shift(14)
        combined["lag_28"] = grouped["qty_sold"].shift(28)

        qty_shifted = grouped["qty_sold"].shift(1)
        combined["rolling_mean_7"] = qty_shifted.groupby(
            [combined["store_code"], combined["sku_code"]]
        ).transform(lambda x: x.rolling(7, min_periods=1).mean())
        combined["rolling_mean_28"] = qty_shifted.groupby(
            [combined["store_code"], combined["sku_code"]]
        ).transform(lambda x: x.rolling(28, min_periods=1).mean())
        combined["rolling_std_7"] = qty_shifted.groupby(
            [combined["store_code"], combined["sku_code"]]
        ).transform(lambda x: x.rolling(7, min_periods=1).std().fillna(0.0))

        mask = combined["sale_date"] == step_date
        X_step = combined.loc[mask, DB_FEATURE_COLS].fillna(0.0)

        pred_50 = np.clip(models["p50"].predict(X_step), 0.0, None).round(2)
        pred_10 = np.clip(models["p10"].predict(X_step), 0.0, None).round(2)
        pred_90 = np.clip(models["p90"].predict(X_step), 0.0, None).round(2)

        crossed = (pred_10 > pred_50) | (pred_50 > pred_90)
        reorder_count += int(np.sum(crossed))
        if np.any(crossed):
            ordered = np.sort(np.vstack([pred_10, pred_50, pred_90]), axis=0)
            pred_10, pred_50, pred_90 = ordered[0], ordered[1], ordered[2]

        if has_mean:
            pred_mean = np.clip(models["mean"].predict(X_step), 0.0, None).round(2)
            combined.loc[mask, "qty_sold"] = pred_mean
            combined.loc[mask, "mean"] = pred_mean
        else:
            combined.loc[mask, "qty_sold"] = pred_50

        combined.loc[mask, "p50"] = pred_50
        combined.loc[mask, "p10"] = pred_10
        combined.loc[mask, "p90"] = pred_90

    out = combined[combined["is_future"] == True].copy()
    out["forecast_date"] = out["sale_date"].dt.date.astype(str)
    result = out[out_cols].reset_index(drop=True)
    result.attrs["quantile_reorders"] = reorder_count
    result.attrs["recursive_feed"] = "mean" if has_mean else "p50"
    return result


def fallback_forecast(
    sku: dict,
    dsn: str,
    train_until: str,
    horizon: int = 28,
) -> pd.DataFrame:
    """
    Dự báo đơn giản cho SKU chưa đủ lịch sử.
    Dùng trung bình 7 ngày gần nhất (hoặc toàn bộ nếu ít hơn).

    p50 = mean(qty_sold trong 7 ngày gần nhất)
    p10 = max(0, p50 - std)
    p90 = p50 + std * 1.5

    Tất cả giá trị được làm tròn 2 chữ số thập phân.
    Không raise exception, chỉ ghi log.
    """
    pid = int(sku["product_id"])
    lid = int(sku["location_id"])
    sku_code = sku.get("sku_code", "")
    store_code = sku.get("store_code", "")

    p10, p50, p90 = 0.0, 1.0, 1.5
    try:
        sql = """
            SELECT qty_sold
            FROM demand_history
            WHERE product_id = %(pid)s
              AND location_id = %(lid)s
              AND sale_date <= %(train_until)s::date
            ORDER BY sale_date DESC
            LIMIT 7
        """
        with psycopg.connect(_clean_dsn(dsn), row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, {"pid": pid, "lid": lid, "train_until": train_until})
                rows = cur.fetchall()

        if rows:
            vals = np.array([float(r["qty_sold"]) for r in rows], dtype=float)
            mean_val = float(np.mean(vals))
            std_val = float(np.std(vals)) if len(vals) > 1 else 0.0

            p50 = round(max(0.0, mean_val), 2)
            p10 = round(max(0.0, p50 - std_val), 2)
            p10 = min(p10, p50)
            p90 = round(max(p50, p50 + std_val * 1.5), 2)
    except Exception as e:
        print(f"  [WARN] Lỗi khi tính fallback_forecast cho {sku_code}/{store_code}: {e}")

    start_date = pd.Timestamp(train_until) + pd.Timedelta(days=1)
    future_dates = pd.date_range(start_date, periods=horizon, freq="D")

    records = []
    for d in future_dates:
        records.append(
            {
                "product_id": pid,
                "location_id": lid,
                "sku_code": sku_code,
                "store_code": store_code,
                "forecast_date": d.date().isoformat(),
                "p10": p10,
                "p50": p50,
                "p90": p90,
                "mean": p50,
            }
        )
    return pd.DataFrame(records)


def compute_interval_calibration(
    df_eval: pd.DataFrame,
    calibrated_on: str = "2016-04-25..2016-05-22",
) -> dict:
    """
    Tính hệ số hiệu chỉnh khoảng [q10(r), q90(r)] của tỉ số r = actual_sum / mean_sum
    trên kỳ kiểm định cho kỳ 7 ngày (và theo tuần 1..4) và kỳ 28 ngày.
    """
    d = df_eval.copy()
    d["date"] = pd.to_datetime(d["date"])
    d = d.sort_values(["store_id", "item_id", "date"])
    min_date = d["date"].min()
    d["week"] = ((d["date"] - min_date).dt.days // 7) + 1

    # 7-day periods (SKU x week)
    wk_agg = (
        d.groupby(["store_id", "item_id", "week"], as_index=False)
        .agg(actual_sum=("qty_sold", "sum"), mean_sum=("mean", "sum"))
    )
    valid_h7 = wk_agg[wk_agg["mean_sum"] > 0].copy()
    excl_h7 = int(len(wk_agg) - len(valid_h7))
    r7 = (valid_h7["actual_sum"] / valid_h7["mean_sum"]).to_numpy(dtype=float)

    by_week = {}
    for w, grp in wk_agg.groupby("week"):
        vg = grp[grp["mean_sum"] > 0]
        rw = (vg["actual_sum"] / vg["mean_sum"]).to_numpy(dtype=float)
        by_week[str(int(w))] = {
            "q10": round(float(np.quantile(rw, 0.10)), 4) if len(rw) else 0.0,
            "q90": round(float(np.quantile(rw, 0.90)), 4) if len(rw) else 1.0,
            "n": int(len(rw)),
            "excluded_zero_mean": int(len(grp) - len(vg)),
        }

    # 28-day periods (SKU)
    m_agg = (
        d.groupby(["store_id", "item_id"], as_index=False)
        .agg(actual_sum=("qty_sold", "sum"), mean_sum=("mean", "sum"))
    )
    valid_h28 = m_agg[m_agg["mean_sum"] > 0].copy()
    excl_h28 = int(len(m_agg) - len(valid_h28))
    r28 = (valid_h28["actual_sum"] / valid_h28["mean_sum"]).to_numpy(dtype=float)

    return {
        "calibrated_on": calibrated_on,
        "h7": {
            "q10": round(float(np.quantile(r7, 0.10)), 4) if len(r7) else 0.0,
            "q90": round(float(np.quantile(r7, 0.90)), 4) if len(r7) else 1.0,
            "n": int(len(r7)),
            "excluded_zero_mean": excl_h7,
            "by_week": by_week,
        },
        "h28": {
            "q10": round(float(np.quantile(r28, 0.10)), 4) if len(r28) else 0.0,
            "q90": round(float(np.quantile(r28, 0.90)), 4) if len(r28) else 1.0,
            "n": int(len(r28)),
            "excluded_zero_mean": excl_h28,
        },
    }


def compute_metrics_from_last_test(dsn: str) -> dict:
    try:
        with psycopg.connect(_clean_dsn(dsn), row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT metrics FROM forecast_runs
                    WHERE model_name = 'lightgbm_global'
                      AND is_valid = TRUE
                      AND metrics IS NOT NULL
                    ORDER BY id DESC LIMIT 1
                    """
                )
                row = cur.fetchone()
                if row and row.get("metrics"):
                    m = dict(row["metrics"])
                    m.setdefault("metrics_source", DEFAULT_TEST_METRICS["metrics_source"])
                    m.setdefault("metrics_model_trained_until", DEFAULT_TEST_METRICS["metrics_model_trained_until"])
                    return m
    except Exception:
        pass
    return dict(DEFAULT_TEST_METRICS)


def save_to_db(
    dsn: str,
    forecasts: pd.DataFrame,
    model_name: str,
    model_version: str,
    trained_until: str,
    horizon: int,
    metrics: dict,
    params: dict,
    interval_calibration: dict = None,
) -> int:
    with get_db_connection(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO forecast_runs
                  (model_name, model_version, trained_until, horizon_days, metrics, params, interval_calibration)
                VALUES (%(mname)s, %(mver)s, %(t_until)s::date, %(horizon)s, %(metrics)s, %(params)s, %(cal)s)
                RETURNING id
                """,
                {
                    "mname": model_name,
                    "mver": model_version,
                    "t_until": trained_until,
                    "horizon": int(horizon),
                    "metrics": Jsonb(metrics),
                    "params": Jsonb(params),
                    "cal": Jsonb(interval_calibration) if interval_calibration is not None else None,
                },
            )
            run_id = cur.fetchone()[0]

            if not forecasts.empty:
                has_mean_col = "mean" in forecasts.columns
                forecast_rows = [
                    (
                        run_id,
                        int(r["product_id"]),
                        int(r["location_id"]),
                        str(r["forecast_date"]),
                        float(r["p10"]),
                        float(r["p50"]),
                        float(r["p90"]),
                        None if (not has_mean_col or pd.isna(r["mean"])) else float(r["mean"]),
                    )
                    for _, r in forecasts.iterrows()
                ]
                cur.executemany(
                    """
                    INSERT INTO demand_forecasts
                      (run_id, product_id, location_id, forecast_date, p10, p50, p90, mean)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (run_id, product_id, location_id, forecast_date) DO UPDATE
                    SET p10 = EXCLUDED.p10, p50 = EXCLUDED.p50, p90 = EXCLUDED.p90, mean = EXCLUDED.mean
                    """,
                    forecast_rows,
                )
        conn.commit()
    return run_id


def _resolve_train_until(dsn: str, train_until: str = None) -> str:
    if train_until:
        return train_until
    try:
        with psycopg.connect(_clean_dsn(dsn), row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT MAX(sale_date)::text AS max_d FROM demand_history")
                row = cur.fetchone()
                if row and row.get("max_d"):
                    return row["max_d"]
    except Exception:
        pass
    return "2016-05-22"


def main_production(args):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    dsn = _clean_dsn(args.dsn)
    train_until = _resolve_train_until(dsn, args.train_until)
    horizon = int(args.horizon)
    if args.min_history is None:
        try:
            with psycopg.connect(dsn, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT value FROM system_settings WHERE key = 'forecast.min_history_days_lgbm' LIMIT 1")
                    r_mh = cur.fetchone()
                    min_history = int(r_mh["value"]) if r_mh and r_mh.get("value") is not None else 90
        except Exception:
            min_history = 90
    else:
        min_history = int(args.min_history)

    # 1. Lấy danh sách SKU đủ điều kiện từ DB
    eligible, ineligible = get_eligible_skus(dsn, train_until, min_history)
    print(f"SKU đủ điều kiện: {len(eligible)}")
    print(f"SKU dùng fallback: {len(ineligible)}")

    # 2. Đọc dữ liệu lịch sử từ DB
    df, skipped = load_from_db(dsn, train_until, min_history)

    # 3 & 4. Xây đặc trưng và train 4 mô hình (p10, p50, p90, mean)
    forecasts = pd.DataFrame(
        columns=[
            "product_id",
            "location_id",
            "sku_code",
            "store_code",
            "forecast_date",
            "p10",
            "p50",
            "p90",
            "mean",
        ]
    )
    quantile_reorders = 0
    if not df.empty and eligible:
        df_feat, label_encoders = build_features(df, mode="train")
        models = train_quantile_models(
            df_feat,
            best_params=load_best_params(),
            tweedie_variance_power=DEFAULT_TWEEDIE_POWER,
        )
        save_models(models, label_encoders, suffix=f"full_{train_until}")

        # 5. Tạo khung ngày tương lai
        future_df = build_future_frame(
            eligible,
            train_until,
            horizon,
            dsn=dsn,
            label_encoders=label_encoders,
        )

        # 6. Dự báo đệ quy (một chuỗi chung dùng mean)
        forecasts = recursive_forecast(future_df, models, label_encoders, horizon)
        quantile_reorders = int(forecasts.attrs.get("quantile_reorders", 0))

    # 7 & 8. Lưu dự báo LightGBM vào DB, cập nhật series_state rồi tự chạy S4 cho chuỗi còn lại
    forecast_start = (pd.Timestamp(train_until) + pd.Timedelta(days=1)).date().isoformat()
    metrics = compute_metrics_from_last_test(dsn)
    run_id = save_to_db(
        dsn=dsn,
        forecasts=forecasts,
        model_name="lightgbm_global",
        model_version=f"v1.1-full-{train_until}",
        trained_until=train_until,
        horizon=horizon,
        metrics=metrics,
        params={
            "source": "db",
            "min_history": min_history,
            "tweedie_variance_power": DEFAULT_TWEEDIE_POWER,
            "recursive_feed": "mean",
            "quantile_reorders": quantile_reorders,
            "eligible_skus": len(eligible),
            "fallback_skus": [
                {
                    "sku_code": s["sku_code"],
                    "store_code": s["store_code"],
                    "history_days": s["history_days"],
                    "reason": s["reason"],
                }
                for s in ineligible
            ],
        },
        interval_calibration=DEFAULT_INTERVAL_CALIBRATION,
    )
    lgbm_overrides = {(int(e["product_id"]), int(e["location_id"])): "LGBM" for e in eligible}
    try:
        from backend.core.series_state import refresh_series_state

        with get_db_connection(dsn) as conn:
            refresh_series_state(conn, method_overrides=lgbm_overrides)
            conn.commit()
    except Exception as exc:
        print(f"  [WARN] Không cập nhật được series_state sau huấn luyện: {exc}")

    sup_rows = 0
    try:
        from ml.supplement_forecasts import run_supplement_forecasts

        sup_summary = run_supplement_forecasts(dsn=dsn, horizon=horizon, min_history=min_history)
        sup_rows = int(sup_summary.get("rows_inserted") or 0)
    except Exception as exc:
        print(f"  [WARN] Lỗi khi chạy dự báo bổ sung sau huấn luyện: {exc}")

    print(f"Đã lưu {len(forecasts) + sup_rows} dòng dự báo (run_id={run_id}, lgbm={len(forecasts)}, supplement={sup_rows})")
    print(f"Khoảng dự báo: {forecast_start} → {train_until} + {horizon} ngày")
    return run_id


def create_future_dataframe(
    full_history: pd.DataFrame, start_date: str = "2016-05-23", periods: int = 28
) -> pd.DataFrame:
    """
    Tạo khung dữ liệu tương lai cho 30 SKU M5 khi chạy với --source csv.
    """
    series_info = full_history[["item_id", "store_id", "cat_id", "dept_id"]].drop_duplicates()
    last_prices = (
        full_history.sort_values("date")
        .groupby(["store_id", "item_id"])["sell_price"]
        .last()
        .to_dict()
    )

    future_dates = pd.date_range(start_date, periods=periods, freq="D")
    rows = []
    for _, s in series_info.iterrows():
        p = last_prices.get((s["store_id"], s["item_id"]), 1.0)
        for d in future_dates:
            rows.append(
                {
                    "store_id": s["store_id"],
                    "item_id": s["item_id"],
                    "cat_id": s["cat_id"],
                    "dept_id": s["dept_id"],
                    "date": d,
                    "sales": np.nan,
                    "sell_price": p,
                    "price_change_7d": 0.0,
                    "dayofweek": d.dayofweek,
                    "is_weekend": int(d.dayofweek in [5, 6]),
                    "month": d.month,
                    "day": d.day,
                    "is_event": 0,
                    "snap": 0,
                }
            )
    future_df = pd.DataFrame(rows)
    for col in CATEGORICAL_FEATURES:
        future_df[col] = pd.Categorical(future_df[col], categories=full_history[col].cat.categories)
    return future_df


def train_or_load_full_models(full_history: pd.DataFrame, params: dict):
    model_dir = get_model_dir()
    os.makedirs(model_dir, exist_ok=True)
    p50_path = os.path.join(model_dir, "lgbm_full_p50.txt")
    p10_path = os.path.join(model_dir, "lgbm_full_p10.txt")
    p90_path = os.path.join(model_dir, "lgbm_full_p90.txt")

    train_clean = full_history.dropna(subset=["lag_28"]).copy()
    X_train = train_clean[ALL_FEATURES]
    y_train = train_clean[TARGET_COL]

    if not (os.path.exists(p50_path) and os.path.exists(p10_path) and os.path.exists(p90_path)):
        m50 = lgb.LGBMRegressor(**params, random_state=42, verbosity=-1, n_jobs=-1)
        m50.fit(X_train, y_train)

        q_params = copy.deepcopy(params)
        q_params["objective"] = "quantile"

        m10 = lgb.LGBMRegressor(**q_params, alpha=0.10, random_state=42, verbosity=-1, n_jobs=-1)
        m10.fit(X_train, y_train)

        m90 = lgb.LGBMRegressor(**q_params, alpha=0.90, random_state=42, verbosity=-1, n_jobs=-1)
        m90.fit(X_train, y_train)

        m50.booster_.save_model(p50_path)
        m10.booster_.save_model(p10_path)
        m90.booster_.save_model(p90_path)
    else:
        b50 = lgb.Booster(model_file=p50_path)
        b10 = lgb.Booster(model_file=p10_path)
        b90 = lgb.Booster(model_file=p90_path)

        m50 = lgb.LGBMRegressor()
        m50._Booster = b50
        m50.fitted_ = True

        m10 = lgb.LGBMRegressor()
        m10._Booster = b10
        m10.fitted_ = True

        m90 = lgb.LGBMRegressor()
        m90._Booster = b90
        m90.fitted_ = True

    return m50, m10, m90


def _csv_recursive_forecast_shared(models_dict: dict, train_df: pd.DataFrame, val_df: pd.DataFrame) -> pd.DataFrame:
    """Dự báo đệ quy trên MỘT chuỗi chung cho chế độ CSV để tránh phình khoảng P10–P90."""
    tail_train = train_df.groupby(["store_id", "item_id"]).tail(60).copy()
    combined = pd.concat([tail_train, val_df], ignore_index=True)
    combined["sales"] = combined["sales"].astype(float)
    combined = combined.sort_values(["store_id", "item_id", "date"]).reset_index(drop=True)
    for col in ("p10", "p50", "p90"):
        combined[col] = np.nan

    val_dates = sorted(val_df["date"].unique())
    for step_date in val_dates:
        grouped = combined.groupby(["store_id", "item_id"])
        combined["lag_7"] = grouped["sales"].shift(7)
        combined["lag_14"] = grouped["sales"].shift(14)
        combined["lag_28"] = grouped["sales"].shift(28)
        sales_shifted = grouped["sales"].shift(1)
        combined["rolling_mean_7"] = sales_shifted.groupby([combined["store_id"], combined["item_id"]]).transform(
            lambda x: x.rolling(7, min_periods=1).mean()
        )
        combined["rolling_mean_28"] = sales_shifted.groupby([combined["store_id"], combined["item_id"]]).transform(
            lambda x: x.rolling(28, min_periods=1).mean()
        )
        combined["rolling_std_7"] = sales_shifted.groupby([combined["store_id"], combined["item_id"]]).transform(
            lambda x: x.rolling(7, min_periods=1).std().fillna(0.0)
        )
        combined["rolling_std_28"] = sales_shifted.groupby([combined["store_id"], combined["item_id"]]).transform(
            lambda x: x.rolling(28, min_periods=1).std().fillna(0.0)
        )
        mask = combined["date"] == step_date
        X_step = combined.loc[mask, ALL_FEATURES]
        p50 = np.clip(models_dict["p50"].predict(X_step), 0.0, None).round(2)
        p10 = np.clip(models_dict["p10"].predict(X_step), 0.0, None).round(2)
        p90 = np.clip(models_dict["p90"].predict(X_step), 0.0, None).round(2)
        ordered = np.sort(np.vstack([p10, p50, p90]), axis=0)
        p10, p50, p90 = ordered[0], ordered[1], ordered[2]
        combined.loc[mask, "sales"] = p50
        combined.loc[mask, "p10"] = p10
        combined.loc[mask, "p50"] = p50
        combined.loc[mask, "p90"] = p90

    return combined[combined["date"].isin(val_dates)][["store_id", "item_id", "cat_id", "date", "p10", "p50", "p90"]].copy()


def save_future_forecasts(
    dsn: str = None,
    save_baseline: bool = True,
    train_until: str = "2016-05-22",
    horizon: int = 28,
    clean_dir: str = "./output",
):
    """
    Chế độ --source csv (backward compatible): đọc sales_clean_long.csv và lưu dự báo vào DB.
    """
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    train_until = train_until or "2016-05-22"
    start_date = str((pd.to_datetime(train_until) + pd.Timedelta(days=1)).date())

    csv_file = os.path.join(clean_dir, "sales_clean_long.csv") if os.path.isdir(clean_dir) else clean_dir
    raw = load_raw_data("csv", csv_path=csv_file)
    feat = create_features(raw)
    full_history = feat[feat["date"] <= train_until].copy()

    params_json = load_best_params()
    m50, m10, m90 = train_or_load_full_models(full_history, params_json)

    future_df = create_future_dataframe(full_history, start_date=start_date, periods=horizon)
    pred_df = _csv_recursive_forecast_shared({"p10": m10, "p50": m50, "p90": m90}, full_history, future_df)

    with get_db_connection(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT sku_code, id FROM products;")
            prod_map = dict(cur.fetchall())
            cur.execute("SELECT code, id FROM locations;")
            loc_map = dict(cur.fetchall())

            cur.execute(
                """
                INSERT INTO forecast_runs (model_name, model_version, trained_until, horizon_days, metrics, params)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id;
                """,
                (
                    "lightgbm_global",
                    "v1.0-full",
                    train_until,
                    horizon,
                    Jsonb(DEFAULT_TEST_METRICS),
                    Jsonb(params_json),
                ),
            )
            run_id = cur.fetchone()[0]

            forecast_rows = []
            for _, r in pred_df.iterrows():
                p_id = prod_map[r["item_id"]]
                l_id = loc_map[r["store_id"]]
                f_date = str(pd.to_datetime(r["date"]).date())
                forecast_rows.append(
                    (
                        run_id,
                        p_id,
                        l_id,
                        f_date,
                        float(r["p10"]),
                        float(r["p50"]),
                        float(r["p90"]),
                    )
                )

            cur.executemany(
                """
                INSERT INTO demand_forecasts (run_id, product_id, location_id, forecast_date, p10, p50, p90)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id, product_id, location_id, forecast_date) DO UPDATE
                SET p10 = EXCLUDED.p10, p50 = EXCLUDED.p50, p90 = EXCLUDED.p90;
                """,
                forecast_rows,
            )
        conn.commit()
    print(f"Đã lưu {len(forecast_rows)} dòng dự báo từ CSV (run_id={run_id})")
    return run_id


def save_run_and_forecasts(dsn: str = None, save_baseline: bool = True):
    """
    Chế độ validation cũ: lưu kết quả dự báo trên tập Validation (2016-03-28 đến 2016-04-24).
    """
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    raw = load_raw_data("csv")
    feat = create_features(raw)
    train_df, val_df, _ = get_splits(feat)

    model_dir = get_model_dir()
    p50_path = os.path.join(model_dir, "lgbm_p50.txt")
    p10_path = os.path.join(model_dir, "lgbm_p10.txt")
    p90_path = os.path.join(model_dir, "lgbm_p90.txt")

    b50 = lgb.Booster(model_file=p50_path)
    b10 = lgb.Booster(model_file=p10_path)
    b90 = lgb.Booster(model_file=p90_path)

    m50 = lgb.LGBMRegressor()
    m50._Booster = b50
    m50.fitted_ = True

    m10 = lgb.LGBMRegressor()
    m10._Booster = b10
    m10.fitted_ = True

    m90 = lgb.LGBMRegressor()
    m90._Booster = b90
    m90.fitted_ = True

    pred_df = _csv_recursive_forecast_shared({"p10": m10, "p50": m50, "p90": m90}, train_df, val_df)

    lgbm_row, _ = evaluate_lgbm(m50, train_df, val_df, "Validation")
    metrics_json = {
        "wape_overall": lgbm_row["WAPE Toàn cục"],
        "rmsse_overall": lgbm_row["RMSSE TB"],
        "mae_overall": lgbm_row["MAE"],
        "bias_overall": lgbm_row["Bias (y - ŷ)"],
    }
    params_json = load_best_params()

    with get_db_connection(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT sku_code, id FROM products;")
            prod_map = dict(cur.fetchall())
            cur.execute("SELECT code, id FROM locations;")
            loc_map = dict(cur.fetchall())

            cur.execute(
                """
                INSERT INTO forecast_runs (model_name, model_version, trained_until, horizon_days, metrics, params)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id;
                """,
                ("lightgbm_global", "v1.0-poc", "2016-03-27", 28, Jsonb(metrics_json), Jsonb(params_json)),
            )
            run_id = cur.fetchone()[0]

            forecast_rows = [
                (
                    run_id,
                    prod_map[r["item_id"]],
                    loc_map[r["store_id"]],
                    str(pd.to_datetime(r["date"]).date()),
                    float(r["p10"]),
                    float(r["p50"]),
                    float(r["p90"]),
                )
                for _, r in pred_df.iterrows()
            ]
            cur.executemany(
                """
                INSERT INTO demand_forecasts (run_id, product_id, location_id, forecast_date, p10, p50, p90)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id, product_id, location_id, forecast_date) DO UPDATE
                SET p10 = EXCLUDED.p10, p50 = EXCLUDED.p50, p90 = EXCLUDED.p90;
                """,
                forecast_rows,
            )
        conn.commit()
    return run_id


def main_csv(args):
    if args.mode in ("eval", "val"):
        return save_run_and_forecasts(dsn=args.dsn, save_baseline=args.save_baseline)
    return save_future_forecasts(
        dsn=args.dsn,
        save_baseline=args.save_baseline,
        train_until=args.train_until or "2016-05-22",
        horizon=args.horizon,
        clean_dir=args.clean_dir,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Lưu dự báo nhu cầu vào PostgreSQL")
    parser.add_argument("--dsn", default=None, help="Chuỗi kết nối PostgreSQL")
    parser.add_argument(
        "--mode",
        choices=["production", "supplement", "eval", "future", "val"],
        default="production",
        help="Chế độ chạy: production | supplement | eval (tương thích ngược: future | val)",
    )
    parser.add_argument(
        "--source",
        choices=["db", "csv"],
        default="db",
        help="Nguồn dữ liệu: db | csv (mặc định: db)",
    )
    parser.add_argument("--train-until", default=None, help="Ngày huấn luyện cuối YYYY-MM-DD")
    parser.add_argument("--horizon", type=int, default=28, help="Số ngày dự báo (mặc định: 28)")
    parser.add_argument(
        "--min-history",
        type=int,
        default=None,
        help="Số ngày lịch sử tối thiểu để huấn luyện SKU (mặc định đọc từ system_settings, fallback 90)",
    )
    parser.add_argument("--clean-dir", default="./output", help="Thư mục CSV khi source=csv")
    parser.add_argument("--save-baseline", action="store_true", default=True)
    parser.add_argument("--no-baseline", dest="save_baseline", action="store_false")
    args = parser.parse_args()

    if args.mode == "supplement":
        from ml.supplement_forecasts import run_supplement_forecasts

        summary = run_supplement_forecasts(dsn=args.dsn, horizon=args.horizon, min_history=args.min_history)
        print(json.dumps(summary, ensure_ascii=False))
    elif args.source == "csv":
        main_csv(args)
    else:
        main_production(args)
