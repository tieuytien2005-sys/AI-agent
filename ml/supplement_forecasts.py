"""
SPM1 S4: Dự báo bổ sung cho các chuỗi sản phẩm đang hoạt động, có lịch sử bán
nhưng chưa có dòng nào trong demand_forecasts của lần dự báo đang dùng.

- Không sửa dòng của chuỗi khác, không tạo forecast_run mới, không đổi trained_until.
- history_days >= 90 và last_sales_date == T và đủ 60 ngày gần nhất -> LGBM_SUPPLEMENT
- Còn lại mà last_sales_date <= T -> FALLBACK_MEAN7 (không dùng hiệu chỉnh 80% của LightGBM)
- last_sales_date > T -> không bổ sung (forecast_method = NONE, kèm note)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import lightgbm as lgb
import pandas as pd
import psycopg
from psycopg.rows import dict_row

from backend.core.series_state import (
    format_forecast_method_note,
    get_active_run_info,
    refresh_series_state,
)
from ml.data_loader import _clean_dsn
from ml.save_forecasts import (
    DEFAULT_MODEL_DIR,
    build_future_frame,
    fallback_forecast,
    get_model_dir,
    recursive_forecast,
)


def _load_saved_models_for_date(date_tag: str) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Tải 4 booster LightGBM (p10, p50, p90, mean) và label_encoders khớp với trained_until."""
    candidates = [get_model_dir()]
    if DEFAULT_MODEL_DIR not in candidates:
        candidates.append(DEFAULT_MODEL_DIR)

    for model_dir in candidates:
        p10_path = os.path.join(model_dir, f"lgbm_full_{date_tag}_p10.txt")
        p50_path = os.path.join(model_dir, f"lgbm_full_{date_tag}_p50.txt")
        p90_path = os.path.join(model_dir, f"lgbm_full_{date_tag}_p90.txt")
        mean_path = os.path.join(model_dir, f"lgbm_mean_{date_tag}.txt")
        enc_path = os.path.join(model_dir, f"label_encoders_full_{date_tag}.json")
        if all(os.path.exists(p) for p in (p10_path, p50_path, p90_path, enc_path)):
            models: Dict[str, Any] = {
                "p10": lgb.Booster(model_file=p10_path),
                "p50": lgb.Booster(model_file=p50_path),
                "p90": lgb.Booster(model_file=p90_path),
            }
            if os.path.exists(mean_path):
                models["mean"] = lgb.Booster(model_file=mean_path)
            with open(enc_path, "r", encoding="utf-8") as f:
                encoders = json.load(f)
            return models, encoders
    return None, None


def find_supplement_candidates(conn: psycopg.Connection, run_id: int, trained_until: dt.date) -> List[Dict[str, Any]]:
    """Tìm các chuỗi sản phẩm đang hoạt động có lịch sử bán nhưng chưa có dự báo trong run_id."""
    sql = """
        SELECT
            p.id AS product_id,
            l.id AS location_id,
            p.sku_code,
            l.code AS store_code,
            MAX(dh.sale_date) AS last_sales_date,
            COUNT(DISTINCT dh.sale_date) FILTER (WHERE dh.sale_date <= %(t)s::date)::int AS history_days_le_t,
            COUNT(DISTINCT dh.sale_date) FILTER (
                WHERE dh.sale_date >= (%(t)s::date - INTERVAL '59 days')::date
                  AND dh.sale_date <= %(t)s::date
            )::int AS days_last_60
        FROM demand_history dh
        JOIN products p ON p.id = dh.product_id
        JOIN locations l ON l.id = dh.location_id
        WHERE p.is_active = TRUE
          AND NOT EXISTS (
              SELECT 1 FROM demand_forecasts df
              WHERE df.run_id = %(rid)s
                AND df.product_id = dh.product_id
                AND df.location_id = dh.location_id
          )
        GROUP BY p.id, l.id, p.sku_code, l.code
        ORDER BY p.id, l.id
    """
    with conn.cursor() as cur:
        cur.execute(sql, {"rid": run_id, "t": trained_until})
        return list(cur.fetchall())


