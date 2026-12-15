import datetime as dt
from typing import List, Optional, Union, Dict, Any
from backend.core.business_date import compute_total_interval, get_active_forecast_run, resolve_business_date
from backend.core.database import execute_sql
from backend.core.series_state import format_forecast_method_note, get_series_state_map
from backend.core.validators import resolve_sku_and_location
from backend.core.vn_format import format_vn_number


def get_forecasts_summary(
    product_ids: Union[List[Union[int, str]], Union[int, str]] = "FOODS_3_795",
    location_id: Optional[Union[int, str]] = None,
    horizon_days: int = 28,
    context: Optional[Dict[str, Any]] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Lấy tóm tắt dự báo nhu cầu (mean, khoảng thấp-cao, p10, p50, p90) theo sản phẩm và địa điểm
    trong khoảng horizon_days bắt đầu từ business_date + 1.
    Chặn số liệu dựng cho cặp SKU–cửa hàng không tồn tại (C1).
    """
    if kwargs.get("product_id") and product_ids == "FOODS_3_795":
        product_ids = kwargs["product_id"]
    if not isinstance(product_ids, list):
        product_ids = [product_ids]

    if not product_ids:
        return {"error": "SKU_NOT_FOUND", "product_id": "", "message": "Danh sách mã sản phẩm (product_ids) trống."}

    horizon_days = max(1, int(horizon_days or 28))
    biz_date = resolve_business_date(context)
    start_date = biz_date + dt.timedelta(days=1)

    active_run = get_active_forecast_run()
    target_run_id = active_run["id"] if active_run else None

    allow_auto = len(product_ids) == 1
    resolved_pairs: List[Dict[str, Any]] = []
    store_code: Optional[str] = None
    loc_resolved: Optional[str] = None

    for pid in product_ids:
        err, resolved = resolve_sku_and_location(pid, location_id, allow_auto_single=allow_auto)
        if err is not None:
            return err
        resolved_pairs.append(resolved)
        if store_code is None:
            store_code = resolved["store_code"]
        if resolved.get("location_resolved") == "auto_single":
            loc_resolved = "auto_single"

    results = []
    for resolved in resolved_pairs:
        p_id = resolved["product_id"]
        sku_code = resolved["sku_code"]
        p_name = resolved["product_name"]
        l_id = resolved["location_id"]
        cur_store = resolved["store_code"]

        rows = []
        if target_run_id:
            rows = execute_sql(
                """SELECT df.forecast_date, df.p10, df.p50, df.p90, df.mean, df.run_id,
                          fr.model_name, fr.model_version, fr.interval_calibration
                   FROM demand_forecasts df
                   JOIN forecast_runs fr ON fr.id = df.run_id
                   WHERE df.run_id = %(run_id)s
                     AND df.product_id = %(p)s
                     AND df.location_id = %(l)s
                     AND df.forecast_date >= %(start_date)s
                   ORDER BY df.forecast_date ASC
                   LIMIT %(limit)s""",
                {"run_id": target_run_id, "p": p_id, "l": l_id, "start_date": start_date, "limit": horizon_days},
            )

        ss_entry = get_series_state_map(product_id=p_id, location_id=l_id).get((p_id, l_id))
        forecast_method = str(ss_entry["forecast_method"]) if ss_entry and ss_entry.get("forecast_method") else "LGBM"
        data_status = ss_entry.get("data_status") if ss_entry else None
        history_days = int(ss_entry["history_days"]) if ss_entry and ss_entry.get("history_days") is not None else None
        lag_days = int(ss_entry["lag_days"]) if ss_entry and ss_entry.get("lag_days") is not None else None
        last_sales_date = ss_entry.get("last_sales_date") if ss_entry else None
        forecast_method_note = format_forecast_method_note(
            forecast_method,
            history_days or 0,
            lag_days,
            data_status=data_status,
            last_sales_date=last_sales_date,
        )
        is_fallback = forecast_method.upper() == "FALLBACK_MEAN7"

        if not rows:
            return {
                "error": "NO_FORECAST",
                "product_id": p_id,
                "location_id": l_id,
                "sku_code": sku_code,
                "store_code": cur_store,
                "message": (
                    f"Chưa có dữ liệu dự báo cho {sku_code} tại {cur_store}. "
                    "Vui lòng nạp dữ liệu bán hàng và chạy dự báo bổ sung trước khi kiểm tra rủi ro hoặc lập phiếu."
                ),
            }

        daily_series = [
            {
                "forecast_date": str(r["forecast_date"]),
                "p10": float(r["p10"]) if r["p10"] is not None else float(r["p50"]),
                "p50": float(r["p50"]),
                "p90": float(r["p90"]) if r["p90"] is not None else float(r["p50"]),
                "mean": float(r["mean"]) if r["mean"] is not None else None,
            }
            for r in rows
        ]
        total_p10 = sum(d["p10"] for d in daily_series)
        total_p50 = sum(d["p50"] for d in daily_series)
        total_p90 = sum(d["p90"] for d in daily_series)
        avg_p50 = total_p50 / len(daily_series)
        avg_p10 = total_p10 / len(daily_series)
        avg_p90 = total_p90 / len(daily_series)
        has_mean = all(d["mean"] is not None for d in daily_series)
        if has_mean:
            basis = "MEAN"
            total_mean_raw = sum(d["mean"] for d in daily_series)
            total_mean = round(total_mean_raw, 2)
            avg_mean = round(total_mean_raw / len(daily_series), 2)
            if is_fallback:
                # S4: FALLBACK_MEAN7 không dùng hiệu chỉnh khoảng 80% của LightGBM
                total_low = round(total_p10, 1)
                total_high = round(total_p90, 1)
            else:
                total_low, total_high = compute_total_interval(
                    total_mean_raw, len(daily_series), rows[0].get("interval_calibration")
                )
        else:
            basis = "P50_LEGACY"
            total_mean = None
            avg_mean = None
            total_low = None
            total_high = None
        run_id = rows[0]["run_id"]
        model_name = rows[0]["model_name"]
        model_version = rows[0]["model_version"]
        period_start = daily_series[0]["forecast_date"]
        period_end = daily_series[-1]["forecast_date"]

        tot_p10_r = round(total_p10, 1)
        tot_p50_r = round(total_p50, 1)
        tot_p90_r = round(total_p90, 1)
        avg_p10_r = round(avg_p10, 2)
        avg_p50_r = round(avg_p50, 2)
        avg_p90_r = round(avg_p90, 2)
        low_disp = format_vn_number(total_low, 1)
        high_disp = format_vn_number(total_high, 1)
        prod_entry: Dict[str, Any] = {
            "product_id": p_id,
            "sku_code": sku_code,
            "product_name": p_name,
            "location_id": l_id,
            "store_code": cur_store,
            "run_id": run_id,
            "model_name": model_name,
            "model_version": model_version,
            "forecast_method": forecast_method,
            "data_status": data_status,
            "history_days": history_days,
            "lag_days": lag_days,
            "forecast_method_note": forecast_method_note,
            "interval_calibrated": not is_fallback,
            "basis": basis,
            "horizon_days": len(daily_series),
            "period_start": period_start,
            "period_end": period_end,
            "total_mean": total_mean,
            "total_mean_display": format_vn_number(total_mean, 1),
            "total_low": total_low,
            "total_low_display": low_disp,
            "total_high": total_high,
            "total_high_display": high_disp,
            "interval_display": f"{low_disp}–{high_disp}" if (low_disp is not None and high_disp is not None) else None,
            "avg_daily_mean": avg_mean,
            "avg_daily_mean_display": format_vn_number(avg_mean, 1),
            "total_demand_p10": tot_p10_r,
            "total_demand_p10_display": format_vn_number(tot_p10_r, 1),
            "total_demand_p50": tot_p50_r,
            "total_demand_p50_display": format_vn_number(tot_p50_r, 1),
            "total_demand_p90": tot_p90_r,
            "total_demand_p90_display": format_vn_number(tot_p90_r, 1),
            "avg_daily_p10": avg_p10_r,
            "avg_daily_p10_display": format_vn_number(avg_p10_r, 1),
            "avg_daily_p50": avg_p50_r,
            "avg_daily_p50_display": format_vn_number(avg_p50_r, 1),
            "avg_daily_p90": avg_p90_r,
            "avg_daily_p90_display": format_vn_number(avg_p90_r, 1),
            "daily_forecasts": daily_series,
        }
        if is_fallback:
            prod_entry["fallback_window_days"] = 7
        if resolved.get("location_resolved") == "auto_single":
            prod_entry["location_resolved"] = "auto_single"
        results.append(prod_entry)

    out: Dict[str, Any] = {
        "store_code": store_code or "",
        "business_date": str(biz_date),
        "count": len(results),
        "products": results,
    }
    if loc_resolved == "auto_single":
        out["location_resolved"] = "auto_single"
    return out
