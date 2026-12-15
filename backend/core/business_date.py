import datetime as dt
from typing import Any, Dict, Optional

import backend.core.config as config
from backend.core.database import execute_sql, text


def _get_history_bounds(db: Any = None) -> tuple[Optional[str], Optional[str], str]:
    """Lấy ngày đầu/cuối từ demand_history và dựng nhãn data_label từ dữ liệu thật."""
    rows = _query(
        db,
        "SELECT MIN(sale_date) AS history_start, MAX(sale_date) AS history_end FROM demand_history",
    )
    row = rows[0] if rows else {}
    raw_start = row.get("history_start")
    raw_end = row.get("history_end")
    src_name = config.DATA_SOURCE_NAME
    if raw_start is not None and raw_end is not None:
        d_start = raw_start if isinstance(raw_start, dt.date) else dt.date.fromisoformat(str(raw_start)[:10])
        d_end = raw_end if isinstance(raw_end, dt.date) else dt.date.fromisoformat(str(raw_end)[:10])
        return d_start.isoformat(), d_end.isoformat(), f"{src_name} ({d_start:%d/%m/%Y}–{d_end:%d/%m/%Y})"
    return None, None, src_name


def _query(db: Any, sql: str, params: Optional[Dict[str, Any]] = None) -> list[Dict[str, Any]]:
    if db is None:
        return execute_sql(sql, params)
    res = db.execute(text(sql), params or {})
    keys = res.keys()
    rows = res.fetchall()
    return [dict(zip(keys, r)) for r in rows]


def q_ratio(
    h: float,
    calib: Optional[Dict[str, Any]],
    which: str = "q90",
) -> Optional[float]:
    """
    Hệ số khoảng liên tục theo số ngày h (which ∈ {'q10', 'q90'}):
      - h <= 7  -> h7
      - h >= 28 -> h28
      - 7 < h < 28 -> nội suy tuyến tính giữa h7 và h28.
    """
    if which not in ("q10", "q90") or not isinstance(calib, dict):
        return None
    h7 = calib.get("h7")
    h28 = calib.get("h28")
    q7 = float(h7[which]) if isinstance(h7, dict) and h7.get(which) is not None else None
    q28 = float(h28[which]) if isinstance(h28, dict) and h28.get(which) is not None else None
    if q7 is None and q28 is None:
        return None
    if q7 is None:
        return q28
    if q28 is None:
        return q7
    h_val = float(h)
    if h_val <= 7.0:
        return q7
    if h_val >= 28.0:
        return q28
    return q7 + (q28 - q7) * (h_val - 7.0) / 21.0


def compute_total_interval(
    total_mean: Optional[float],
    horizon_days: int,
    calibration: Optional[Dict[str, Any]],
) -> tuple[Optional[float], Optional[float]]:
    """Tính khoảng thấp–cao [total_low, total_high] cho tổng kỳ bằng q_ratio liên tục (không cộng P10/P90)."""
    if total_mean is None or not isinstance(calibration, dict):
        return None, None
    h = int(horizon_days or 28)
    r_low = q_ratio(h, calibration, "q10")
    r_high = q_ratio(h, calibration, "q90")
    if r_low is None or r_high is None:
        return None, None
    tm = float(total_mean)
    low = round(max(0.0, r_low * tm), 2)
    high = round(max(0.0, r_high * tm), 2)
    return low, high