def _resolve_min_history(dsn: Optional[str], min_history: Optional[int]) -> int:
    if min_history is not None:
        return int(min_history)
    try:
        with psycopg.connect(_clean_dsn(dsn), row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT value FROM system_settings WHERE key = 'forecast.min_history_days_lgbm' LIMIT 1"
                )
                row = cur.fetchone()
                if row and row.get("value") is not None:
                    return int(row["value"])
    except Exception:
        pass
    return 90


def run_supplement_forecasts(
    dsn: Optional[str] = None,
    horizon: Optional[int] = None,
    min_history: Optional[int] = None,
) -> Dict[str, Any]:
    eff_min_history = _resolve_min_history(dsn, min_history)
    clean_url = _clean_dsn(dsn)
    with psycopg.connect(clean_url, row_factory=dict_row) as conn:
        active_run = get_active_run_info(conn)
        if not active_run:
            return {
                "run_id": None,
                "trained_until": None,
                "lgbm_supplement": 0,
                "fallback_mean7": 0,
                "skipped_future": 0,
                "rows_inserted": 0,
                "series": [],
            }

        run_id = int(active_run["id"])
        trained_until = active_run["trained_until"]
        if not isinstance(trained_until, dt.date):
            trained_until = dt.date.fromisoformat(str(trained_until)[:10])
        t_str = trained_until.isoformat()
        eff_horizon = int(horizon or active_run.get("horizon_days") or 28)

        candidates = find_supplement_candidates(conn, run_id, trained_until)
        if not candidates:
            refresh_series_state(conn)
            conn.commit()
            return {
                "run_id": run_id,
                "trained_until": t_str,
                "lgbm_supplement": 0,
                "fallback_mean7": 0,
                "skipped_future": 0,
                "rows_inserted": 0,
                "series": [],
            }

        lgbm_bucket: List[Dict[str, Any]] = []
        fallback_bucket: List[Dict[str, Any]] = []
        future_bucket: List[Dict[str, Any]] = []

        for c in candidates:
            last_d = c["last_sales_date"]
            if not isinstance(last_d, dt.date):
                last_d = dt.date.fromisoformat(str(last_d)[:10])
            h_days = int(c["history_days_le_t"] or 0)
            d60 = int(c["days_last_60"] or 0)
            entry = {
                "product_id": int(c["product_id"]),
                "location_id": int(c["location_id"]),
                "sku_code": str(c["sku_code"]),
                "store_code": str(c["store_code"]),
                "last_sales_date": last_d,
                "history_days": h_days,
                "days_last_60": d60,
            }
            if last_d > trained_until:
                future_bucket.append(entry)
            elif last_d == trained_until and h_days >= eff_min_history and d60 == 60:
                lgbm_bucket.append(entry)
            else:
                fallback_bucket.append(entry)

        method_overrides: Dict[Tuple[int, int], str] = {}
        note_overrides: Dict[Tuple[int, int], Optional[str]] = {}
        audit_series: List[Dict[str, Any]] = []
        frames: List[pd.DataFrame] = []

        if lgbm_bucket:
            models, label_encoders = _load_saved_models_for_date(t_str)
            if models is None or label_encoders is None:
                # Nếu chưa có file model khớp ngày T thì hạ xuống fallback thay vì lỗi
                fallback_bucket.extend(lgbm_bucket)
                lgbm_bucket = []
            else:
                future_df = build_future_frame(
                    lgbm_bucket,
                    t_str,
                    eff_horizon,
                    dsn=clean_url,
                    label_encoders=label_encoders,
                )
                lgbm_fc = recursive_forecast(future_df, models, label_encoders, horizon=eff_horizon)
                if not lgbm_fc.empty:
                    frames.append(lgbm_fc)
                for s in lgbm_bucket:
                    key = (s["product_id"], s["location_id"])
                    method_overrides[key] = "LGBM_SUPPLEMENT"
                    note_overrides[key] = format_forecast_method_note("LGBM_SUPPLEMENT", s["history_days"], 0)
                    audit_series.append(
                        {
                            "sku_code": s["sku_code"],
                            "store_code": s["store_code"],
                            "method": "LGBM_SUPPLEMENT",
                            "history_days": s["history_days"],
                        }
                    )

        for s in fallback_bucket:
            fb_df = fallback_forecast(s, clean_url, t_str, horizon=eff_horizon)
            if not fb_df.empty:
                frames.append(fb_df)
            key = (s["product_id"], s["location_id"])
            lag_d = max(0, (trained_until - s["last_sales_date"]).days)
            method_overrides[key] = "FALLBACK_MEAN7"
            note_overrides[key] = format_forecast_method_note("FALLBACK_MEAN7", s["history_days"], lag_d)
            audit_series.append(
                {
                    "sku_code": s["sku_code"],
                    "store_code": s["store_code"],
                    "method": "FALLBACK_MEAN7",
                    "history_days": s["history_days"],
                    "lag_days": lag_d,
                }
            )

        for s in future_bucket:
            key = (s["product_id"], s["location_id"])
            note_overrides[key] = (
                f"Ngày bán cuối ({s['last_sales_date'].isoformat()}) vượt mốc huấn luyện "
                f"{t_str}; chuỗi chờ lần huấn luyện lại toàn hệ thống."
            )
            audit_series.append(
                {
                    "sku_code": s["sku_code"],
                    "store_code": s["store_code"],
                    "method": "NONE",
                    "last_sales_date": s["last_sales_date"].isoformat(),
                }
            )

        rows_inserted = 0
        if frames:
            all_fc = pd.concat(frames, ignore_index=True)
            insert_rows = [
                (
                    run_id,
                    int(r["product_id"]),
                    int(r["location_id"]),
                    str(r["forecast_date"]),
                    float(r["p10"]),
                    float(r["p50"]),
                    float(r["p90"]),
                    None if pd.isna(r["mean"]) else float(r["mean"]),
                )
                for _, r in all_fc.iterrows()
            ]
            with conn.cursor() as cur:
                # Chỉ chèn chuỗi chưa có, tuyệt đối không sửa dòng của chuỗi khác
                cur.executemany(
                    """
                    INSERT INTO demand_forecasts
                      (run_id, product_id, location_id, forecast_date, p10, p50, p90, mean)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (run_id, product_id, location_id, forecast_date) DO NOTHING
                    """,
                    insert_rows,
                )
            rows_inserted = len(insert_rows)

        if audit_series:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO audit_logs (actor_type, action, entity, after_data)
                    VALUES ('SYSTEM', 'FORECAST_SUPPLEMENT', 'forecast_runs', %(data)s::jsonb)
                    """,
                    {
                        "data": json.dumps(
                            {
                                "run_id": run_id,
                                "trained_until": t_str,
                                "lgbm_supplement": len(lgbm_bucket),
                                "fallback_mean7": len(fallback_bucket),
                                "skipped_future": len(future_bucket),
                                "rows_inserted": rows_inserted,
                                "series": audit_series,
                            },
                            ensure_ascii=False,
                        )
                    },
                )

        refresh_series_state(conn, method_overrides=method_overrides, note_overrides=note_overrides)
        conn.commit()

    return {
        "run_id": run_id,
        "trained_until": t_str,
        "lgbm_supplement": len(lgbm_bucket),
        "fallback_mean7": len(fallback_bucket),
        "skipped_future": len(future_bucket),
        "rows_inserted": rows_inserted,
        "series": audit_series,
    }


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Chạy dự báo bổ sung cho chuỗi chưa có dự báo (SPM1 S4)")
    parser.add_argument("--dsn", default=None, help="Chuỗi kết nối PostgreSQL")
    parser.add_argument("--horizon", type=int, default=None, help="Số ngày dự báo (mặc định theo run đang dùng)")
    parser.add_argument("--min-history", type=int, default=None, help="Số ngày lịch sử tối thiểu cho LGBM_SUPPLEMENT (mặc định đọc từ system_settings)")
    args = parser.parse_args()
    summary = run_supplement_forecasts(dsn=args.dsn, horizon=args.horizon, min_history=args.min_history)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
