"""Quản lý bảng series_state: tính lại trạng thái dữ liệu và phương pháp dự báo cho từng chuỗi."""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional, Tuple


def _unwrap_conn(conn: Any) -> Any:
    return getattr(conn, "conn", conn)


def _query_rows(conn: Any, sql: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    if conn is None:
        from backend.core.database import execute_sql

        return execute_sql(sql, params or {})
    raw = _unwrap_conn(conn)
    with raw.cursor() as cur:
        cur.execute(sql, params if params else None)
        if not cur.description:
            return []
        rows = cur.fetchall()
        if rows and isinstance(rows[0], dict):
            return list(rows)
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) for row in rows]


def _exec_write(conn: Any, sql: str, params: Optional[Dict[str, Any]] = None) -> None:
    if conn is None:
        from backend.core.database import execute_sql

        execute_sql(sql, params or {})
        return
    raw = _unwrap_conn(conn)
    with raw.cursor() as cur:
        cur.execute(sql, params if params else None)


def _to_date(val: Any) -> Optional[dt.date]:
    if val is None:
        return None
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    return dt.date.fromisoformat(str(val)[:10])


def get_active_run_info(conn: Any = None) -> Optional[Dict[str, Any]]:
    """Lấy lần dự báo hợp lệ đang dùng (ưu tiên model_version LIKE '%full%')."""
    rows = _query_rows(
        conn,
        """
        SELECT id, trained_until, horizon_days, model_version, params
        FROM forecast_runs
        WHERE is_valid = TRUE
          AND model_version LIKE %(pat)s
        ORDER BY trained_until DESC, id DESC
        LIMIT 1
        """,
        {"pat": "%full%"},
    )
    if not rows:
        rows = _query_rows(
            conn,
            """
            SELECT id, trained_until, horizon_days, model_version, params
            FROM forecast_runs
            WHERE is_valid = TRUE
            ORDER BY trained_until DESC, id DESC
            LIMIT 1
            """,
        )
    return rows[0] if rows else None


def format_forecast_method_note(
    forecast_method: str,
    history_days: int = 0,
    lag_days: Optional[int] = None,
    min_history_days: Optional[int] = None,
    *,
    data_status: Optional[str] = None,
    last_sales_date: Any = None,
) -> Optional[str]:
    """Tạo chuỗi mô tả cho ô {du_bao.cach} khi chuỗi không dùng LGBM lõi hoặc đang chậm dữ liệu (LAGGING)."""
    m = (forecast_method or "").upper()
    base: Optional[str] = None
    if m == "LGBM_SUPPLEMENT":
        base = "dự báo bằng mô hình chung, mã hàng mới chưa có trong dữ liệu huấn luyện"
    elif m == "FALLBACK_MEAN7":
        if min_history_days is None:
            try:
                from backend.core.settings import get_setting

                min_history_days = int(get_setting("forecast.min_history_days_lgbm"))
            except Exception:
                min_history_days = 90
        if history_days < min_history_days:
            base = (
                f"dự báo đơn giản bằng trung bình 7 ngày gần nhất do mới có {int(history_days)} ngày lịch sử; "
                "khoảng thấp–cao chưa được hiệu chỉnh"
            )
        elif lag_days is not None and int(lag_days) > 0:
            base = (
                f"dự báo đơn giản bằng trung bình 7 ngày gần nhất do dữ liệu trễ {int(lag_days)} ngày; "
                "khoảng thấp–cao chưa được hiệu chỉnh"
            )
        else:
            base = (
                "dự báo đơn giản bằng trung bình 7 ngày gần nhất do thiếu ngày bán trong 60 ngày gần nhất; "
                "khoảng thấp–cao chưa được hiệu chỉnh"
            )

    if str(data_status or "").upper() == "LAGGING" and last_sales_date is not None:
        from backend.core.vn_format import fmt_date

        lag_note = f"dữ liệu đến ngày {fmt_date(last_sales_date)}"
        return f"{base}; {lag_note}" if base else lag_note
    return base


