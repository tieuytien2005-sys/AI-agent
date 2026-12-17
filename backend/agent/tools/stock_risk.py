import datetime as dt
import math
import re
import unicodedata
from typing import Optional, Union, Dict, Any, List, Tuple
from backend.core.business_date import resolve_business_date
from backend.core.database import execute_sql
from backend.core.lead_time import resolve_order_option
from backend.core.settings import get_setting
from backend.core.validators import resolve_sku_and_location
from backend.core.vn_format import format_vn_number


def _fmt_days(val: float) -> str:
    return (format_vn_number(val, 0) if float(val).is_integer() else format_vn_number(val, 1)) or str(val)


def classify_stock_risk(
    net_inventory: float,
    on_hand: float,
    reorder_point: float,
    days_of_cover: float,
    safety_days: float,
    avg_demand: float,
    max_stock_days: float = 60.0,
    order_up_to: Optional[float] = None,
    raw_avg_demand: Optional[float] = None,
    excess_days_medium: Optional[float] = None,
    excess_days_high: Optional[float] = None,
) -> tuple[str, str]:
    """Quy tắc xếp mức rủi ro tồn kho dùng chung cho get_stock_risk và kiểm tra lại trước khi lập phiếu (A4, Fix 14)."""
    med_mult = float(get_setting("alerts.medium_rop_multiplier"))
    warn_mult = float(get_setting("alerts.warning_rop_multiplier"))
    if net_inventory <= reorder_point or days_of_cover < 2.0:
        return "HIGH", "SHORTAGE"
    if net_inventory <= reorder_point * med_mult or days_of_cover <= safety_days:
        return "MEDIUM", "SHORTAGE"
    if net_inventory <= reorder_point * warn_mult:
        return "LOW", "SHORTAGE"

    med_days = float(get_setting("alerts.excess_medium_days") if excess_days_medium is None else excess_days_medium)
    high_days = float(get_setting("alerts.excess_high_days") if excess_days_high is None else excess_days_high)
    eff_avg = float(avg_demand if raw_avg_demand is None else raw_avg_demand)
    if eff_avg <= 0:
        return ("HIGH", "EXCESS") if net_inventory > 0 else ("NONE", "NONE")

    dos = float(net_inventory) / eff_avg
    if order_up_to is not None and float(net_inventory) > float(order_up_to):
        if dos > high_days:
            return "HIGH", "EXCESS"
        if dos > med_days:
            return "MEDIUM", "EXCESS"
    return "NONE", "NONE"


