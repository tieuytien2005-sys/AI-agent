"""API Dashboard theo cửa hàng và phạm vi hiển thị (S4): store-summary & series."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Query

from backend.core.business_date import get_active_forecast_run
from backend.core.database import execute_sql
from backend.core.security import get_current_user
from backend.core.settings import get_current_settings_version, get_settings_snapshot
from backend.core.vn_format import format_vn_number
from backend.routers.alerts import get_alerts_settings_version

router = APIRouter(prefix="/api/dashboard", tags=["Dashboard"])


def _parse_details(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _fmt_days(val: float) -> str:
    return (format_vn_number(val, 0) if float(val).is_integer() else format_vn_number(val, 1)) or str(val)


@router.get("/store-summary", summary="Tổng hợp SKU, cảnh báo và trạng thái chuỗi theo từng cửa hàng")
def get_store_summary(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    loc_rows = execute_sql("SELECT id, code, name FROM locations ORDER BY code ASC", {})
    inv_rows = execute_sql(
        """SELECT il.location_id, COUNT(*)::int AS sku_count
           FROM inventory_levels il
           JOIN products p ON p.id = il.product_id
           WHERE p.is_active = TRUE
           GROUP BY il.location_id""",
        {},
    )
    inv_by_loc = {int(r["location_id"]): int(r["sku_count"]) for r in inv_rows}

    alert_rows = execute_sql(
        """SELECT sa.location_id, sa.alert_type, sa.severity, COUNT(*)::int AS cnt
           FROM stock_alerts sa
           JOIN products p ON p.id = sa.product_id
           WHERE sa.status = 'OPEN' AND p.is_active = TRUE
           GROUP BY sa.location_id, sa.alert_type, sa.severity""",
        {},
    )
    alerts_by_loc: Dict[int, Dict[str, int]] = {}
    for r in alert_rows:
        lid = int(r["location_id"])
        bucket = alerts_by_loc.setdefault(
            lid,
            {"HIGH": 0, "MEDIUM": 0, "LOW": 0, "EXCESS": 0, "EXCESS_HIGH": 0, "EXCESS_MEDIUM": 0},
        )
        atype = str(r["alert_type"]).upper()
        sev = str(r["severity"]).upper()
        cnt = int(r["cnt"])
        if atype == "EXCESS":
            bucket["EXCESS"] += cnt
            if sev == "HIGH":
                bucket["EXCESS_HIGH"] += cnt
            elif sev == "MEDIUM":
                bucket["EXCESS_MEDIUM"] += cnt
        elif sev in ("HIGH", "MEDIUM", "LOW"):
            bucket[sev] += cnt

    ss_rows = execute_sql(
        """SELECT ss.location_id,
                  COUNT(*)::int AS total_series,
                  COUNT(*) FILTER (WHERE ss.forecast_method = 'FALLBACK_MEAN7')::int AS simple_forecast_count,
                  COUNT(*) FILTER (WHERE ss.forecast_method = 'LGBM_SUPPLEMENT')::int AS new_product_count,
                  COUNT(*) FILTER (WHERE ss.data_status = 'LAGGING')::int AS lagging_count,
                  COUNT(*) FILTER (WHERE ss.has_inventory = FALSE)::int AS no_inventory_count,
                  COUNT(*) FILTER (WHERE ss.forecast_method = 'FALLBACK_MEAN7' OR ss.has_inventory = FALSE)::int AS special_state_count
           FROM series_state ss
           JOIN products p ON p.id = ss.product_id
           WHERE p.is_active = TRUE
           GROUP BY ss.location_id""",
        {},
    )
    ss_by_loc = {int(r["location_id"]): r for r in ss_rows}

    stores: List[Dict[str, Any]] = []
    totals = {
        "sku_count": 0,
        "total_series": 0,
        "high_count": 0,
        "medium_count": 0,
        "low_count": 0,
        "excess_count": 0,
        "excess_high_count": 0,
        "excess_medium_count": 0,
        "alerts_total": 0,
        "simple_forecast_count": 0,
        "new_product_count": 0,
        "lagging_count": 0,
        "no_inventory_count": 0,
        "special_state_count": 0,
    }

    for loc in loc_rows:
        lid = int(loc["id"])
        ab = alerts_by_loc.get(lid, {})
        ss = ss_by_loc.get(lid, {})
        sku_cnt = inv_by_loc.get(lid, 0)
        tot_ser = int(ss.get("total_series") or sku_cnt)
        h_cnt = int(ab.get("HIGH") or 0)
        m_cnt = int(ab.get("MEDIUM") or 0)
        l_cnt = int(ab.get("LOW") or 0)
        ex_cnt = int(ab.get("EXCESS") or 0)
        ex_h = int(ab.get("EXCESS_HIGH") or 0)
        ex_m = int(ab.get("EXCESS_MEDIUM") or 0)
        al_tot = h_cnt + m_cnt + l_cnt + ex_cnt
        simp_cnt = int(ss.get("simple_forecast_count") or 0)
        new_cnt = int(ss.get("new_product_count") or 0)
        lag_cnt = int(ss.get("lagging_count") or 0)
        no_inv_cnt = int(ss.get("no_inventory_count") or 0)
        spec_cnt = int(ss.get("special_state_count") or 0)

        entry = {
            "location_id": lid,
            "store_code": str(loc["code"]),
            "store_name": str(loc["name"]),
            "sku_count": sku_cnt,
            "total_series": tot_ser,
            "high_count": h_cnt,
            "medium_count": m_cnt,
            "low_count": l_cnt,
            "excess_count": ex_cnt,
            "excess_high_count": ex_h,
            "excess_medium_count": ex_m,
            "alerts_total": al_tot,
            "simple_forecast_count": simp_cnt,
            "new_product_count": new_cnt,
            "lagging_count": lag_cnt,
            "no_inventory_count": no_inv_cnt,
            "special_state_count": spec_cnt,
        }
        stores.append(entry)
        for k in totals:
            totals[k] += entry[k]

    snap = get_settings_snapshot()
    return {
        "stores": stores,
        "totals": totals,
        "display_defaults": {
            "dashboard_default_store": snap.get("display.dashboard_default_store"),
            "dashboard_default_scope": snap.get("display.dashboard_default_scope", "ALERTS"),
            "default_forecast_horizon": int(snap.get("display.default_forecast_horizon", 7)),
        },
        "thresholds": {
            "excess_medium_days": int(snap.get("alerts.excess_medium_days", 56)),
            "excess_high_days": int(snap.get("alerts.excess_high_days", 90)),
            "medium_rop_multiplier": float(snap.get("alerts.medium_rop_multiplier", 1.3)),
            "warning_rop_multiplier": float(snap.get("alerts.warning_rop_multiplier", 1.5)),
        },
        "alerts_settings_version": get_alerts_settings_version(),
        "current_settings_version": get_current_settings_version(),
    }


def get_dashboard_series_data(
    location: Optional[str] = None,
    scope: str = "ALERTS",
) -> Dict[str, Any]:
    """Hàm chỉ đọc dùng chung cho API /api/dashboard/series và công cụ get_stock_risk theo cửa hàng (4G G2)."""
    eff_scope = (scope or "ALERTS").strip().upper()
    if eff_scope not in ("ALERTS", "ALL"):
        eff_scope = "ALERTS"
    loc_filter = location.strip() if isinstance(location, str) and location.strip() else None

    active_run = get_active_forecast_run()
    active_rid = int(active_run["id"]) if active_run else None

    rows = execute_sql(
        """WITH base_pairs AS (
               SELECT product_id, location_id FROM series_state
               UNION
               SELECT product_id, location_id FROM inventory_levels
               UNION
               SELECT product_id, location_id FROM stock_alerts WHERE status = 'OPEN'
           ),
           open_alerts AS (
               SELECT DISTINCT ON (product_id, location_id)
                      id AS alert_id, product_id, location_id,
                      alert_type, severity, status, projected_date,
                      detected_at, details, settings_version
               FROM stock_alerts
               WHERE status = 'OPEN'
               ORDER BY product_id, location_id, id DESC
           ),
           fc_avg AS (
               SELECT product_id, location_id,
                      AVG(COALESCE(mean, p50))::float AS avg_daily_demand
               FROM demand_forecasts
               WHERE %(rid)s::bigint IS NOT NULL AND run_id = %(rid)s::bigint
               GROUP BY product_id, location_id
           )
           SELECT bp.product_id, bp.location_id,
                  p.sku_code, p.name AS product_name, p.category,
                  l.code AS store_code, l.name AS store_name,
                  il.on_hand, il.on_order,
                  (il.product_id IS NOT NULL) AS inv_present,
                  oa.alert_id, oa.alert_type, oa.severity, oa.status AS alert_status,
                  oa.projected_date, oa.detected_at, oa.details, oa.settings_version,
                  ss.forecast_method, ss.data_status, ss.has_inventory AS ss_has_inventory,
                  ss.history_days, ss.lag_days, ss.note AS series_note,
                  fa.avg_daily_demand
           FROM base_pairs bp
           JOIN products p ON p.id = bp.product_id
           JOIN locations l ON l.id = bp.location_id
           LEFT JOIN inventory_levels il ON il.product_id = bp.product_id AND il.location_id = bp.location_id
           LEFT JOIN open_alerts oa ON oa.product_id = bp.product_id AND oa.location_id = bp.location_id
           LEFT JOIN series_state ss ON ss.product_id = bp.product_id AND ss.location_id = bp.location_id
           LEFT JOIN fc_avg fa ON fa.product_id = bp.product_id AND fa.location_id = bp.location_id
           WHERE p.is_active = TRUE
             AND (%(loc)s::text IS NULL OR l.code = %(loc)s)
             AND (%(scope)s = 'ALL' OR oa.alert_id IS NOT NULL)
           ORDER BY p.sku_code ASC, l.code ASC""",
        {"rid": active_rid, "loc": loc_filter, "scope": eff_scope},
    )

    risk_weight = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "NONE": 3}
    items: List[Dict[str, Any]] = []
    for r in rows:
        has_alert = r.get("alert_id") is not None
        det = _parse_details(r.get("details")) if has_alert else {}
        has_inv = bool(r["inv_present"]) if r.get("inv_present") is not None else bool(r.get("ss_has_inventory"))
        on_hand = int(r["on_hand"]) if r.get("on_hand") is not None else (int(det["on_hand"]) if det.get("on_hand") is not None else None)
        on_order = int(r["on_order"]) if r.get("on_order") is not None else (int(det["on_order"]) if det.get("on_order") is not None else None)
        net_inv = (
            int(det["net_inventory"])
            if det.get("net_inventory") is not None
            else ((on_hand + (on_order or 0)) if on_hand is not None else None)
        )

        avg_d = det.get("avg_daily_demand")
        if avg_d is None and r.get("avg_daily_demand") is not None:
            avg_d = round(float(r["avg_daily_demand"]), 2)

        days_of_cover = det.get("days_of_cover")
        days_of_supply = det.get("days_of_supply")
        days_of_supply_display = det.get("days_of_supply_display")
        if not has_alert and has_inv and on_hand is not None and avg_d is not None:
            if float(avg_d) > 0:
                days_of_cover = round(on_hand / max(float(avg_d), 0.05), 1)
                days_of_supply = round((net_inv if net_inv is not None else on_hand) / float(avg_d), 1)
                days_of_supply_display = _fmt_days(days_of_supply)
            else:
                days_of_cover = 999.0 if on_hand > 0 else 0.0
                days_of_supply = None
                days_of_supply_display = "∞" if (net_inv or 0) > 0 else "0"

        risk_level = str(r["severity"]).upper() if has_alert and r.get("severity") else "NONE"
        alert_type = str(r["alert_type"]).upper() if has_alert and r.get("alert_type") else "NONE"

        items.append(
            {
                "id": int(r["alert_id"]) if has_alert else -(int(r["product_id"]) * 100000 + int(r["location_id"])),
                "alert_id": int(r["alert_id"]) if has_alert else None,
                "product_id": int(r["product_id"]),
                "location_id": int(r["location_id"]),
                "sku_code": str(r["sku_code"]),
                "product_name": r.get("product_name"),
                "category": r.get("category"),
                "store_code": str(r["store_code"]),
                "location_code": str(r["store_code"]),
                "store_name": r.get("store_name"),
                "alert_type": alert_type,
                "risk_level": risk_level,
                "status": str(r["alert_status"]) if has_alert else "SAFE",
                "settings_version": int(r["settings_version"]) if has_alert and r.get("settings_version") is not None else None,
                "on_hand": on_hand,
                "on_order": on_order,
                "net_inventory": net_inv,
                "reorder_point": det.get("reorder_point"),
                "order_up_to": det.get("order_up_to"),
                "safety_stock": det.get("safety_stock"),
                "safety_days": det.get("safety_days"),
                "mean_total_lead": det.get("mean_total_lead"),
                "lead_time_days": det.get("lead_time_days"),
                "lead_time_source": det.get("lead_time_source"),
                "recommended_option": det.get("recommended_option"),
                "default_supplier": det.get("default_supplier"),
                "recommended_qty": det.get("recommended_qty"),
                "days_of_cover": days_of_cover,
                "days_of_supply": days_of_supply,
                "days_of_supply_display": days_of_supply_display,
                "excess_qty": det.get("excess_qty", 0),
                "suggested_action": det.get("suggested_action"),
                "risk_reason": det.get("risk_reason"),
                "qty_note": det.get("qty_note"),
                "avg_daily_demand": avg_d,
                "projected_date": str(r["projected_date"]) if r.get("projected_date") is not None else None,
                "forecast_method": str(r["forecast_method"]) if r.get("forecast_method") else "LGBM",
                "data_status": r.get("data_status"),
                "has_inventory": has_inv,
                "history_days": int(r["history_days"]) if r.get("history_days") is not None else None,
                "lag_days": int(r["lag_days"]) if r.get("lag_days") is not None else None,
                "series_note": r.get("series_note"),
            }
        )

    items.sort(
        key=lambda x: (
            risk_weight.get(x["risk_level"], 9),
            0 if x["alert_type"] == "SHORTAGE" else (1 if x["alert_type"] == "EXCESS" else 2),
            x["days_of_cover"] if x["days_of_cover"] is not None else 999999.0,
            x["sku_code"],
            x["store_code"],
        )
    )

    return {
        "scope": eff_scope,
        "location": loc_filter,
        "total": len(items),
        "items": items,
        "alerts_settings_version": get_alerts_settings_version(),
        "current_settings_version": get_current_settings_version(),
    }


@router.get("/series", summary="Danh sách chuỗi SKU trên Dashboard (chỉ cảnh báo hoặc tất cả chuỗi kể cả An toàn)")
def list_dashboard_series(
    location: Optional[str] = Query(None, description="Mã cửa hàng (bỏ trống = tất cả cửa hàng)"),
    scope: str = Query("ALERTS", description="Phạm vi: ALERTS | ALL"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    return get_dashboard_series_data(location=location, scope=scope)