def refresh_series_state(
    conn: Any = None,
    product_id: Optional[int] = None,
    location_id: Optional[int] = None,
    *,
    method_overrides: Optional[Dict[Tuple[int, int], str]] = None,
    note_overrides: Optional[Dict[Tuple[int, int], Optional[str]]] = None,
) -> int:
    """
    Tính lại bảng series_state từ demand_history, inventory_levels, demand_forecasts
    và lần dự báo đang dùng. Nếu conn là None sẽ tự mở transaction ngắn.
    """
    if conn is None:
        from backend.core.database import get_db

        with get_db() as session:
            return refresh_series_state(
                session,
                product_id=product_id,
                location_id=location_id,
                method_overrides=method_overrides,
                note_overrides=note_overrides,
            )

    method_overrides = method_overrides or {}
    note_overrides = note_overrides or {}

    active_run = get_active_run_info(conn)
    active_run_id = int(active_run["id"]) if active_run else None
    trained_until = _to_date(active_run["trained_until"]) if active_run else None

    fallback_sku_keys: set[Tuple[str, str]] = set()
    if active_run and isinstance(active_run.get("params"), dict):
        for item in active_run["params"].get("fallback_skus") or []:
            if isinstance(item, dict) and item.get("sku_code") and item.get("store_code"):
                fallback_sku_keys.add((str(item["sku_code"]), str(item["store_code"])))

    rows = _query_rows(
        conn,
        """
        WITH all_pairs AS (
            SELECT DISTINCT product_id, location_id FROM demand_history
            UNION
            SELECT DISTINCT product_id, location_id FROM inventory_levels
            UNION
            SELECT DISTINCT product_id, location_id FROM demand_forecasts
            WHERE %(rid)s::bigint IS NOT NULL AND run_id = %(rid)s::bigint
            UNION
            SELECT product_id, location_id FROM series_state
        ),
        sales_agg AS (
            SELECT product_id,
                   location_id,
                   MIN(sale_date) AS first_sales_date,
                   MAX(sale_date) AS last_sales_date,
                   COUNT(DISTINCT sale_date)::int AS history_days
            FROM demand_history
            GROUP BY product_id, location_id
        ),
        fc_pairs AS (
            SELECT DISTINCT product_id, location_id
            FROM demand_forecasts
            WHERE %(rid)s::bigint IS NOT NULL AND run_id = %(rid)s::bigint
        )
        SELECT ap.product_id,
               ap.location_id,
               p.sku_code,
               l.code AS store_code,
               sa.first_sales_date,
               sa.last_sales_date,
               COALESCE(sa.history_days, 0) AS history_days,
               (il.product_id IS NOT NULL) AS has_inventory,
               (fp.product_id IS NOT NULL) AS has_forecast,
               ss.forecast_method AS prev_method,
               ss.forecast_run_id AS prev_run_id,
               ss.note AS prev_note
        FROM all_pairs ap
        JOIN products p ON p.id = ap.product_id
        JOIN locations l ON l.id = ap.location_id
        LEFT JOIN sales_agg sa ON sa.product_id = ap.product_id AND sa.location_id = ap.location_id
        LEFT JOIN inventory_levels il ON il.product_id = ap.product_id AND il.location_id = ap.location_id
        LEFT JOIN fc_pairs fp ON fp.product_id = ap.product_id AND fp.location_id = ap.location_id
        LEFT JOIN series_state ss ON ss.product_id = ap.product_id AND ss.location_id = ap.location_id
        WHERE (%(pid)s::bigint IS NULL OR ap.product_id = %(pid)s::bigint)
          AND (%(lid)s::bigint IS NULL OR ap.location_id = %(lid)s::bigint)
        ORDER BY ap.product_id, ap.location_id
        """,
        {"rid": active_run_id, "pid": product_id, "lid": location_id},
    )

    upsert_sql = """
        INSERT INTO series_state (
            product_id, location_id,
            first_sales_date, last_sales_date, history_days,
            has_inventory, data_status, forecast_method,
            forecast_run_id, lag_days, note, updated_at
        )
        VALUES (
            %(pid)s, %(lid)s,
            %(first_d)s, %(last_d)s, %(h_days)s,
            %(has_inv)s, %(d_status)s, %(f_method)s,
            %(f_run_id)s, %(lag_days)s, %(note)s, now()
        )
        ON CONFLICT (product_id, location_id) DO UPDATE SET
            first_sales_date = EXCLUDED.first_sales_date,
            last_sales_date  = EXCLUDED.last_sales_date,
            history_days     = EXCLUDED.history_days,
            has_inventory    = EXCLUDED.has_inventory,
            data_status      = EXCLUDED.data_status,
            forecast_method  = EXCLUDED.forecast_method,
            forecast_run_id  = EXCLUDED.forecast_run_id,
            lag_days         = EXCLUDED.lag_days,
            note             = EXCLUDED.note,
            updated_at       = now()
    """

    updated = 0
    for r in rows:
        pid = int(r["product_id"])
        lid = int(r["location_id"])
        key = (pid, lid)
        first_d = _to_date(r["first_sales_date"])
        last_d = _to_date(r["last_sales_date"])
        h_days = int(r["history_days"] or 0)
        has_inv = bool(r["has_inventory"])
        has_fc = bool(r["has_forecast"])

        if last_d is None or h_days == 0:
            data_status = "NO_SALES"
            lag_days: Optional[int] = None
        elif trained_until is not None:
            if last_d >= trained_until:
                data_status = "FRESH"
                lag_days = 0
            else:
                data_status = "LAGGING"
                lag_days = (trained_until - last_d).days
        else:
            data_status = "FRESH"
            lag_days = 0

        if not has_fc or active_run_id is None:
            f_method = "NONE"
            f_run_id: Optional[int] = None
            if key in note_overrides:
                note = note_overrides[key]
            elif last_d is not None and trained_until is not None and last_d > trained_until:
                note = (
                    f"Ngày bán cuối ({last_d.isoformat()}) mới hơn mốc huấn luyện "
                    f"({trained_until.isoformat()}); chờ lần huấn luyện lại."
                )
            else:
                note = r["prev_note"] if r["prev_method"] == "NONE" else None
        else:
            f_run_id = active_run_id
            if key in method_overrides:
                f_method = method_overrides[key]
            elif (
                r["prev_run_id"] is not None
                and int(r["prev_run_id"]) == active_run_id
                and r["prev_method"] in ("LGBM", "LGBM_SUPPLEMENT", "FALLBACK_MEAN7")
            ):
                f_method = str(r["prev_method"])
            elif (str(r["sku_code"]), str(r["store_code"])) in fallback_sku_keys:
                f_method = "FALLBACK_MEAN7"
            else:
                f_method = "LGBM"

            if key in note_overrides:
                note = note_overrides[key]
            elif (
                r["prev_run_id"] is not None
                and int(r["prev_run_id"]) == active_run_id
                and r["prev_method"] == f_method
                and r["prev_note"]
            ):
                note = str(r["prev_note"])
            else:
                note = format_forecast_method_note(
                    f_method, h_days, lag_days, data_status=data_status, last_sales_date=last_d
                )

        _exec_write(
            conn,
            upsert_sql,
            {
                "pid": pid,
                "lid": lid,
                "first_d": first_d,
                "last_d": last_d,
                "h_days": h_days,
                "has_inv": has_inv,
                "d_status": data_status,
                "f_method": f_method,
                "f_run_id": f_run_id,
                "lag_days": lag_days,
                "note": note,
            },
        )
        updated += 1

    return updated


def get_series_state_map(
    conn: Any = None,
    product_id: Optional[int] = None,
    location_id: Optional[int] = None,
) -> Dict[Tuple[int, int], Dict[str, Any]]:
    """Đọc trạng thái series_state (an toàn khi bảng chưa tồn tại)."""
    try:
        rows = _query_rows(
            conn,
            """
            SELECT product_id, location_id, first_sales_date, last_sales_date,
                   history_days, has_inventory, data_status, forecast_method,
                   forecast_run_id, lag_days, note, updated_at
            FROM series_state
            WHERE (%(pid)s::bigint IS NULL OR product_id = %(pid)s::bigint)
              AND (%(lid)s::bigint IS NULL OR location_id = %(lid)s::bigint)
            """,
            {"pid": product_id, "lid": location_id},
        )
    except Exception:
        return {}
    return {(int(r["product_id"]), int(r["location_id"])): r for r in rows}