def _build_risk_reason(
    risk_level: str,
    net_inventory: int,
    reorder_point: float,
    days_of_cover: float,
    safety_days: float,
    risk_type: str = "SHORTAGE",
    days_of_supply: Optional[float] = None,
    order_up_to: Optional[float] = None,
    zero_demand: bool = False,
    excess_days_medium: Optional[float] = None,
    excess_days_high: Optional[float] = None,
) -> Optional[Dict[str, str]]:
    if risk_type == "EXCESS":
        net_txt = format_vn_number(net_inventory, 0) or str(net_inventory)
        if zero_demand:
            return {
                "code": "DOS_GT_HIGH",
                "text": f"Dư: tổng tồn {net_txt} đv, không có nhu cầu dự báo trong 28 ngày",
            }
        med_days = float(get_setting("alerts.excess_medium_days") if excess_days_medium is None else excess_days_medium)
        high_days = float(get_setting("alerts.excess_high_days") if excess_days_high is None else excess_days_high)
        is_high = risk_level == "HIGH"
        thresh = int(high_days) if is_high else int(med_days)
        dos_txt = _fmt_days(days_of_supply) if days_of_supply is not None else "∞"
        out_txt = format_vn_number(order_up_to if order_up_to is not None else 0.0, 1) or "0,0"
        return {
            "code": "DOS_GT_HIGH" if is_high else "DOS_GT_MEDIUM",
            "text": f"Dư: tổng tồn {net_txt} đv đủ bán {dos_txt} ngày (> {thresh} ngày), vượt mức cần có {out_txt} đv",
        }

    sd_txt = str(int(safety_days)) if float(safety_days).is_integer() else (format_vn_number(safety_days, 1) or str(safety_days))
    rop_txt = format_vn_number(reorder_point, 1) or str(reorder_point)
    cov_txt = format_vn_number(days_of_cover, 1) or str(days_of_cover)

    if risk_level == "HIGH":
        if net_inventory <= reorder_point:
            extra = f" và tồn tại kho chỉ đủ {cov_txt} ngày (< 2 ngày)" if days_of_cover < 2.0 else ""
            return {
                "code": "NET_LE_ROP",
                "text": f"Cao vì tổng tồn {net_inventory} ≤ điểm đặt hàng lại {rop_txt}{extra}",
            }
        return {
            "code": "DAYS_LT_2",
            "text": f"Cao vì tồn tại kho chỉ đủ {cov_txt} ngày (< 2 ngày); tổng tồn {net_inventory} vẫn trên ROP ({rop_txt})",
        }

    if risk_level == "MEDIUM":
        med_mult = float(get_setting("alerts.medium_rop_multiplier"))
        rop_m = round(reorder_point * med_mult, 1)
        if net_inventory <= reorder_point * med_mult:
            mult_txt = format_vn_number(med_mult, 1) or str(med_mult)
            return {
                "code": "NET_LE_1_3_ROP",
                "text": f"Trung bình vì tổng tồn {net_inventory} ≤ {mult_txt} × ROP ({format_vn_number(rop_m, 1)})",
            }
        return {
            "code": "DAYS_OF_COVER",
            "text": f"Trung bình vì tồn tại kho chỉ đủ {cov_txt} ngày (≤ {sd_txt} ngày an toàn); tổng tồn {net_inventory} vẫn trên ROP ({rop_txt})",
        }

    if risk_level == "LOW":
        warn_mult = float(get_setting("alerts.warning_rop_multiplier"))
        rop_w = round(reorder_point * warn_mult, 1)
        mult_txt = format_vn_number(warn_mult, 1) or str(warn_mult)
        return {
            "code": "NET_LE_1_5_ROP",
            "text": f"Thấp vì tổng tồn {net_inventory} ≤ {mult_txt} × ROP ({format_vn_number(rop_w, 1)})",
        }

    return None


def _strip_accents_lower(text: str) -> str:
    s = (text or "").replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", s)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn").lower()


