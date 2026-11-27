"""
Đánh giá mô hình dự báo offline trên kỳ kiểm định / kỳ chấm (không ghi vào DB).

Hỗ trợ:
  --from-run <id>         Đọc dự báo đã lưu từ DB (để đối chiếu chuẩn #13).
  --trained-until <date>  Huấn luyện trong bộ nhớ đến <date> và dự báo 28 ngày tiếp theo.
  --actuals <csv>         CSV số bán thật (item_id,store_id,date,qty_sold). Nếu bỏ trống, đọc từ DB.
  --out <dir>             Thư mục xuất ket_qua_<trained_until>.json và .md.
  --tweedie-power <float> Ghi đè tweedie_variance_power khi thử nghiệm trên kỳ kiểm định.
"""

import argparse
import json
import os
import sys

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import numpy as np
import pandas as pd
import psycopg
from psycopg.rows import dict_row

from ml.data_loader import _clean_dsn, get_eligible_skus, load_from_db
from ml.features import build_features
from ml.save_forecasts import (
    DEFAULT_INTERVAL_CALIBRATION,
    DEFAULT_TWEEDIE_POWER,
    build_future_frame,
    compute_interval_calibration,
    load_best_params,
    recursive_forecast,
    train_quantile_models,
)


def _wape(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    denom = float(np.sum(np.abs(y_true)))
    return float(np.sum(np.abs(y_true - y_pred)) / denom) if denom > 0 else 0.0


def _mae(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    return float(np.mean(np.abs(y_true - y_pred))) if len(y_true) else 0.0


def _rmse(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    return float(np.sqrt(np.mean((y_true - y_pred) ** 2))) if len(y_true) else 0.0


def _pinball(y_true: np.ndarray, y_pred: np.ndarray, q: float) -> float:
    diff = y_true - y_pred
    return float(np.mean(np.maximum(q * diff, (q - 1.0) * diff))) if len(y_true) else 0.0


def load_actuals(dsn: str, start_date: str, end_date: str, actuals_csv: str = None) -> pd.DataFrame:
    """Đọc số bán thật từ CSV (nếu cung cấp) hoặc từ demand_history trong DB."""
    with psycopg.connect(_clean_dsn(dsn), row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT sku_code AS item_id, category FROM products")
            cat_map = {r["item_id"]: r["category"] for r in cur.fetchall()}

    if actuals_csv:
        df = pd.read_csv(actuals_csv)
        df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
        df["qty_sold"] = df["qty_sold"].astype(float)
        df["category"] = df["item_id"].map(cat_map).fillna("UNKNOWN")
        return df[["item_id", "store_id", "date", "qty_sold", "category"]]

    sql = """
        SELECT p.sku_code AS item_id, l.code AS store_id,
               dh.sale_date::text AS date, dh.qty_sold::float AS qty_sold,
               p.category
        FROM demand_history dh
        JOIN products p ON p.id = dh.product_id
        JOIN locations l ON l.id = dh.location_id
        WHERE dh.sale_date BETWEEN %(s)s::date AND %(e)s::date
        ORDER BY l.code, p.sku_code, dh.sale_date
    """
    with psycopg.connect(_clean_dsn(dsn), row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, {"s": start_date, "e": end_date})
            rows = cur.fetchall()
    return pd.DataFrame(rows)


def compute_baselines_from_db(dsn: str, trained_until: str, horizon: int = 28) -> pd.DataFrame:
    """
    Tính 2 mô hình đối chứng hoàn toàn từ demand_history <= trained_until trong DB:
      - Lặp lại tuần (seasonal_naive_7): lặp lại 7 ngày cuối [trained_until-6 .. trained_until].
      - TB 28 ngày (ma_28): trung bình 28 ngày cuối [trained_until-27 .. trained_until].
    """
    sql = """
        SELECT p.sku_code AS item_id, l.code AS store_id,
               dh.sale_date, dh.qty_sold::float AS qty_sold
        FROM demand_history dh
        JOIN products p ON p.id = dh.product_id
        JOIN locations l ON l.id = dh.location_id
        WHERE dh.sale_date <= %(t)s::date
          AND dh.sale_date >= (%(t)s::date - INTERVAL '27 days')
        ORDER BY l.code, p.sku_code, dh.sale_date
    """
    with psycopg.connect(_clean_dsn(dsn), row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, {"t": trained_until})
            rows = cur.fetchall()

    hist = pd.DataFrame(rows)
    hist["sale_date"] = pd.to_datetime(hist["sale_date"])
    t_end = pd.Timestamp(trained_until)
    future_dates = pd.date_range(t_end + pd.Timedelta(days=1), periods=horizon, freq="D")

    records = []
    for (store_id, item_id), grp in hist.groupby(["store_id", "item_id"]):
        ma28 = float(grp["qty_sold"].mean())
        last7 = grp[grp["sale_date"] >= t_end - pd.Timedelta(days=6)]
        dow_map = dict(zip(last7["sale_date"].dt.dayofweek, last7["qty_sold"]))
        for d in future_dates:
            records.append(
                {
                    "item_id": item_id,
                    "store_id": store_id,
                    "date": d.strftime("%Y-%m-%d"),
                    "seasonal_naive_7": float(dow_map.get(d.dayofweek, ma28)),
                    "ma_28": ma28,
                }
            )
    return pd.DataFrame(records)


def load_forecasts_from_run(dsn: str, run_id: int) -> tuple[pd.DataFrame, str, dict | None]:
    with psycopg.connect(_clean_dsn(dsn), row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trained_until::text AS trained_until, interval_calibration FROM forecast_runs WHERE id = %(rid)s"
                if _has_column(cur, "forecast_runs", "interval_calibration")
                else "SELECT trained_until::text AS trained_until, NULL AS interval_calibration FROM forecast_runs WHERE id = %(rid)s",
                {"rid": run_id},
            )
            run_row = cur.fetchone()
            if not run_row:
                raise ValueError(f"Không tìm thấy forecast_run id={run_id}")
            has_mean_col = _has_column(cur, "demand_forecasts", "mean")
            mean_sel = "df.mean::float AS mean" if has_mean_col else "NULL::float AS mean"
            cur.execute(
                f"""
                SELECT p.sku_code AS item_id, l.code AS store_id,
                       df.forecast_date::text AS date,
                       df.p10::float AS p10, df.p50::float AS p50, df.p90::float AS p90,
                       {mean_sel}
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


def _has_column(cur, table: str, column: str) -> bool:
    cur.execute(
        """
        SELECT 1 FROM information_schema.columns
        WHERE table_name = %(t)s AND column_name = %(c)s
        LIMIT 1
        """,
        {"t": table, "c": column},
    )
    return cur.fetchone() is not None


def run_in_memory_forecast(
    dsn: str,
    trained_until: str,
    horizon: int = 28,
    min_history: int = 90,
    tweedie_power: float = None,
) -> tuple[pd.DataFrame, dict]:
    """Huấn luyện và dự báo đệ quy hoàn toàn trong bộ nhớ (không ghi DB, không ghi file model)."""
    eligible, _ = get_eligible_skus(dsn, trained_until, min_history)
    df, _ = load_from_db(dsn, trained_until, min_history)
    df_feat, label_encoders = build_features(df, mode="train")
    models = train_quantile_models(
        df_feat,
        best_params=load_best_params(),
        tweedie_variance_power=tweedie_power,
    )
    future_df = build_future_frame(eligible, trained_until, horizon, dsn=dsn, label_encoders=label_encoders)
    preds = recursive_forecast(future_df, models, label_encoders, horizon=horizon)
    meta = {
        "quantile_reorders": int(preds.attrs.get("quantile_reorders", 0)),
        "recursive_feed": preds.attrs.get("recursive_feed", "p50"),
        "tweedie_variance_power": DEFAULT_TWEEDIE_POWER if tweedie_power is None else float(tweedie_power),
    }
    preds = preds.rename(
        columns={"sku_code": "item_id", "store_code": "store_id", "forecast_date": "date"}
    )
    return preds[["item_id", "store_id", "date", "p10", "p50", "p90", "mean"]], meta


def evaluate_predictions(
    df_pred: pd.DataFrame,
    df_actual: pd.DataFrame,
    df_base: pd.DataFrame,
    trained_until: str,
    calibration: dict | None = None,
    meta: dict | None = None,
) -> dict:
    df = (
        df_actual.merge(df_pred, on=["item_id", "store_id", "date"], how="inner")
        .merge(df_base, on=["item_id", "store_id", "date"], how="left")
    )
    df["date_dt"] = pd.to_datetime(df["date"])
    df = df.sort_values(["store_id", "item_id", "date_dt"]).reset_index(drop=True)
    min_d = df["date_dt"].min()
    df["week"] = ((df["date_dt"] - min_d).dt.days // 7) + 1

    has_mean = "mean" in df.columns and df["mean"].notna().all()
    y = df["qty_sold"].to_numpy(dtype=float)
    total_actual = float(np.sum(y))

    model_cols = ["p50", "seasonal_naive_7", "ma_28"]
    if has_mean:
        model_cols = ["mean"] + model_cols

    daily_metrics = {}
    weekly_7d_wape = {}

    wk_grp = df.groupby(["store_id", "item_id", "week"], as_index=False)
    wk_actual = wk_grp["qty_sold"].sum()["qty_sold"].to_numpy(dtype=float)

    for col in model_cols:
        yhat = df[col].to_numpy(dtype=float)
        tot_pred = float(np.sum(yhat))
        bias_abs = tot_pred - total_actual
        bias_pct = (bias_abs / total_actual) if total_actual > 0 else 0.0
        daily_metrics[col] = {
            "wape": round(_wape(y, yhat), 4),
            "mae": round(_mae(y, yhat), 4),
            "rmse": round(_rmse(y, yhat), 4),
            "total_pred": round(tot_pred, 2),
            "total_actual": round(total_actual, 2),
            "bias_units": round(bias_abs, 2),
            "bias_pct": round(bias_pct, 4),
        }
        wk_pred = wk_grp[col].sum()[col].to_numpy(dtype=float)
        weekly_7d_wape[col] = round(_wape(wk_actual, wk_pred), 4)

    p10 = df["p10"].to_numpy(dtype=float)
    p50 = df["p50"].to_numpy(dtype=float)
    p90 = df["p90"].to_numpy(dtype=float)

    cov_daily = float(np.mean((y >= p10) & (y <= p90)))
    lt_p10 = float(np.mean(y < p10))
    le_p10 = float(np.mean(y <= p10))
    lt_p90 = float(np.mean(y < p90))
    le_p90 = float(np.mean(y <= p90))
    gt_p90 = float(np.mean(y > p90))
    ge_p90 = float(np.mean(y >= p90))
    p10_zero = float(np.mean(p10 == 0))

    quantile_metrics = {
        "coverage_p10_p90": round(cov_daily, 4),
        "rate_actual_lt_p10": round(lt_p10, 4),
        "rate_actual_le_p10": round(le_p10, 4),
        "rate_actual_lt_p90": round(lt_p90, 4),
        "rate_actual_le_p90": round(le_p90, 4),
        "rate_actual_gt_p90": round(gt_p90, 4),
        "rate_actual_ge_p90": round(ge_p90, 4),
        "rate_p10_zero": round(p10_zero, 4),
        "avg_width_p10_p90": round(float(np.mean(p90 - p10)), 4),
        "pinball_p10": round(_pinball(y, p10, 0.10), 4),
        "pinball_p50": round(_pinball(y, p50, 0.50), 4),
        "pinball_p90": round(_pinball(y, p90, 0.90), 4),
    }

    # 7-day & 28-day calibrated total interval coverage
    cal = calibration or DEFAULT_INTERVAL_CALIBRATION
    eval_period_str = f"{df['date'].min()}..{df['date'].max()}"
    is_in_sample = bool(cal and cal.get("calibrated_on") == eval_period_str)

    total_7d_interval = None
    total_28d_interval = None
    if has_mean and cal and "h7" in cal:
        wk_df = df.groupby(["store_id", "item_id", "week"], as_index=False).agg(
            actual_sum=("qty_sold", "sum"),
            mean_sum=("mean", "sum"),
        )
        h7 = cal["h7"]
        use_by_week = bool(h7.get("use_by_week", False)) and isinstance(h7.get("by_week"), dict)
        lows, highs = [], []
        for _, r in wk_df.iterrows():
            w_key = str(int(r["week"]))
            if use_by_week and w_key in h7["by_week"]:
                q10_r, q90_r = h7["by_week"][w_key]["q10"], h7["by_week"][w_key]["q90"]
            else:
                q10_r, q90_r = h7["q10"], h7["q90"]
            lows.append(q10_r * float(r["mean_sum"]))
            highs.append(q90_r * float(r["mean_sum"]))
        wk_df["total_low"] = lows
        wk_df["total_high"] = highs
        in_int = (wk_df["actual_sum"] >= wk_df["total_low"]) & (wk_df["actual_sum"] <= wk_df["total_high"])
        below_7 = int((wk_df["actual_sum"] < wk_df["total_low"]).sum())
        above_7 = int((wk_df["actual_sum"] > wk_df["total_high"]).sum())
        total_7d_interval = {
            "pairs": int(len(wk_df)),
            "covered": int(in_int.sum()),
            "below": below_7,
            "above": above_7,
            "coverage": round(float(in_int.mean()), 4),
            "avg_width": round(float((wk_df["total_high"] - wk_df["total_low"]).mean()), 2),
            "use_by_week": use_by_week,
            "in_sample": is_in_sample,
        }

    if has_mean and cal and "h28" in cal:
        m_df = df.groupby(["store_id", "item_id"], as_index=False).agg(
            actual_sum=("qty_sold", "sum"),
            mean_sum=("mean", "sum"),
        )
        q10_28 = float(cal["h28"]["q10"])
        q90_28 = float(cal["h28"]["q90"])
        m_df["total_low"] = q10_28 * m_df["mean_sum"]
        m_df["total_high"] = q90_28 * m_df["mean_sum"]
        in_28 = (m_df["actual_sum"] >= m_df["total_low"]) & (m_df["actual_sum"] <= m_df["total_high"])
        below_28 = int((m_df["actual_sum"] < m_df["total_low"]).sum())
        above_28 = int((m_df["actual_sum"] > m_df["total_high"]).sum())
        total_28d_interval = {
            "pairs": int(len(m_df)),
            "covered": int(in_28.sum()),
            "below": below_28,
            "above": above_28,
            "coverage": round(float(in_28.mean()), 4),
            "avg_width": round(float((m_df["total_high"] - m_df["total_low"]).mean()), 2),
            "in_sample": is_in_sample,
        }

    # Weekly breakdown (weeks 1..4)
    by_week = []
    for w in sorted(df["week"].unique()):
        sub = df[df["week"] == w]
        yw = sub["qty_sold"].to_numpy(dtype=float)
        p10w = sub["p10"].to_numpy(dtype=float)
        p50w = sub["p50"].to_numpy(dtype=float)
        p90w = sub["p90"].to_numpy(dtype=float)
        row = {
            "week": int(w),
            "wape_p50": round(_wape(yw, p50w), 4),
            "wape_mean": round(_wape(yw, sub["mean"].to_numpy(dtype=float)), 4) if has_mean else None,
            "coverage_p10_p90": round(float(np.mean((yw >= p10w) & (yw <= p90w))), 4),
            "avg_width_p10_p90": round(float(np.mean(p90w - p10w)), 4),
            "total_p50": round(float(np.sum(p50w)), 2),
            "total_mean": round(float(sub["mean"].sum()), 2) if has_mean else None,
            "total_actual": round(float(np.sum(yw)), 2),
        }
        by_week.append(row)

    w1_width = by_week[0]["avg_width_p10_p90"] if by_week else 0.0
    w4_width = by_week[-1]["avg_width_p10_p90"] if by_week else 0.0
    width_ratio_w4_w1 = round(w4_width / w1_width, 4) if w1_width > 0 else None

    # Category breakdown
    by_category = {}
    for cat, sub in df.groupby("category"):
        yc = sub["qty_sold"].to_numpy(dtype=float)
        p50c = sub["p50"].to_numpy(dtype=float)
        p10c = sub["p10"].to_numpy(dtype=float)
        p90c = sub["p90"].to_numpy(dtype=float)
        wk_c = sub.groupby(["store_id", "item_id", "week"], as_index=False)
        wk_yc = wk_c["qty_sold"].sum()["qty_sold"].to_numpy(dtype=float)
        entry = {
            "rows": int(len(sub)),
            "wape_daily_p50": round(_wape(yc, p50c), 4),
            "wape_7d_p50": round(_wape(wk_yc, wk_c["p50"].sum()["p50"].to_numpy(dtype=float)), 4),
            "bias_pct_p50": round((float(np.sum(p50c)) - float(np.sum(yc))) / float(np.sum(yc)), 4) if np.sum(yc) > 0 else 0.0,
            "coverage_p10_p90": round(float(np.mean((yc >= p10c) & (yc <= p90c))), 4),
        }
        if has_mean:
            mc = sub["mean"].to_numpy(dtype=float)
            entry["wape_daily_mean"] = round(_wape(yc, mc), 4)
            entry["wape_7d_mean"] = round(_wape(wk_yc, wk_c["mean"].sum()["mean"].to_numpy(dtype=float)), 4)
            entry["bias_pct_mean"] = round((float(np.sum(mc)) - float(np.sum(yc))) / float(np.sum(yc)), 4) if np.sum(yc) > 0 else 0.0
        by_category[str(cat)] = entry

    return {
        "trained_until": trained_until,
        "eval_start": str(df["date"].min()),
        "eval_end": str(df["date"].max()),
        "rows": int(len(df)),
        "meta": meta or {},
        "daily_metrics": daily_metrics,
        "weekly_7d_wape": weekly_7d_wape,
        "quantile_metrics": quantile_metrics,
        "width_ratio_w4_w1": width_ratio_w4_w1,
        "total_7d_interval": total_7d_interval,
        "total_28d_interval": total_28d_interval,
        "by_week": by_week,
        "by_category": by_category,
    }


def render_markdown(res: dict) -> str:
    lines = [
        f"# Kết quả đánh giá holdout (`trained_until` = {res['trained_until']})",
        "",
        f"- Kỳ đánh giá: **{res['eval_start']} → {res['eval_end']}** ({res['rows']} điểm)",
    ]
    if res.get("meta"):
        lines.append(f"- Metadata: `{json.dumps(res['meta'], ensure_ascii=False)}`")
    lines += [
        "",
        "## 1. Chỉ số tổng quan (theo ngày & tổng 7 ngày theo SKU)",
        "",
        "| Mô hình | WAPE ngày | MAE | RMSE | WAPE tổng 7d | Tổng dự báo | Thực tế | Độ lệch (%) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, m in res["daily_metrics"].items():
        w7 = res["weekly_7d_wape"].get(name, 0.0)
        lines.append(
            f"| {name} | {m['wape']:.4f} | {m['mae']:.4f} | {m['rmse']:.4f} | {w7:.4f} "
            f"| {m['total_pred']:.1f} | {m['total_actual']:.1f} | {m['bias_pct']*100:+.2f}% |"
        )

    qm = res["quantile_metrics"]
    lines += [
        "",
        "## 2. Khoảng phân vị P10–P90 theo ngày & khoảng tổng 7 ngày",
        "",
        f"- Độ phủ P10–P90 theo ngày: **{qm['coverage_p10_p90']*100:.2f}%**",
        f"- Tỉ lệ số thật < P10: **{qm['rate_actual_lt_p10']*100:.2f}%** | ≤ P10: **{qm['rate_actual_le_p10']*100:.2f}%** (tỉ lệ P10 = 0: {qm['rate_p10_zero']*100:.2f}%)",
        f"- Tỉ lệ số thật < P90: **{qm['rate_actual_lt_p90']*100:.2f}%** (≤ P90: {qm['rate_actual_le_p90']*100:.2f}%) | > P90: **{qm['rate_actual_gt_p90']*100:.2f}%** | ≥ P90: **{qm['rate_actual_ge_p90']*100:.2f}%**",
        f"- Độ rộng P10–P90 trung bình: **{qm['avg_width_p10_p90']:.2f}** (Tuần 4 ÷ Tuần 1 = **{res['width_ratio_w4_w1']}**)",
        f"- Pinball loss: P10 = **{qm['pinball_p10']:.4f}**, P50 = **{qm['pinball_p50']:.4f}**, P90 = **{qm['pinball_p90']:.4f}**",
    ]
    if res.get("total_7d_interval"):
        ti = res["total_7d_interval"]
        tag = " (`in_sample: true`)" if ti.get("in_sample") else " (`in_sample: false`)"
        lines.append(
            f"- Độ phủ khoảng tổng 7 ngày `[total_low, total_high]`: **{ti['coverage']*100:.2f}%** "
            f"({ti['covered']}/{ti['pairs']} cặp; dưới: {ti['below']}, trên: {ti['above']}; độ rộng TB {ti['avg_width']:.2f}){tag}"
        )
    if res.get("total_28d_interval"):
        t28 = res["total_28d_interval"]
        tag = " (`in_sample: true`)" if t28.get("in_sample") else " (`in_sample: false`)"
        lines.append(
            f"- Độ phủ khoảng tổng 28 ngày `[total_low, total_high]`: **{t28['coverage']*100:.2f}%** "
            f"({t28['covered']}/{t28['pairs']} SKU; dưới: {t28['below']}, trên: {t28['above']}; độ rộng TB {t28['avg_width']:.2f}){tag}"
        )

    lines += [
        "",
        "## 3. Theo tuần dự báo (1–4)",
        "",
        "| Tuần | WAPE P50 | WAPE mean | Độ phủ P10–P90 | Độ rộng TB | Tổng P50 | Tổng mean | Thực tế |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for w in res["by_week"]:
        wm = f"{w['wape_mean']:.4f}" if w["wape_mean"] is not None else "—"
        tm = f"{w['total_mean']:.1f}" if w["total_mean"] is not None else "—"
        lines.append(
            f"| {w['week']} | {w['wape_p50']:.4f} | {wm} | {w['coverage_p10_p90']*100:.1f}% "
            f"| {w['avg_width_p10_p90']:.2f} | {w['total_p50']:.1f} | {tm} | {w['total_actual']:.1f} |"
        )

    lines += [
        "",
        "## 4. Theo nhóm hàng",
        "",
        "| Nhóm hàng | WAPE ngày (P50) | WAPE 7d (P50) | WAPE ngày (mean) | WAPE 7d (mean) | Bias mean | Độ phủ P10–P90 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for cat, c in sorted(res["by_category"].items()):
        wdm = f"{c['wape_daily_mean']:.4f}" if "wape_daily_mean" in c else "—"
        w7m = f"{c['wape_7d_mean']:.4f}" if "wape_7d_mean" in c else "—"
        bm = f"{c['bias_pct_mean']*100:+.2f}%" if "bias_pct_mean" in c else "—"
        lines.append(
            f"| {cat} | {c['wape_daily_p50']:.4f} | {c['wape_7d_p50']:.4f} | {wdm} | {w7m} | {bm} | {c['coverage_p10_p90']*100:.1f}% |"
        )
    lines.append("")
    return "\n".join(lines)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Chấm offline mô hình dự báo (không ghi DB)")
    parser.add_argument("--dsn", default=None, help="Chuỗi kết nối PostgreSQL")
    parser.add_argument("--trained-until", default=None, help="YYYY-MM-DD (2016-04-24 hoặc 2016-05-22)")
    parser.add_argument("--from-run", type=int, default=None, help="Đọc dự báo đã lưu từ DB theo run_id")
    parser.add_argument("--actuals", default=None, help="Đường dẫn CSV số bán thật (nếu bỏ trống sẽ đọc từ DB)")
    parser.add_argument("--out", default=None, help="Thư mục xuất ket_qua_<trained_until>.json/.md")
    parser.add_argument("--horizon", type=int, default=28)
    parser.add_argument("--min-history", type=int, default=90)
    parser.add_argument("--tweedie-power", type=float, default=None)
    parser.add_argument("--compute-calibration", action="store_true", help="Tính và in hệ số hiệu chỉnh khoảng (mục D)")
    args = parser.parse_args()

    dsn = _clean_dsn(args.dsn)

    if args.from_run is not None:
        df_pred, trained_until, cal = load_forecasts_from_run(dsn, args.from_run)
        meta = {"source": f"db_run_{args.from_run}"}
    else:
        if not args.trained_until:
            raise SystemExit("Cần truyền --trained-until hoặc --from-run")
        trained_until = args.trained_until
        df_pred, meta = run_in_memory_forecast(
            dsn=dsn,
            trained_until=trained_until,
            horizon=args.horizon,
            min_history=args.min_history,
            tweedie_power=args.tweedie_power,
        )
        cal = DEFAULT_INTERVAL_CALIBRATION

    t_start = (pd.Timestamp(trained_until) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    t_end = (pd.Timestamp(trained_until) + pd.Timedelta(days=args.horizon)).strftime("%Y-%m-%d")

    df_actual = load_actuals(dsn, t_start, t_end, actuals_csv=args.actuals)
    df_base = compute_baselines_from_db(dsn, trained_until, horizon=args.horizon)

    if args.compute_calibration and "mean" in df_pred.columns and df_pred["mean"].notna().all():
        merged_cal = df_actual.merge(df_pred, on=["item_id", "store_id", "date"], how="inner")
        cal = compute_interval_calibration(merged_cal, calibrated_on=f"{t_start}..{t_end}")
        meta["computed_calibration"] = cal

    res = evaluate_predictions(df_pred, df_actual, df_base, trained_until, calibration=cal, meta=meta)
    md = render_markdown(res)
    print(md)

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        tag = f"run{args.from_run}" if args.from_run is not None else trained_until
        json_path = os.path.join(args.out, f"ket_qua_{tag}.json")
        md_path = os.path.join(args.out, f"ket_qua_{tag}.md")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(md)
        print(f"Đã ghi: {json_path} và {md_path}")


if __name__ == "__main__":
    main()