def get_active_forecast_run(db: Any = None) -> Optional[Dict[str, Any]]:
    """Lấy lần chạy dự báo hợp lệ thành công (có dữ liệu demand_forecasts) mới nhất."""
    if config.PRODUCTION_RUN_ID:
        rows = _query(
            db,
            """SELECT fr.id, fr.trained_until, fr.horizon_days, fr.interval_calibration,
                      MIN(df.forecast_date) AS forecast_start,
                      MAX(df.forecast_date) AS forecast_end
               FROM forecast_runs fr
               JOIN demand_forecasts df ON df.run_id = fr.id
               WHERE fr.id = %(rid)s AND fr.is_valid = TRUE
               GROUP BY fr.id
               LIMIT 1""",
            {"rid": config.PRODUCTION_RUN_ID},
        )
        if rows:
            return rows[0]

    rows = _query(
        db,
        """SELECT fr.id, fr.trained_until, fr.horizon_days, fr.interval_calibration,
                  MIN(df.forecast_date) AS forecast_start,
                  MAX(df.forecast_date) AS forecast_end
           FROM forecast_runs fr
           JOIN demand_forecasts df ON df.run_id = fr.id
           WHERE fr.is_valid = TRUE
             AND fr.model_version LIKE '%%full%%'
           GROUP BY fr.id
           ORDER BY fr.id DESC
           LIMIT 1""",
    )
    if rows:
        return rows[0]

    rows = _query(
        db,
        """SELECT fr.id, fr.trained_until, fr.horizon_days, fr.interval_calibration,
                  MIN(df.forecast_date) AS forecast_start,
                  MAX(df.forecast_date) AS forecast_end
           FROM forecast_runs fr
           JOIN demand_forecasts df ON df.run_id = fr.id
           WHERE fr.is_valid = TRUE
           GROUP BY fr.id
           ORDER BY fr.id DESC
           LIMIT 1""",
    )
    return rows[0] if rows else None


def get_business_context(db: Any = None) -> Dict[str, Any]:
    """
    Tính ngữ cảnh ngày nghiệp vụ cho request hiện tại (không cache toàn cục).
    Ưu tiên:
      - mode == 'live' -> SYSTEM_CLOCK (ngày hôm nay)
      - SIMULATION_TODAY_OVERRIDE -> CONFIG
      - forecast_runs mới nhất -> FORECAST_RUN (trained_until)
    """
    run = get_active_forecast_run(db)
    run_id = int(run["id"]) if run else None
    trained_until = str(run["trained_until"]) if run and run.get("trained_until") else None
    forecast_start = str(run["forecast_start"]) if run and run.get("forecast_start") else None
    forecast_end = str(run["forecast_end"]) if run and run.get("forecast_end") else None

    mode_raw = (config.BUSINESS_DATE_MODE or "simulation").strip().lower()
    override = (config.SIMULATION_TODAY_OVERRIDE or "").strip() or None

    if mode_raw == "live":
        mode = "LIVE"
        source = "SYSTEM_CLOCK"
        business_date = dt.date.today().isoformat()
    else:
        mode = "SIMULATION"
        if override:
            # Validate YYYY-MM-DD at trust boundary
            business_date = dt.date.fromisoformat(override).isoformat()
            source = "CONFIG"
        elif trained_until:
            business_date = trained_until
            source = "FORECAST_RUN"
        else:
            business_date = dt.date.today().isoformat()
            source = "SYSTEM_CLOCK"

    history_start, history_end, data_label = _get_history_bounds(db)
    db_rows = _query(db, "SELECT current_database() AS db_name")
    database_name = str(db_rows[0]["db_name"]) if db_rows and db_rows[0].get("db_name") else "procurement"
    is_demo_db = database_name != "procurement"

    return {
        "business_date": business_date,
        "mode": mode,
        "source": source,
        "forecast_run_id": run_id,
        "trained_until": trained_until,
        "forecast_start": forecast_start,
        "forecast_end": forecast_end,
        "history_start": history_start,
        "history_end": history_end,
        "data_label": data_label,
        "database_name": database_name,
        "is_demo_db": is_demo_db,
    }


def resolve_business_date(context: Optional[Dict[str, Any]] = None, db: Any = None) -> dt.date:
    """Lấy ngày nghiệp vụ dạng date từ context (đã cache trong phiên/request) hoặc DB."""
    if isinstance(context, dict) and context.get("business_date"):
        val = context["business_date"]
        return val if isinstance(val, dt.date) else dt.date.fromisoformat(str(val)[:10])
    ctx = get_business_context(db)
    if isinstance(context, dict):
        context["business_date"] = ctx["business_date"]
        context.setdefault("business_context", ctx)
    return dt.date.fromisoformat(ctx["business_date"])