def _parse_store_risk_filters_from_prompt(prompt: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Tách bộ lọc (location, alert_type, risk_level) từ câu hỏi người dùng (có dấu hoặc không dấu)."""
    raw = (prompt or "").strip()
    if not raw:
        return None, None, None
    m_loc = re.search(r"(?<![A-Za-z0-9_])([A-Z]{2,6})_(\d+)(?!_\d)\b", raw) or re.search(
        r"\b(CA|TX|WI|HCM)[\s_-]?(\d+)\b", raw, re.IGNORECASE
    )
    loc = f"{m_loc.group(1).upper()}_{m_loc.group(2)}" if m_loc else None

    norm = _strip_accents_lower(raw)
    alert_type: Optional[str] = None
    if any(k in norm for k in ("du hang", "ton du", "thua hang", "du thua", "excess")):
        alert_type = "EXCESS"
    elif any(k in norm for k in ("thieu hang", "dut hang", "het hang", "thieu hut", "shortage", "lap phieu", "tao phieu", "de xuat")):
        alert_type = "SHORTAGE"

    risk_level: Optional[str] = None
    if re.search(r"\b(?:cao|high|khan\s+cap|nghiem\s+trong)\b", norm):
        risk_level = "HIGH"
    elif re.search(r"\b(?:trung\s+binh|medium)\b", norm):
        risk_level = "MEDIUM"
    elif re.search(r"\b(?:thap|low)\b", norm):
        risk_level = "LOW"
    return loc, alert_type, risk_level


def _resolve_optional_location_code(location_id: Optional[Union[int, str]]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    raw_l = "" if location_id is None else str(location_id).strip()
    if not raw_l:
        return None, None
    norm_l = re.sub(r"^([A-Z]{2,6})[\s_-]?(\d+)$", r"\1_\2", raw_l, flags=re.IGNORECASE).upper()
    rows = execute_sql(
        """SELECT id, code
           FROM locations
           WHERE id::text = %(l)s OR UPPER(code) = UPPER(%(l)s) OR UPPER(code) = %(nl)s
           LIMIT 1""",
        {"l": raw_l, "nl": norm_l},
    )
    if not rows:
        valid_rows = execute_sql("SELECT code FROM locations ORDER BY id ASC", {})
        valid_locs = [str(r["code"]) for r in valid_rows]
        return (
            {
                "error": "LOCATION_NOT_FOUND",
                "location_id": raw_l,
                "valid_locations": valid_locs,
                "message": f"Không tìm thấy cửa hàng '{raw_l}'. Cửa hàng hợp lệ: {', '.join(valid_locs)}.",
            },
            None,
        )
    return None, str(rows[0]["code"])


def _get_store_stock_risk_summary(
    location_id: Optional[Union[int, str]] = None,
    as_of_date: Optional[str] = None,
    risk_level: Optional[str] = None,
    alert_type: Optional[str] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """4G (G2): Trả danh sách mặt hàng đang có cảnh báo từ đúng nguồn Sổ cái tồn kho (chỉ đọc)."""
    from backend.routers.dashboard import get_dashboard_series_data

    if isinstance(context, dict) and context.get("business_date"):
        ref_date = resolve_business_date(context)
    elif as_of_date:
        ref_date = dt.date.fromisoformat(str(as_of_date)[:10])
    else:
        ref_date = resolve_business_date(context)

    user_prompt = str(context.get("user_prompt") or "").strip() if isinstance(context, dict) else ""
    if user_prompt:
        p_loc, p_type, p_level = _parse_store_risk_filters_from_prompt(user_prompt)
        eff_loc_raw: Optional[Union[int, str]] = p_loc
        eff_type = p_type
        eff_level = p_level
    else:
        eff_loc_raw = location_id
        raw_t = str(alert_type or "").strip().upper()
        eff_type = raw_t if raw_t in ("SHORTAGE", "EXCESS") else None
        raw_l = str(risk_level or "").strip().upper()
        eff_level = raw_l if raw_l in ("HIGH", "MEDIUM", "LOW") else None

    loc_err, store_code = _resolve_optional_location_code(eff_loc_raw)
    if loc_err is not None:
        return loc_err

    series = get_dashboard_series_data(location=store_code, scope="ALERTS")
    raw_items: List[Dict[str, Any]] = list(series.get("items") or [])

    filtered: List[Dict[str, Any]] = []
    for it in raw_items:
        it_type = str(it.get("alert_type") or "").upper()
        it_level = str(it.get("risk_level") or "").upper()
        if it_type not in ("SHORTAGE", "EXCESS"):
            continue
        if eff_type and it_type != eff_type:
            continue
        if eff_level and it_level != eff_level:
            continue
        is_excess = it_type == "EXCESS"
        days_val = it.get("days_of_supply") if is_excess else it.get("days_of_cover")
        if is_excess:
            days_disp = it.get("days_of_supply_display") or (
                _fmt_days(float(days_val)) if days_val is not None else "∞"
            )
        else:
            days_disp = format_vn_number(days_val, 1) if days_val is not None else "—"
        filtered.append(
            {
                "product_id": it.get("product_id"),
                "location_id": it.get("location_id"),
                "sku_code": str(it.get("sku_code") or ""),
                "store_code": str(it.get("store_code") or ""),
                "alert_type": it_type,
                "risk_level": it_level,
                "on_hand": it.get("on_hand"),
                "on_order": it.get("on_order"),
                "net_inventory": it.get("net_inventory"),
                "reorder_point": it.get("reorder_point"),
                "reorder_point_display": format_vn_number(it.get("reorder_point"), 1)
                if it.get("reorder_point") is not None
                else None,
                "days_of_cover": it.get("days_of_cover"),
                "days_of_supply": it.get("days_of_supply"),
                "days_of_supply_display": it.get("days_of_supply_display"),
                "days_display": days_disp,
                "_sort_days": float(days_val) if days_val is not None else 999999.0,
            }
        )

    risk_weight = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "NONE": 3}
    filtered.sort(
        key=lambda x: (
            risk_weight.get(x["risk_level"], 9),
            0 if x["alert_type"] == "SHORTAGE" else 1,
            x["_sort_days"],
            x["sku_code"],
            x["store_code"],
        )
    )
    for x in filtered:
        x.pop("_sort_days", None)

    return {
        "mode": "STORE_STOCK_RISK_LIST",
        "business_date": str(ref_date),
        "location": store_code,
        "alert_type": eff_type,
        "risk_level": eff_level,
        "total": len(filtered),
        "displayed_count": min(len(filtered), 10),
        "remaining_count": max(0, len(filtered) - 10),
        "items": filtered,
    }


def get_stock_risk(
    product_id: Optional[Union[int, str]] = None,
    location_id: Optional[Union[int, str]] = None,
    as_of_date: Optional[str] = None,
    risk_level: Optional[str] = None,
    alert_type: Optional[str] = None,
    context: Optional[Dict[str, Any]] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Xác định rủi ro tồn kho (thiếu hàng hoặc dư hàng):
    - Có product_id: tính chi tiết cho 1 SKU tại kho theo phương án khuyến nghị từ resolve_order_option().
    - Không có product_id (4G G2): trả danh sách các mặt hàng đang có cảnh báo từ Sổ cái tồn kho, lọc theo cửa hàng/loại/mức.
    """
    if product_id is None or str(product_id).strip() == "":
        return _get_store_stock_risk_summary(
            location_id=location_id,
            as_of_date=as_of_date,
            risk_level=risk_level,
            alert_type=alert_type,
            context=context,
        )
    scan_cache = context.get("_scan_cache") if isinstance(context, dict) else None
    cached_pair = (
        scan_cache["pairs"].get((int(product_id), int(location_id)))
        if isinstance(scan_cache, dict) and isinstance(product_id, int) and isinstance(location_id, int)
        else None
    )
    if cached_pair is not None:
        p_id = int(product_id)
        l_id = int(location_id)
        sku_code = str(cached_pair["sku_code"])
        store_code = str(cached_pair["store_code"])
        loc_resolved = None
    else:
        err, resolved = resolve_sku_and_location(product_id, location_id, allow_auto_single=True)
        if err is not None:
            return err
        p_id = resolved["product_id"]
        l_id = resolved["location_id"]
        sku_code = resolved["sku_code"]
        store_code = resolved["store_code"]
        loc_resolved = resolved.get("location_resolved")

    # Ngày nghiệp vụ: ưu tiên context['business_date'] (từ orchestrator), bỏ qua giá trị mô hình đoán
    if isinstance(context, dict) and context.get("business_date"):
        ref_date = resolve_business_date(context)
    elif as_of_date:
        ref_date = dt.date.fromisoformat(str(as_of_date)[:10])
    else:
        ref_date = resolve_business_date(context)

    resolved_opt = resolve_order_option(
        product_id=p_id,
        location_id=l_id,
        business_date=ref_date,
        scan_cache=scan_cache,
    )
    if isinstance(resolved_opt, dict) and "error" in resolved_opt:
        return resolved_opt
    inputs = resolved_opt["plan_inputs"]
    plan = resolved_opt["order_plan"]

    on_hand = int(inputs["on_hand"])
    on_order = int(inputs["on_order"])
    net_inventory = int(inputs["net_inventory"])
    safety_days = float(inputs["safety_days"])
    target_cover_days = float(inputs["target_cover_days"])
    max_stock_days = float(inputs["max_stock_days"])
    avg_demand = float(inputs["avg_demand"])
    forecast_28d_total = float(inputs["forecast_28d_total"])
    use_mean = bool(inputs["use_mean"])
    run_id = inputs["target_run_id"]
    days_of_cover = float(inputs["days_of_cover"])

    lead_time_source = resolved_opt["lead_time_source"]
    lead_time_days = int(resolved_opt["lead_time_days"])
    safety_stock = plan["safety_stock"]
    safety_stock_cover = plan["safety_stock_cover"]
    reorder_point = plan["reorder_point"]
    order_up_to = plan["order_up_to"]
    mean_total_lead = plan["mean_total_lead"]

    raw_avg_demand = float(inputs.get("raw_avg_demand", avg_demand))
    zero_demand = raw_avg_demand <= 0
    days_of_supply: Optional[float] = None if zero_demand else round(net_inventory / raw_avg_demand, 1)
    days_of_supply_display = (
        ("∞" if net_inventory > 0 else "0")
        if zero_demand
        else _fmt_days(days_of_supply)
    )

    # Cảnh báo rủi ro dựa trên tổng tồn (net_inventory) hoặc tồn thực tế tại chỗ (days_of_cover)
    risk_level, risk_type = classify_stock_risk(
        net_inventory=net_inventory,
        on_hand=on_hand,
        reorder_point=reorder_point,
        days_of_cover=days_of_cover,
        safety_days=safety_days,
        avg_demand=avg_demand,
        max_stock_days=max_stock_days,
        order_up_to=order_up_to,
        raw_avg_demand=raw_avg_demand,
    )

    risk_reason = _build_risk_reason(
        risk_level,
        net_inventory,
        reorder_point,
        days_of_cover,
        safety_days,
        risk_type=risk_type,
        days_of_supply=days_of_supply,
        order_up_to=order_up_to,
        zero_demand=zero_demand,
    )
    days_until_out = max(0, math.floor(days_of_cover))
    projected_stockout_date = str(ref_date + dt.timedelta(days=days_until_out))

    excess_qty = max(0, math.floor(net_inventory - order_up_to)) if risk_type == "EXCESS" else 0
    reduce_qty = min(excess_qty, on_order) if (risk_type == "EXCESS" and on_order > 0) else 0
    suggested_action: Optional[str] = None
    if risk_type == "EXCESS":
        if on_order > 0:
            giam_txt = format_vn_number(reduce_qty, 0) or str(reduce_qty)
            if days_of_cover <= lead_time_days + safety_days:
                cov_txt = format_vn_number(days_of_cover, 1) or str(days_of_cover)
                suggested_action = (
                    f"cân nhắc giảm {giam_txt} đv của đơn đang về; "
                    f"không nên hoãn cả đơn vì tồn tại kho chỉ đủ {cov_txt} ngày"
                )
            else:
                suggested_action = f"cân nhắc hoãn đơn đang về hoặc giảm {giam_txt} đv"
        else:
            suggested_action = "không đặt thêm; cân nhắc khuyến mãi hoặc điều chuyển"

    # A8: Bỏ quy tắc tối thiểu 1; khi HIGH/MEDIUM mà recommended_qty = 0 thì ghi rõ qty_note
    qty_note: Optional[str] = None
    if risk_type == "EXCESS":
        recommended_qty = 0
        recommendation = f"CẢNH BÁO DƯ HÀNG: {suggested_action}."
    elif risk_level in ("HIGH", "MEDIUM"):
        recommended_qty = max(0, int(plan["recommended_qty"]))
        if recommended_qty == 0:
            qty_note = (
                f"Không cần đặt thêm: tổng tồn {format_vn_number(net_inventory, 0)} ≥ mức đặt lên tới {format_vn_number(order_up_to, 1)}. "
                f"Rủi ro do tồn tại kho chỉ đủ {format_vn_number(days_of_cover, 1)} ngày, "
                f"cần kiểm tra ngày về của {format_vn_number(on_order, 0)} đv đang về."
            )
            recommendation = qty_note
        else:
            tc_txt = str(int(target_cover_days)) if float(target_cover_days).is_integer() else (format_vn_number(target_cover_days, 1) or str(target_cover_days))
            recommendation = f"CẦN ĐẶT HÀNG GẤP: thiếu hụt ước tính {format_vn_number(recommended_qty, 0)} pcs để đảm bảo cover {tc_txt} ngày."
    else:
        recommended_qty = 0
        recommendation = "Mức tồn kho nằm trong ngưỡng an toàn."

    recommended_option_summary: Optional[Dict[str, Any]] = (
        None
        if resolved_opt.get("all_blocked")
        else {
            "option_type": resolved_opt["option_type"],
            "recommendation_basis": resolved_opt["recommendation_basis"],
            "supplier_id": resolved_opt["supplier_id"],
            "supplier_code": resolved_opt["supplier_code"],
            "supplier_name": resolved_opt["supplier_name"],
            "quote_id": resolved_opt["quote_id"],
            "lead_time_days": lead_time_days,
            "unit_price": resolved_opt["unit_price"],
            "total_value": resolved_opt["total_value"],
            "currency": resolved_opt.get("currency", "USD"),
            "qty": resolved_opt.get("qty"),
            "recommended_qty": recommended_qty,
            "expected_delivery_date": resolved_opt.get("expected_delivery_date"),
            "score": resolved_opt["score"],
        }
    )

    avg_rounded = round(avg_demand, 2)
    fc_total_rounded = round(forecast_28d_total, 1)
    safety_days_val: Union[int, float] = int(safety_days) if float(safety_days).is_integer() else safety_days
    res: Dict[str, Any] = {
        "product_id": p_id,
        "location_id": l_id,
        "sku_code": sku_code,
        "store_code": store_code,
        "on_hand": on_hand,
        "on_hand_display": format_vn_number(on_hand, 1),
        "on_order": on_order,
        "on_order_display": format_vn_number(on_order, 1),
        "net_inventory": net_inventory,
        "net_inventory_display": format_vn_number(net_inventory, 1),
        "lead_time_days": lead_time_days,
        "lead_time_source": lead_time_source,
        "recommended_option": recommended_option_summary,
        "default_supplier": resolved_opt["default_supplier"],
        "mean_total_lead": mean_total_lead,
        "mean_total_lead_display": format_vn_number(mean_total_lead, 1),
        "safety_days": safety_days_val,
        "demand_basis": "MEAN" if use_mean else "P50_LEGACY",
        "avg_daily_demand_28d": avg_rounded,
        "avg_daily_demand_28d_display": format_vn_number(avg_rounded, 1),
        "safety_stock": safety_stock,
        "safety_stock_display": format_vn_number(safety_stock, 1),
        "safety_stock_cover": safety_stock_cover,
        "safety_stock_cover_display": format_vn_number(safety_stock_cover, 1),
        "safety_stock_basis": plan["safety_stock_basis"],
        "reorder_point": reorder_point,
        "reorder_point_display": format_vn_number(reorder_point, 1),
        "order_up_to": order_up_to,
        "order_up_to_display": format_vn_number(order_up_to, 1),
        "target_cover_days": target_cover_days,
        "days_of_cover": days_of_cover,
        "days_of_cover_display": format_vn_number(days_of_cover, 1),
        "days_of_supply": days_of_supply,
        "days_of_supply_display": days_of_supply_display,
        "excess_qty": excess_qty,
        "reduce_qty": reduce_qty,
        "suggested_action": suggested_action,
        "risk_level": risk_level,
        "risk_type": risk_type,
        "risk_reason": risk_reason,
        "business_date": str(ref_date),
        "projected_stockout_date": projected_stockout_date,
        "forecast_28d_total": fc_total_rounded,
        "forecast_28d_total_display": format_vn_number(fc_total_rounded, 1),
        "forecast_run_id": run_id,
        "forecast_method": inputs.get("forecast_method") or "LGBM",
        "data_status": inputs.get("data_status"),
        "history_days": inputs.get("history_days"),
        "lag_days": inputs.get("lag_days"),
        "forecast_method_note": inputs.get("forecast_method_note"),
        "recommended_qty": recommended_qty,
        "recommended_qty_display": format_vn_number(recommended_qty, 1),
        "qty_note": qty_note,
        "recommendation": recommendation,
    }
    if loc_resolved == "auto_single":
        res["location_resolved"] = "auto_single"
        res["location_note"] = f"{sku_code} chỉ bán ở {store_code}."

    if isinstance(context, dict):
        rt = context.setdefault("risk_targets", {})
        if isinstance(rt, dict):
            rt[(p_id, l_id)] = res
        elif isinstance(rt, set):
            rt.add((p_id, l_id))
        elif isinstance(rt, list) and (p_id, l_id) not in rt:
            rt.append((p_id, l_id))
    return res
