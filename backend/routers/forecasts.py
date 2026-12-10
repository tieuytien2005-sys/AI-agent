from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status

import backend.core.config as config
from backend.core.business_date import compute_total_interval
from backend.core.database import _clean_dsn, execute_sql
from backend.core.security import get_current_user, require_role
from backend.core.settings import get_setting

router = APIRouter(prefix="/api/forecasts", tags=["Demand Forecasts"])


@router.get("", summary="Lấy danh sách các phiên dự báo (forecast_runs)")
def list_forecast_runs(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    rows = execute_sql(
        """SELECT id, model_name, model_version,
                  trained_until, horizon_days,
                  metrics, interval_calibration, is_valid, invalid_reason, created_at
           FROM forecast_runs
           ORDER BY created_at DESC"""
    )
    return rows


@router.get("/runs/latest", summary="Lấy trạng thái và thông tin phiên dự báo mới nhất")
def get_latest_forecast_run(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    runs = execute_sql(
        """SELECT id, model_name, model_version, trained_until::text AS trained_until,
                  horizon_days, created_at
           FROM forecast_runs
           WHERE is_valid = TRUE
           ORDER BY id DESC
           LIMIT 1"""
    )
    run_info = None
    if runs:
        r = runs[0]
        cnt = execute_sql(
            "SELECT COUNT(DISTINCT product_id) AS skus_covered FROM demand_forecasts WHERE run_id = %(rid)s",
            {"rid": r["id"]},
        )
        run_info = {
            **r,
            "skus_covered": cnt[0]["skus_covered"] if cnt else 0,
        }

    events = execute_sql(
        """SELECT action, after_data, created_at
           FROM audit_logs
           WHERE entity = 'forecast_runs'
           ORDER BY id DESC
           LIMIT 1"""
    )
    return {
        "run": run_info,
        "latest_event": events[0] if events else None,
    }


@router.get("/latest/summary", summary="Lấy tóm tắt phiên dự báo mới nhất")
def get_latest_forecast_summary(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    runs = execute_sql(
        """SELECT id, model_name, model_version, trained_until, metrics, interval_calibration
           FROM forecast_runs
           WHERE is_valid = TRUE
             AND model_version LIKE '%%full%%'
           ORDER BY id DESC
           LIMIT 1"""
    )
    if not runs:
        runs = execute_sql(
            """SELECT id, model_name, model_version, trained_until, metrics, interval_calibration
               FROM forecast_runs
               WHERE is_valid = TRUE
               ORDER BY id DESC
               LIMIT 1"""
        )
    if not runs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Chưa có dữ liệu dự báo trong hệ thống",
        )

    run = runs[0]
    metrics = run.get("metrics") or {}

    stats = execute_sql(
        """SELECT MIN(forecast_date) AS min_date,
                  MAX(forecast_date) AS max_date,
                  COUNT(DISTINCT product_id) AS skus_covered,
                  COUNT(DISTINCT forecast_date) AS horizon_days,
                  COUNT(*) AS total_rows,
                  SUM(p50) AS total_p50,
                  SUM(mean) AS total_mean,
                  COUNT(mean) AS mean_rows
           FROM demand_forecasts
           WHERE run_id = %(run_id)s""",
        {"run_id": run["id"]},
    )

    stat = stats[0] if stats else {}
    has_mean = int(stat.get("mean_rows") or 0) > 0 and stat.get("total_mean") is not None
    total_mean = round(float(stat["total_mean"]), 2) if has_mean else None
    total_low, total_high = compute_total_interval(
        total_mean,
        int(stat.get("horizon_days") or 28),
        run.get("interval_calibration"),
    )

    return {
        "run_id": run["id"],
        "model_name": run["model_name"],
        "trained_until": run["trained_until"],
        "wape_overall": metrics.get("wape_overall"),
        "rmsse_overall": metrics.get("rmsse_overall"),
        "forecast_period": {
            "from": stat.get("min_date"),
            "to": stat.get("max_date"),
        },
        "skus_covered": stat.get("skus_covered", 0),
        "total_rows": stat.get("total_rows", 0),
        "total_p50": round(float(stat["total_p50"]), 2) if stat.get("total_p50") is not None else None,
        "total_mean": total_mean,
        "total_low": total_low,
        "total_high": total_high,
    }


@router.post("/supplement", summary="Chạy dự báo bổ sung cho các chuỗi chưa có dự báo (SPM1 S4)")
def trigger_supplement_endpoint(
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    from ml.supplement_forecasts import run_supplement_forecasts

    dsn = _clean_dsn(config.get_database_url())
    min_hist = int(get_setting("forecast.min_history_days_lgbm"))
    return run_supplement_forecasts(dsn=dsn, min_history=min_hist)


@router.get("/series-state", summary="Lấy trạng thái dữ liệu và phương pháp dự báo của tất cả chuỗi")
def list_series_state(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    rows = execute_sql(
        """SELECT ss.product_id, ss.location_id, p.sku_code, p.name AS product_name, p.category,
                  l.code AS store_code, l.name AS store_name,
                  ss.first_sales_date, ss.last_sales_date, ss.history_days,
                  ss.has_inventory, ss.data_status, ss.forecast_method,
                  ss.forecast_run_id, ss.lag_days, ss.note, ss.updated_at,
                  il.on_hand, il.on_order
           FROM series_state ss
           JOIN products p ON p.id = ss.product_id
           JOIN locations l ON l.id = ss.location_id
           LEFT JOIN inventory_levels il ON il.product_id = ss.product_id AND il.location_id = ss.location_id
           WHERE p.is_active = TRUE
           ORDER BY p.sku_code, l.code"""
    )
    return {"total": len(rows), "items": rows}


@router.get("/{run_id}/skus", summary="Lấy chi tiết dự báo từng SKU theo run_id")
def get_forecast_skus(
    run_id: int,
    product_id: Optional[int] = Query(None, description="Lọc theo product_id"),
    location_id: Optional[int] = Query(None, description="Lọc theo location_id"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    run_rows = execute_sql(
        "SELECT interval_calibration FROM forecast_runs WHERE id = %(run_id)s LIMIT 1",
        {"run_id": run_id},
    )
    calibration = run_rows[0].get("interval_calibration") if run_rows else None

    rows = execute_sql(
        """SELECT p.sku_code, l.code AS store_code,
                  df.forecast_date, df.p10, df.p50, df.p90, df.mean,
                  ss.forecast_method, ss.data_status, ss.has_inventory,
                  ss.history_days, ss.lag_days, ss.note AS series_note
           FROM demand_forecasts df
           JOIN products p ON df.product_id = p.id
           JOIN locations l ON df.location_id = l.id
           LEFT JOIN series_state ss ON ss.product_id = df.product_id AND ss.location_id = df.location_id
           WHERE df.run_id = %(run_id)s
             AND (%(pid)s::bigint IS NULL OR df.product_id = %(pid)s)
             AND (%(lid)s::bigint IS NULL OR df.location_id = %(lid)s)
           ORDER BY p.sku_code, l.code, df.forecast_date ASC""",
        {"run_id": run_id, "pid": product_id, "lid": location_id},
    )

    grouped: Dict[tuple, Dict[str, Any]] = {}
    mean_acc: Dict[tuple, List[float]] = {}
    for r in rows:
        key = (r["sku_code"], r["store_code"])
        if key not in grouped:
            grouped[key] = {
                "sku_code": r["sku_code"],
                "store_code": r["store_code"],
                "forecast_method": r.get("forecast_method") or "LGBM",
                "data_status": r.get("data_status"),
                "has_inventory": bool(r["has_inventory"]) if r.get("has_inventory") is not None else None,
                "history_days": int(r["history_days"]) if r.get("history_days") is not None else None,
                "lag_days": int(r["lag_days"]) if r.get("lag_days") is not None else None,
                "series_note": r.get("series_note"),
                "forecasts": [],
                "total_p50_28d": 0.0,
            }
            mean_acc[key] = []
        p50_val = float(r["p50"]) if r["p50"] is not None else 0.0
        mean_val = float(r["mean"]) if r["mean"] is not None else None
        grouped[key]["forecasts"].append({
            "date": r["forecast_date"],
            "p10": float(r["p10"]) if r["p10"] is not None else None,
            "p50": p50_val,
            "p90": float(r["p90"]) if r["p90"] is not None else None,
            "mean": mean_val,
        })
        grouped[key]["total_p50_28d"] += p50_val
        if mean_val is not None:
            mean_acc[key].append(mean_val)

    for key, item in grouped.items():
        item["total_p50_28d"] = round(item["total_p50_28d"], 2)
        means = mean_acc[key]
        is_fallback = str(item.get("forecast_method") or "").upper() == "FALLBACK_MEAN7"
        if means:
            tm = round(sum(means), 2)
            if is_fallback:
                t_low = round(sum(float(f["p10"] or 0.0) for f in item["forecasts"]), 2)
                t_high = round(sum(float(f["p90"] or 0.0) for f in item["forecasts"]), 2)
            else:
                t_low, t_high = compute_total_interval(tm, len(item["forecasts"]), calibration)
            item["total_mean_28d"] = tm
            item["total_mean"] = tm
            item["total_low"] = t_low
            item["total_high"] = t_high
            item["interval_calibrated"] = not is_fallback
        else:
            item["total_mean_28d"] = None
            item["total_mean"] = None
            item["total_low"] = None
            item["total_high"] = None
            item["interval_calibrated"] = False

    return list(grouped.values())

