import datetime as dt
import json
import logging
import math
import re
from typing import List, Dict, Any, Optional, Union
from backend.agent.tools.supplier_quotes import reprice_quote_for_qty
from backend.core.business_date import compute_total_interval, get_active_forecast_run, q_ratio, resolve_business_date
from backend.core.database import get_db, execute_sql, text
from backend.core.lead_time import resolve_lead_time, resolve_order_option
from backend.core.settings import get_current_settings_version, get_setting
from backend.core.validators import resolve_sku_and_location
from backend.core.vn_format import fmt_date, fmt_money, fmt_number, format_vn_number

logger = logging.getLogger("procurement_backend")
_SCHEMA_CHECKED = False

OPTION_VI_LABELS: Dict[str, str] = {
    "FASTEST": "Nhanh nhất",
    "BALANCED": "Cân bằng",
    "CHEAPEST": "Rẻ nhất",
}
_RISK_VI_LABELS: Dict[str, str] = {
    "HIGH": "Cao",
    "MEDIUM": "Trung bình",
    "LOW": "Thấp",
    "NONE": "An toàn",
}
_RISK_RANK: Dict[str, int] = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}


def _supplier_display(name: str) -> str:
    """Bỏ tiền tố 'NCC ' nếu tên đã bắt đầu bằng 'NCC', để không còn 'NCC NCC'."""
    s = str(name or "").strip()
    while s.upper().startswith("NCC "):
        s = s[4:].strip()
    return s


def _ensure_schema_migrations() -> None:
    """Đảm bảo các cột mới (score, agent_note, stockout_date_estimate, order_plan) và constraint uq_pr_lines_option tồn tại."""
    global _SCHEMA_CHECKED
    if _SCHEMA_CHECKED:
        return
    try:
        with get_db() as session:
            session.execute(text("ALTER TABLE purchase_request_lines ADD COLUMN IF NOT EXISTS score NUMERIC(5,2);"))
            session.execute(text("ALTER TABLE purchase_requests ADD COLUMN IF NOT EXISTS agent_note TEXT;"))
            session.execute(text("ALTER TABLE purchase_requests ADD COLUMN IF NOT EXISTS stockout_date_estimate DATE;"))
            session.execute(text("ALTER TABLE purchase_requests ADD COLUMN IF NOT EXISTS business_date DATE;"))
            session.execute(text("ALTER TABLE purchase_requests ADD COLUMN IF NOT EXISTS recommendation_basis VARCHAR(20);"))
            session.execute(text("ALTER TABLE purchase_requests ADD COLUMN IF NOT EXISTS recommendation_reason TEXT;"))
            session.execute(text("ALTER TABLE purchase_requests ADD COLUMN IF NOT EXISTS order_plan JSONB;"))
            session.execute(text("ALTER TABLE purchase_requests ADD COLUMN IF NOT EXISTS settings_version INTEGER NOT NULL DEFAULT 1;"))

        rows = execute_sql(
            """SELECT conname, pg_get_constraintdef(oid) AS condef
               FROM pg_constraint
               WHERE conrelid = 'purchase_request_lines'::regclass
                 AND contype = 'u'"""
        )
        has_option_uq = False
        for r in rows:
            if "option_type" not in r["condef"]:
                with get_db() as session:
                    session.execute(text(f'ALTER TABLE purchase_request_lines DROP CONSTRAINT IF EXISTS "{r["conname"]}";'))
            else:
                has_option_uq = True
        if not has_option_uq:
            with get_db() as session:
                session.execute(text(
                    "ALTER TABLE purchase_request_lines "
                    "ADD CONSTRAINT uq_pr_lines_option "
                    "UNIQUE (request_id, product_id, location_id, option_type, supplier_id);"
                ))
        _SCHEMA_CHECKED = True
    except Exception:
        pass


def _resolve_product(val: Any) -> tuple[Optional[int], Optional[str]]:
    if val is None:
        return None, None
    s = str(val).strip()
    r = execute_sql("SELECT id, sku_code FROM products WHERE id::text = %(v)s OR sku_code = %(v)s LIMIT 1;", {"v": s})
    return (r[0]["id"], r[0]["sku_code"]) if r else (None, None)


def _resolve_location(val: Any) -> tuple[Optional[int], Optional[str]]:
    if val is None:
        return None, None
    s = str(val).strip()
    r = execute_sql("SELECT id, code FROM locations WHERE id::text = %(v)s OR code = %(v)s LIMIT 1;", {"v": s})
    return (r[0]["id"], r[0]["code"]) if r else (None, None)


def _resolve_pid(val: Any) -> int:
    pid, _ = _resolve_product(val)
    return pid if pid is not None else 1


def _resolve_lid(val: Any) -> int:
    lid, _ = _resolve_location(val)
    return lid if lid is not None else 1


def _resolve_sid(val: Any) -> int:
    s = str(val).strip()
    r = execute_sql("SELECT id FROM suppliers WHERE id::text = %(v)s OR code = %(v)s OR name LIKE %(p)s LIMIT 1;", {"v": s, "p": f"%{s}%"})
    return r[0]["id"] if r else 1


def _match_key(k: Any, p_id: int, l_id: int, sku_code: str, store_code: str) -> bool:
    if not isinstance(k, (tuple, list)) or len(k) != 2:
        return False
    kp, kl = k[0], k[1]
    p_match = str(kp).strip() in (str(p_id), sku_code)
    l_match = str(kl).strip() in (str(l_id), store_code)
    return p_match and l_match


def _find_in_evaluations(evals: Any, p_id: int, l_id: int, sku_code: str, store_code: str) -> Optional[Dict[str, Any]]:
    if not isinstance(evals, dict):
        return None
    if (p_id, l_id) in evals:
        return evals[(p_id, l_id)]
    for k, v in evals.items():
        if _match_key(k, p_id, l_id, sku_code, store_code):
            return v
    return None


def _get_risk_target_entry(risk_targets: Any, p_id: int, l_id: int, sku_code: str, store_code: str) -> Optional[Dict[str, Any]]:
    if isinstance(risk_targets, dict):
        if (p_id, l_id) in risk_targets and isinstance(risk_targets[(p_id, l_id)], dict):
            return risk_targets[(p_id, l_id)]
        for k, v in risk_targets.items():
            if _match_key(k, p_id, l_id, sku_code, store_code) and isinstance(v, dict):
                return v
    return None


def _is_in_risk_targets(risk_targets: Any, p_id: int, l_id: int, sku_code: str, store_code: str) -> bool:
    if not risk_targets:
        return False
    if isinstance(risk_targets, dict):
        if (p_id, l_id) in risk_targets:
            return True
        return any(_match_key(k, p_id, l_id, sku_code, store_code) for k in risk_targets.keys())
    if isinstance(risk_targets, (set, list, tuple)):
        for item in risk_targets:
            if _match_key(item, p_id, l_id, sku_code, store_code):
                return True
            if isinstance(item, dict):
                ip = item.get("product_id") or item.get("sku_code")
                il = item.get("location_id") or item.get("store_code")
                if _match_key((ip, il), p_id, l_id, sku_code, store_code):
                    return True
    return False


def _extract_expected_sku_from_risk_targets(risk_targets: Any) -> Optional[str]:
    if not risk_targets:
        return None
    items = list(risk_targets.values()) if isinstance(risk_targets, dict) else list(risk_targets)
    for item in items:
        if isinstance(item, dict) and item.get("sku_code"):
            return str(item["sku_code"])
    keys = list(risk_targets.keys()) if isinstance(risk_targets, dict) else list(risk_targets)
    for k in keys:
        if isinstance(k, (tuple, list)) and len(k) == 2:
            _, sku = _resolve_product(k[0])
            if sku:
                return sku
    return None


def _sum_horizon_mean(daily_demand: List[float], days: int, avg_demand: float) -> float:
    """Tính tổng mean của h ngày đầu; nếu h > len(daily_demand) thì cộng phần dư * avg_demand."""
    h = int(days)
    if h <= 0 or not daily_demand:
        return 0.0
    if h <= len(daily_demand):
        return float(sum(daily_demand[:h]))
    return float(sum(daily_demand)) + (h - len(daily_demand)) * float(avg_demand)


def compute_order_plan(
    daily_demand: List[float],
    lead_time_days: Optional[Union[int, float]] = None,
    safety_days: float = 7.0,
    target_cover_days: float = 21.0,
    net_inventory: float = 0.0,
    interval_calibration: Optional[Dict[str, Any]] = None,
    use_mean: bool = False,
    product_id: Optional[int] = None,
    location_id: Optional[int] = None,
    business_date: Optional[Union[str, dt.date]] = None,
) -> Dict[str, Any]:
    """
    Tính tồn an toàn, điểm đặt hàng lại (ROP), mức đặt lên tới (order_up_to) và số lượng đề xuất.
    A8.1: Cho phép recommended_qty = 0 khi net_inventory >= order_up_to.
    A3.1: Nếu lead_time_days bỏ trống và có (product_id, location_id), tự lấy qua resolve_lead_time().
    """
    lt_source: Optional[Dict[str, Any]] = None
    if lead_time_days is None:
        if product_id is not None and location_id is not None:
            lt_source = resolve_lead_time(int(product_id), int(location_id), business_date)
            lead_time_days = int(lt_source["lead_time_days"])
        else:
            lead_time_days = 7

    raw_avg = (sum(daily_demand) / len(daily_demand)) if daily_demand else 0.0
    avg_demand = max(raw_avg, 0.05)

    if use_mean and daily_demand and interval_calibration:
        q90_L = q_ratio(max(1, math.ceil(float(lead_time_days))), interval_calibration, "q90")
        L = max(0, int(math.ceil(float(lead_time_days))))
        LR = max(1, int(math.ceil(L + float(target_cover_days))))
        q90_LR = q_ratio(LR, interval_calibration, "q90")
        if q90_L is not None and q90_LR is not None:
            mean_L = _sum_horizon_mean(daily_demand, L, raw_avg) if L > 0 else 0.0
            ss_L_raw = max(0.0, (q90_L - 1.0) * mean_L)
            rop_raw = mean_L + ss_L_raw

            mean_LR = _sum_horizon_mean(daily_demand, LR, raw_avg)
            ss_LR_raw = max(0.0, (q90_LR - 1.0) * mean_LR)
            order_up_to_raw = mean_LR + ss_LR_raw

            shortfall = max(0.0, order_up_to_raw - float(net_inventory))
            rec_qty = int(math.ceil(shortfall))
            out: Dict[str, Any] = {
                "safety_stock": round(ss_L_raw, 1),
                "safety_stock_cover": round(ss_LR_raw, 1),
                "reorder_point": round(rop_raw, 1),
                "order_up_to": round(order_up_to_raw, 1),
                "safety_stock_2d": round(ss_L_raw, 2),
                "safety_stock_cover_2d": round(ss_LR_raw, 2),
                "reorder_point_2d": round(rop_raw, 2),
                "order_up_to_2d": round(order_up_to_raw, 2),
                "safety_stock_basis": "CALIBRATED_INTERVAL",
                "lead_days": L,
                "cover_days": LR,
                "mean_total_lead": round(mean_L, 2),
                "mean_total_cover": round(mean_LR, 2),
                "total_mean_cover": round(mean_LR, 2),
                "total_high_cover": round(order_up_to_raw, 2),
                "q90_lead": round(q90_L, 4),
                "q90_cover": round(q90_LR, 4),
                "shortfall": shortfall,
                "recommended_qty": rec_qty,
            }
            if lt_source is not None:
                out["lead_time_source"] = lt_source
            return out

    # Legacy P50 fallback (#13)
    safety_stock = round(avg_demand * safety_days, 1)
    reorder_point = round(avg_demand * float(lead_time_days) + safety_stock, 1)
    shortfall = max(0.0, reorder_point - float(net_inventory) + (float(target_cover_days) * avg_demand))
    order_up_to = round(reorder_point + float(target_cover_days) * avg_demand, 1)
    out = {
        "safety_stock": safety_stock,
        "safety_stock_cover": safety_stock,
        "reorder_point": reorder_point,
        "order_up_to": order_up_to,
        "safety_stock_2d": round(avg_demand * safety_days, 2),
        "safety_stock_cover_2d": round(avg_demand * safety_days, 2),
        "reorder_point_2d": round(avg_demand * float(lead_time_days) + safety_stock, 2),
        "order_up_to_2d": round(reorder_point + float(target_cover_days) * avg_demand, 2),
        "safety_stock_basis": "SAFETY_DAYS_LEGACY",
        "lead_days": int(math.ceil(float(lead_time_days))),
        "cover_days": max(1, int(math.ceil(float(lead_time_days) + float(target_cover_days)))),
        "mean_total_lead": None,
        "mean_total_cover": None,
        "total_mean_cover": None,
        "total_high_cover": None,
        "q90_lead": None,
        "q90_cover": None,
        "shortfall": shortfall,
        "recommended_qty": round(shortfall) if shortfall > 0 else 0,
    }
    if lt_source is not None:
        out["lead_time_source"] = lt_source
    return out


def load_order_plan_inputs(
    p_id: int,
    l_id: int,
    biz_date: dt.date,
    f_run_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Tải dữ liệu tồn kho, chính sách và chuỗi nhu cầu dùng chung cho evaluate_supplier_options và create_purchase_request."""
    inv_rows = execute_sql(
        "SELECT on_hand, on_order FROM inventory_levels WHERE product_id = %(p)s AND location_id = %(l)s",
        {"p": p_id, "l": l_id},
    )
    if not inv_rows:
        meta = execute_sql(
            "SELECT p.sku_code, l.code AS store_code FROM products p, locations l WHERE p.id = %(p)s AND l.id = %(l)s LIMIT 1",
            {"p": p_id, "l": l_id},
        )
        sc = str(meta[0]["sku_code"]) if meta else str(p_id)
        st = str(meta[0]["store_code"]) if meta else str(l_id)
        return {
            "error": "NO_INVENTORY",
            "sku_code": sc,
            "store_code": st,
            "message": (
                f"Chưa có dữ liệu tồn kho của {sc} tại {st}. "
                "Vui lòng nạp file tồn kho (inventory) trước khi kiểm tra rủi ro hoặc lập phiếu."
            ),
        }
    on_hand = int(inv_rows[0]["on_hand"])
    on_order = int(inv_rows[0]["on_order"])
    net_inventory = on_hand + on_order

    policy_rows = execute_sql(
        "SELECT safety_days, target_cover_days, max_stock_days FROM inventory_policies WHERE product_id = %(p)s AND location_id = %(l)s",
        {"p": p_id, "l": l_id},
    )
    safety_days = float(policy_rows[0]["safety_days"]) if policy_rows else 7.0
    target_cover_raw = float(policy_rows[0]["target_cover_days"]) if policy_rows else 21.0
    max_stock_days = float(policy_rows[0]["max_stock_days"]) if policy_rows else 60.0
    target_cover_val: Union[int, float] = (
        int(target_cover_raw) if target_cover_raw.is_integer() else target_cover_raw
    )
    lt_source = resolve_lead_time(p_id, l_id, biz_date)

    active_run = get_active_forecast_run()
    target_run_id = int(f_run_id) if f_run_id else (int(active_run["id"]) if active_run else None)
    interval_calibration = None
    if target_run_id:
        cal_rows = execute_sql(
            "SELECT interval_calibration FROM forecast_runs WHERE id = %(rid)s LIMIT 1",
            {"rid": target_run_id},
        )
        interval_calibration = cal_rows[0].get("interval_calibration") if cal_rows else None

    forecast_rows = []
    if target_run_id:
        forecast_rows = execute_sql(
            """SELECT df.p50, df.mean
               FROM demand_forecasts df
               WHERE df.run_id = %(rid)s AND df.product_id = %(p)s AND df.location_id = %(l)s
                 AND df.forecast_date >= %(start_date)s
               ORDER BY df.forecast_date ASC
               LIMIT 28""",
            {"rid": target_run_id, "p": p_id, "l": l_id, "start_date": biz_date + dt.timedelta(days=1)},
        )
        if not forecast_rows:
            forecast_rows = execute_sql(
                """SELECT df.p50, df.mean
                   FROM demand_forecasts df
                   WHERE df.run_id = %(rid)s AND df.product_id = %(p)s AND df.location_id = %(l)s
                   ORDER BY df.forecast_date ASC
                   LIMIT 28""",
                {"rid": target_run_id, "p": p_id, "l": l_id},
            )

    if not forecast_rows:
        meta = execute_sql(
            "SELECT p.sku_code, l.code AS store_code FROM products p, locations l WHERE p.id = %(p)s AND l.id = %(l)s LIMIT 1",
            {"p": p_id, "l": l_id},
        )
        sc = str(meta[0]["sku_code"]) if meta else str(p_id)
        st = str(meta[0]["store_code"]) if meta else str(l_id)
        return {
            "error": "NO_FORECAST",
            "sku_code": sc,
            "store_code": st,
            "message": (
                f"Chưa có dữ liệu dự báo cho {sc} tại {st}. "
                "Vui lòng nạp dữ liệu bán hàng và chạy dự báo bổ sung trước khi kiểm tra rủi ro hoặc lập phiếu."
            ),
        }

    use_mean = False
    daily_demand: List[float] = []
    if all(r.get("mean") is not None for r in forecast_rows):
        daily_demand = [float(r["mean"]) for r in forecast_rows]
        use_mean = True
    else:
        daily_demand = [float(r["p50"]) for r in forecast_rows]

    basis = "MEAN" if (use_mean and interval_calibration) else "P50"
    return {
        "on_hand": on_hand,
        "on_order": on_order,
        "net_inventory": net_inventory,
        "safety_days": safety_days,
        "target_cover_days": target_cover_raw,
        "target_cover_val": target_cover_val,
        "max_stock_days": max_stock_days,
        "lead_time_days": int(lt_source["lead_time_days"]),
        "lead_time_source": lt_source,
        "target_run_id": target_run_id,
        "interval_calibration": interval_calibration,
        "daily_demand": daily_demand,
        "use_mean": use_mean,
        "basis": basis,
    }


def _snapshot_from_inputs(plan_inputs: Dict[str, Any], lead_time_days: int) -> Dict[str, Any]:
    plan = compute_order_plan(
        daily_demand=plan_inputs["daily_demand"],
        lead_time_days=lead_time_days,
        safety_days=plan_inputs["safety_days"],
        target_cover_days=plan_inputs["target_cover_days"],
        net_inventory=plan_inputs["net_inventory"],
        interval_calibration=plan_inputs["interval_calibration"],
        use_mean=plan_inputs["use_mean"],
    )
    return {
        "forecast_run_id": plan_inputs["target_run_id"],
        "basis": plan_inputs["basis"],
        "lead_time_days": plan["lead_days"],
        "target_cover_days": plan_inputs["target_cover_val"],
        "cover_days": plan["cover_days"],
        "on_hand": plan_inputs["on_hand"],
        "on_order": plan_inputs["on_order"],
        "mean_total_lead": plan["mean_total_lead"],
        "safety_stock": plan["safety_stock_2d"],
        "reorder_point": plan["reorder_point_2d"],
        "mean_total_cover": plan["mean_total_cover"],
        "safety_stock_cover": plan["safety_stock_cover_2d"],
        "order_up_to": plan["order_up_to_2d"],
        "recommended_qty": plan["recommended_qty"],
        "q90_lead": plan["q90_lead"],
        "q90_cover": plan["q90_cover"],
    }


def _compute_acc_quantile(p_id: int, l_id: int, f_run_id: Optional[int] = None) -> tuple[float, Optional[int]]:
    if f_run_id:
        fc_rows = execute_sql(
            """SELECT AVG(df.p10) AS avg_p10, AVG(df.p50) AS avg_p50, AVG(df.p90) AS avg_p90, MAX(df.run_id) AS run_id
               FROM demand_forecasts df
               JOIN forecast_runs fr ON fr.id = df.run_id
               WHERE df.product_id = %(p)s AND df.location_id = %(l)s
                 AND df.run_id = %(rid)s AND fr.is_valid = TRUE""",
            {"p": p_id, "l": l_id, "rid": int(f_run_id)},
        )
    else:
        fc_rows = execute_sql(
            """SELECT AVG(df.p10) AS avg_p10, AVG(df.p50) AS avg_p50, AVG(df.p90) AS avg_p90, MAX(df.run_id) AS run_id
               FROM demand_forecasts df
               JOIN forecast_runs fr ON fr.id = df.run_id
               WHERE df.product_id = %(p)s AND df.location_id = %(l)s
                 AND fr.is_valid = TRUE
                 AND df.run_id = (
                     SELECT MAX(fr2.id)
                     FROM forecast_runs fr2
                     JOIN demand_forecasts df2 ON df2.run_id = fr2.id
                     WHERE fr2.is_valid = TRUE
                       AND df2.product_id = %(p)s AND df2.location_id = %(l)s
                 )""",
            {"p": p_id, "l": l_id},
        )
    if fc_rows and fc_rows[0]["avg_p50"]:
        p10 = float(fc_rows[0]["avg_p10"])
        p50 = float(fc_rows[0]["avg_p50"])
        p90 = float(fc_rows[0]["avg_p90"])
        f_run_id = f_run_id or fc_rows[0]["run_id"]
        spread = (p90 - p10) / (2.0 * p50) if p50 > 0 else 0.0
        acc_q = max(0.0, 1.0 - spread)
    else:
        acc_q = 0.80
    return acc_q, f_run_id


def _lookup_quote_currency(quote_id: Optional[int], p_id: int, l_id: int, fallback_currency: Optional[str] = None) -> str:
    if quote_id:
        try:
            q_rows = execute_sql("SELECT TRIM(currency) AS currency FROM supplier_quotes WHERE id = %(qid)s LIMIT 1;", {"qid": int(quote_id)})
            if q_rows and q_rows[0].get("currency"):
                return str(q_rows[0]["currency"]).strip()
        except Exception:
            pass
    if fallback_currency:
        return str(fallback_currency).strip()
    q_rows = execute_sql(
        """SELECT TRIM(currency) AS currency
           FROM supplier_quotes
           WHERE product_id = %(p)s AND (location_id = %(l)s OR location_id IS NULL)
           ORDER BY valid_from DESC LIMIT 1;""",
        {"p": p_id, "l": l_id}
    )
    if q_rows and q_rows[0].get("currency"):
        return str(q_rows[0]["currency"]).strip()
    return "USD"


def _validate_agent_note(
    raw_note: str,
    rec_supplier_id: int,
    rec_supplier_name: str,
    eval_res: Dict[str, Any],
    ctx: Dict[str, Any],
) -> Optional[str]:
    note = (raw_note or "").strip()
    if not note:
        return None

    other_suppliers: List[Dict[str, Any]] = []
    for opt in (eval_res.get("options") or {}).values():
        if isinstance(opt, dict) and int(opt.get("supplier_id", -1)) != int(rec_supplier_id):
            other_suppliers.append(opt)
    for sup in eval_res.get("all_ranked_suppliers") or []:
        if isinstance(sup, dict) and int(sup.get("supplier_id", -1)) != int(rec_supplier_id):
            other_suppliers.append(sup)

    note_lower = note.lower()
    for other in other_suppliers:
        o_name = str(other.get("supplier_name") or "").strip()
        o_code = str(other.get("supplier_code") or "").strip()
        o_base = re.sub(r"\s*\([^)]*\)\s*$", "", o_name).strip()
        candidates = [c for c in (o_name, o_code, o_base) if len(c) >= 4]
        for cand in candidates:
            if cand.lower() in note_lower:
                lims = ctx.setdefault("limitations_and_skipped_checks", {})
                if isinstance(lims, dict):
                    lims["agent_note_discarded"] = (
                        f"Bỏ qua agent_note do nhắc tới nhà cung cấp khác ({o_name or o_code}) "
                        f"không khớp với NCC khuyến nghị ({rec_supplier_name})."
                    )
                return None

    cleaned = re.sub(r"(FOODS|HOBBIES|HOUSEHOLD)_\d+_\d+", str(eval_res.get("sku_code") or ""), note, flags=re.IGNORECASE)
    return cleaned[:300].strip() or None


def create_purchase_request(
    product_id: Optional[Union[int, str]] = None,
    location_id: Optional[Union[int, str]] = None,
    recommended_option: Optional[str] = None,
    summary: Optional[str] = None,
    lines: Optional[List[Dict[str, Any]]] = None,
    run_id: Optional[int] = None,
    actor_id: Optional[int] = None,
    context: Optional[Dict[str, Any]] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Tạo phiếu đề xuất mua hàng ở trạng thái DRAFT trong CSDL.
    A8.3: Mỗi dòng phương án dùng đúng số lượng recommended_qty của phương án đó.
    A4: Kiểm tra lại mức rủi ro theo ROP của phương án khuyến nghị trước khi ghi phiếu.
    A5: Chặn vai trò VIEWER ở phía server.
    """
    ctx_in = context if isinstance(context, dict) else {}
    resolved_actor_id = actor_id or ctx_in.get("actor_id")
    actor_role = ctx_in.get("actor_role") or kwargs.get("actor_role")
    if not actor_role and resolved_actor_id is not None:
        role_rows = execute_sql(
            "SELECT role FROM users WHERE id = %(uid)s LIMIT 1",
            {"uid": int(resolved_actor_id)},
        )
        if role_rows:
            actor_role = role_rows[0].get("role")
    if str(actor_role or "").strip().upper() == "VIEWER":
        return {
            "error": "ROLE_NOT_ALLOWED",
            "message": "Tài khoản Quan sát chỉ được xem, không lập phiếu.",
        }

    if lines:
        for line in lines:
            if isinstance(line, dict) and ("purchase_order" in line or line.get("status") in ("APPROVED", "ORDERED")):
                raise PermissionError("Bảo mật: Agent chỉ được phép tạo phiếu đề xuất DRAFT, không được tạo đơn mua thực tế!")

    if context is None and product_id is None and location_id is None and lines:
        logger.warning("create_purchase_request được gọi ở chế độ legacy với tham số 'lines' và không có context.")
        return _legacy_create_from_lines(lines=lines, summary=summary, run_id=run_id, actor_id=actor_id, **kwargs)

    if lines is not None:
        logger.warning("Bỏ qua tham số 'lines' do mô hình/caller truyền vào; sử dụng kết quả evaluate_supplier_options trong context.")

    _ensure_schema_migrations()

    ctx = context if isinstance(context, dict) else {}
    run_id = run_id or ctx.get("run_id")
    actor_id = actor_id or ctx.get("actor_id")

    if product_id is None or location_id is None:
        evals_dict = ctx.get("evaluations") if isinstance(ctx.get("evaluations"), dict) else {}
        if evals_dict:
            last_k = list(evals_dict.keys())[-1]
            if isinstance(last_k, (tuple, list)) and len(last_k) == 2:
                if product_id is None:
                    product_id = last_k[0]
                if location_id is None:
                    location_id = last_k[1]

    if product_id is None:
        return {
            "error": "Chưa có kết quả evaluate_supplier_options cho product_id/location_id này. Hãy gọi evaluate_supplier_options trước."
        }

    # C1: Kiểm tra tồn tại SKU, cửa hàng và cặp (SKU, cửa hàng)
    err, resolved = resolve_sku_and_location(product_id, location_id, allow_auto_single=True)
    if err is not None:
        return err

    p_id = resolved["product_id"]
    sku_code = resolved["sku_code"]
    l_id = resolved["location_id"]
    store_code = resolved["store_code"]

    user_prompt = (
        ctx.get("user_prompt")
        or ctx.get("prompt")
        or (ctx.get("input_snapshot") or {}).get("prompt")
        or kwargs.get("user_prompt")
        or kwargs.get("prompt")
        or ""
    )
    if isinstance(user_prompt, str) and user_prompt:
        req_skus = [m.group(0).upper() for m in re.finditer(r"(FOODS|HOBBIES|HOUSEHOLD)_\d+_\d+", user_prompt, re.IGNORECASE)]
        if req_skus and sku_code.upper() not in req_skus:
            return {
                "error": f"SKU không khớp yêu cầu người dùng: yêu cầu {req_skus[0]}, nhận {sku_code}"
            }

    risk_targets = ctx.get("risk_targets")
    in_risk = _is_in_risk_targets(risk_targets, p_id, l_id, sku_code, store_code)
    if risk_targets and not in_risk:
        expected_sku = _extract_expected_sku_from_risk_targets(risk_targets)
        if expected_sku and expected_sku.upper() != sku_code.upper():
            return {
                "error": f"SKU không khớp yêu cầu người dùng: yêu cầu {expected_sku}, nhận {sku_code}"
            }
        return {
            "error": f"Sản phẩm {sku_code} tại kho {store_code} không nằm trong context['risk_targets']. Hãy gọi get_stock_risk trước."
        }

    rt_entry = _get_risk_target_entry(risk_targets, p_id, l_id, sku_code, store_code)
    # Fix 14 A3: Từ chối lập phiếu với SKU dư hàng (EXCESS)
    if isinstance(rt_entry, dict) and str(rt_entry.get("risk_type") or "").upper() == "EXCESS":
        skip_note = "Dư hàng: không lập phiếu"
        lims = ctx.setdefault("limitations_and_skipped_checks", {})
        if isinstance(lims, dict):
            lims["purchase_request_skipped"] = f"Không lập phiếu: {skip_note}"
        return {"error": skip_note, "purchase_request_skipped_reason": skip_note}

    # A8.2: Khi recommended_qty = 0 thì không lập phiếu
    if isinstance(rt_entry, dict) and rt_entry.get("recommended_qty") == 0:
        skip_note = rt_entry.get("qty_note") or (
            f"Không cần đặt thêm: tổng tồn {format_vn_number(rt_entry.get('net_inventory', 0), 0)} ≥ mức đặt lên tới {format_vn_number(rt_entry.get('order_up_to', 0), 1)}."
        )
        lims = ctx.setdefault("limitations_and_skipped_checks", {})
        if isinstance(lims, dict):
            lims["purchase_request_skipped"] = f"Không lập phiếu: {skip_note}"
        return {"error": skip_note, "qty_note": skip_note, "purchase_request_skipped_reason": skip_note}

    eval_res = _find_in_evaluations(ctx.get("evaluations"), p_id, l_id, sku_code, store_code)
    if not eval_res or not isinstance(eval_res.get("options"), dict):
        return {
            "error": "Chưa có kết quả evaluate_supplier_options cho product_id/location_id này. Hãy gọi evaluate_supplier_options trước."
        }

    if not in_risk:
        return {
            "error": f"Sản phẩm {sku_code} tại kho {store_code} chưa được kiểm tra rủi ro tồn kho (risk_targets). Hãy gọi get_stock_risk trước."
        }

    biz_date = resolve_business_date(ctx)
    audit_today = dt.date.today()

    f_run_id = rt_entry.get("forecast_run_id") if isinstance(rt_entry, dict) else None
    acc_q, f_run_id = _compute_acc_quantile(p_id, l_id, f_run_id)
    if f_run_id:
        try:
            fr_rows = execute_sql("SELECT id FROM forecast_runs WHERE id = %(frid)s AND is_valid = TRUE LIMIT 1;", {"frid": int(f_run_id)})
            f_run_id = fr_rows[0]["id"] if fr_rows else None
        except Exception:
            f_run_id = None

    # A1.2: Gọi thẳng hàm dùng chung resolve_order_option(), không giữ bản tính chọn phương án thứ hai
    resolved_opt = resolve_order_option(
        product_id=p_id,
        location_id=l_id,
        business_date=biz_date,
        forecast_run_id=f_run_id,
        allow_stale_fallback=True,
    )
    if isinstance(resolved_opt, dict) and "error" in resolved_opt:
        return resolved_opt
    # Q8 & S2.5: Từ chối lập phiếu khi mọi phương án đều vi phạm cứng
    if resolved_opt.get("all_blocked") or resolved_opt.get("option_type") is None:
        reason_blocked = resolved_opt.get("no_valid_option_reason") or (
            f"Mọi phương án nhà cung cấp cho {sku_code} tại {store_code} đều vi phạm hợp đồng."
        )
        lims = ctx.setdefault("limitations_and_skipped_checks", {})
        if isinstance(lims, dict):
            lims["purchase_request_skipped"] = f"Không lập phiếu: {reason_blocked}"
        return {
            "error": "ALL_OPTIONS_BLOCKED",
            "status_code": 422,
            "message": reason_blocked,
            "no_valid_option_reason": reason_blocked,
            "purchase_request_skipped_reason": reason_blocked,
            "all_ranked_suppliers": resolved_opt.get("all_ranked_suppliers") or [],
            "sku_code": sku_code,
            "store_code": store_code,
        }

    if resolved_opt["option_type"] == "DEFAULT_FALLBACK" or not resolved_opt.get("options_map"):
        return {
            "error": f"Không có báo giá hiệu lực nào để lập phiếu cho {sku_code} tại {store_code}.",
            "purchase_request_skipped_reason": f"Không có báo giá hiệu lực nào cho {sku_code} tại {store_code}.",
        }

    # S2.5: Chốt chặn trong code nếu caller truyền thẳng supplier_id thuộc phương án BLOCKED
    explicit_sup_id = kwargs.get("supplier_id")
    if explicit_sup_id is not None:
        exp_sid = _resolve_sid(explicit_sup_id)
        matched_sup = next(
            (s for s in (resolved_opt.get("all_ranked_suppliers") or []) if int(s["supplier_id"]) == int(exp_sid)),
            None,
        )
        if matched_sup is not None and matched_sup.get("compliance_status") == "BLOCKED":
            hard_msgs = [
                c["message_vi"]
                for c in (matched_sup.get("compliance_checks") or [])
                if c.get("severity") == "HARD"
            ]
            return {
                "error": "OPTION_BLOCKED",
                "status_code": 422,
                "message": f"Phương án của {matched_sup.get('supplier_name')} bị chặn do vi phạm hợp đồng: {'; '.join(hard_msgs)}",
                "compliance_checks": matched_sup.get("compliance_checks") or [],
            }

    options_map = resolved_opt["options_map"]
    server_rec_opt = resolved_opt["option_type"]
    if options_map[server_rec_opt].get("compliance_status") == "BLOCKED":
        return {
            "error": "OPTION_BLOCKED",
            "status_code": 422,
            "message": "Phương án khuyến nghị bị chặn do vi phạm hợp đồng.",
            "compliance_checks": options_map[server_rec_opt].get("compliance_checks") or [],
        }
    recommendation_basis = resolved_opt["recommendation_basis"]
    recommendation_reason = resolved_opt["recommendation_reason"]
    stockout_date_estimate = resolved_opt["stockout_date_estimate"]
    plan_inputs = resolved_opt["plan_inputs"]

    if recommended_option:
        llm_choice = str(recommended_option).strip().upper()
        if llm_choice and llm_choice != server_rec_opt:
            basis_desc = "luật khẩn cấp" if recommendation_basis == "URGENCY" else "điểm cao nhất"
            override_note = f"Mô hình đề xuất {llm_choice}, hệ thống chọn {server_rec_opt} theo {basis_desc}"
            lims = ctx.setdefault("limitations_and_skipped_checks", {})
            if isinstance(lims, dict):
                lims["recommendation_override"] = override_note

    # Dựng snapshot kế hoạch đặt hàng từ chính order_plan của resolve_order_option()
    def _build_plan_snap(p_plan: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "forecast_run_id": plan_inputs["target_run_id"],
            "basis": plan_inputs["basis"],
            "lead_time_days": p_plan["lead_days"],
            "target_cover_days": plan_inputs["target_cover_val"],
            "cover_days": p_plan["cover_days"],
            "on_hand": plan_inputs["on_hand"],
            "on_order": plan_inputs["on_order"],
            "mean_total_lead": p_plan["mean_total_lead"],
            "safety_stock": p_plan["safety_stock_2d"],
            "reorder_point": p_plan["reorder_point_2d"],
            "mean_total_cover": p_plan["mean_total_cover"],
            "safety_stock_cover": p_plan["safety_stock_cover_2d"],
            "order_up_to": p_plan["order_up_to_2d"],
            "recommended_qty": p_plan["recommended_qty"],
            "q90_lead": p_plan["q90_lead"],
            "q90_cover": p_plan["q90_cover"],
        }

    option_snaps: Dict[str, Dict[str, Any]] = {}
    for opt_key in ("FASTEST", "BALANCED", "CHEAPEST"):
        opt_data = options_map.get(opt_key)
        if not opt_data:
            continue
        option_snaps[opt_key] = _build_plan_snap(opt_data["order_plan"])

    rec_snap = option_snaps.get(server_rec_opt)
    # A2.3: Giữ nguyên bước kiểm tra lại mức rủi ro làm lưới an toàn; nếu lệch với cảnh báo thì ghi log ERROR
    from backend.agent.tools.stock_risk import classify_stock_risk

    alert_level = str(rt_entry.get("risk_level") or "NONE").upper() if isinstance(rt_entry, dict) else None
    risk_recheck: Optional[Dict[str, Any]] = None
    if rec_snap:
        avg_d = float(plan_inputs["avg_demand"])
        days_of_cover = float(plan_inputs["days_of_cover"])
        rec_lt = int(rec_snap["lead_time_days"])
        recheck_rop_1d = round(float(rec_snap["reorder_point"]), 1)
        recheck_level, recheck_type = classify_stock_risk(
            net_inventory=plan_inputs["net_inventory"],
            on_hand=plan_inputs["on_hand"],
            reorder_point=recheck_rop_1d,
            days_of_cover=days_of_cover,
            safety_days=plan_inputs["safety_days"],
            avg_demand=avg_d,
            max_stock_days=plan_inputs.get("max_stock_days", 60.0),
            order_up_to=round(float(rec_snap["order_up_to"]), 1),
            raw_avg_demand=plan_inputs.get("raw_avg_demand"),
        )
        risk_recheck = {
            "alert_level": alert_level,
            "recheck_level": recheck_level,
            "lead_time_days": rec_lt,
            "reorder_point": recheck_rop_1d,
        }
        if recheck_type == "EXCESS":
            skip_reason = "Dư hàng: không lập phiếu"
            lims = ctx.setdefault("limitations_and_skipped_checks", {})
            if isinstance(lims, dict):
                lims["purchase_request_skipped"] = f"Không lập phiếu: {skip_reason}"
            return {
                "error": skip_reason,
                "purchase_request_skipped_reason": skip_reason,
                "risk_recheck": risk_recheck,
            }
        if alert_level is not None and recheck_level != alert_level:
            logger.error(
                "risk_recheck lệch mức với cảnh báo cho %s@%s: alert_level=%s, recheck_level=%s "
                "(option=%s, lead_time_days=%s, rop=%s)",
                sku_code,
                store_code,
                alert_level,
                recheck_level,
                server_rec_opt,
                rec_lt,
                recheck_rop_1d,
            )

        if recheck_level == "NONE":
            rec_opt_info = options_map.get(server_rec_opt) or {}
            sup_label_rec = (
                rec_opt_info.get("supplier_name")
                or rec_opt_info.get("supplier_code")
                or OPTION_VI_LABELS.get(server_rec_opt, server_rec_opt)
            )
            warn_mult = float(get_setting("alerts.warning_rop_multiplier"))
            rop_w_txt = format_vn_number(round(float(rec_snap["reorder_point"]) * warn_mult, 1), 1)
            mult_txt = format_vn_number(warn_mult, 1) or str(warn_mult)
            skip_reason = (
                f"Chưa cần đặt: với {sup_label_rec} ({rec_lt} ngày), "
                f"ROP = {format_vn_number(recheck_rop_1d, 1)}; "
                f"tổng tồn {plan_inputs['net_inventory']} vẫn trên {mult_txt} × ROP ({rop_w_txt})."
            )
            lims = ctx.setdefault("limitations_and_skipped_checks", {})
            if isinstance(lims, dict):
                lims["purchase_request_skipped"] = f"Không lập phiếu: {skip_reason}"
            return {
                "error": "PR_SKIPPED_RISK_RECHECK",
                "purchase_request_skipped_reason": skip_reason,
                "risk_recheck": risk_recheck,
            }

        if int(rec_snap["recommended_qty"]) <= 0:
            skip_note = (
                (rt_entry.get("qty_note") if isinstance(rt_entry, dict) else None)
                or (
                    f"Không cần đặt thêm: tổng tồn {format_vn_number(plan_inputs['net_inventory'], 0)} ≥ "
                    f"mức đặt lên tới {format_vn_number(round(float(rec_snap['order_up_to']), 1), 1)}. "
                    f"Rủi ro do tồn tại kho chỉ đủ {format_vn_number(days_of_cover, 1)} ngày, "
                    f"cần kiểm tra ngày về của {format_vn_number(plan_inputs['on_order'], 0)} đv đang về."
                )
            )
            lims = ctx.setdefault("limitations_and_skipped_checks", {})
            if isinstance(lims, dict):
                lims["purchase_request_skipped"] = f"Không lập phiếu: {skip_note}"
            return {
                "error": skip_note,
                "qty_note": skip_note,
                "purchase_request_skipped_reason": skip_note,
                "risk_recheck": risk_recheck,
            }

        if alert_level and _RISK_RANK.get(recheck_level, 0) < _RISK_RANK.get(alert_level, 0):
            recheck_note = (
                f"Kiểm tra lại trước khi lập: cảnh báo mức {_RISK_VI_LABELS.get(alert_level, alert_level)}, "
                f"tính lại theo NCC được chọn ({rec_lt} ngày, ROP {format_vn_number(recheck_rop_1d, 1)}) "
                f"là mức {_RISK_VI_LABELS.get(recheck_level, recheck_level)}."
            )
            recommendation_reason = (
                f"{recommendation_reason} {recheck_note}".strip()
                if recommendation_reason
                else recheck_note
            )

    built_lines: List[Dict[str, Any]] = []
    option_plans: List[Dict[str, Any]] = []
    for opt_key in ("FASTEST", "BALANCED", "CHEAPEST"):
        opt_data = options_map.get(opt_key)
        snap = option_snaps.get(opt_key)
        if not opt_data or not snap:
            continue
        s_id = int(opt_data["supplier_id"])
        q_id = opt_data.get("quote_id")
        if q_id:
            try:
                q_rows = execute_sql("SELECT id, base_unit_price FROM supplier_quotes WHERE id = %(qid)s LIMIT 1;", {"qid": int(q_id)})
                q_id = q_rows[0]["id"] if q_rows else None
                base_p = float(q_rows[0]["base_unit_price"]) if q_rows else float(opt_data["unit_price"])
            except Exception:
                q_id = None
                base_p = float(opt_data["unit_price"])
        else:
            base_p = float(opt_data["unit_price"])

        l_qty = int(snap["recommended_qty"])
        sup_name = opt_data.get("supplier_name") or opt_data.get("supplier_code") or f"NCC #{s_id}"
        is_rec = (opt_key == server_rec_opt)

        option_plans.append({
            "option_type": opt_key,
            "supplier_id": s_id,
            "supplier_name": sup_name,
            "is_recommended": is_rec,
            "line_qty": l_qty,
            **snap,
        })

        if l_qty <= 0:
            continue

        if int(opt_data.get("qty") or 0) == l_qty:
            l_unit_price = round(float(opt_data["unit_price"]), 2)
        elif opt_data.get("price_breaks") is not None:
            repriced = reprice_quote_for_qty(
                {"base_unit_price": base_p, "price_breaks": opt_data.get("price_breaks") or []},
                l_qty,
            )
            l_unit_price = repriced["applicable_unit_price"]
        else:
            l_unit_price = round(float(opt_data["unit_price"]), 2)

        lead_time_days = int(opt_data.get("lead_time_days", 7))
        on_time_rate = float(opt_data.get("on_time_rate", 0.85))
        score = round(float(opt_data.get("score", 80.0)), 2)
        expected_delivery = opt_data.get("expected_delivery_date") or str(biz_date + dt.timedelta(days=lead_time_days))
        confidence = round(0.5 * acc_q + 0.5 * on_time_rate, 3)
        pros = opt_data.get("pros") or ""
        trade_offs = opt_data.get("trade_offs") or ""
        opt_vi = OPTION_VI_LABELS.get(opt_key, opt_key)
        reason = (
            f"Phương án {opt_vi} (điểm {fmt_number(score, 2)}/100, giao {lead_time_days} ngày, đúng hạn {fmt_number(on_time_rate * 100, 1)}%): "
            f"{pros} {trade_offs}"
        ).strip()

        built_lines.append({
            "product_id": p_id,
            "location_id": l_id,
            "supplier_id": s_id,
            "supplier_name": sup_name,
            "quote_id": q_id,
            "option_type": opt_key,
            "qty": l_qty,
            "unit_price": l_unit_price,
            "total_after_discount": round(float(opt_data.get("total_after_discount", round(l_qty * l_unit_price, 2))), 2),
            "lead_time_days": lead_time_days,
            "on_time_rate": on_time_rate,
            "score": score,
            "needed_by_date": expected_delivery,
            "is_recommended": is_rec,
            "is_selected": is_rec,
            "confidence": confidence,
            "reason": reason,
            "forecast_run_id": f_run_id,
            "alert_id": None,
            "currency": opt_data.get("currency") or eval_res.get("currency"),
        })

    if not built_lines:
        return {
            "error": "Không có phương án nào có số lượng cần đặt lớn hơn 0."
        }

    rec_line = next((l for l in built_lines if l["is_recommended"]), built_lines[0])
    final_rec_snap = option_snaps.get(rec_line["option_type"]) or list(option_snaps.values())[0]
    order_plan = dict(final_rec_snap)
    order_plan["recommended_option"] = rec_line["option_type"]
    order_plan["options"] = option_plans
    if risk_recheck is not None:
        order_plan["risk_recheck"] = risk_recheck

    # S3.1: Chuẩn bị ảnh chụp TẤT CẢ phương án (kể cả BLOCKED)
    role_key_to_label = {"FASTEST": "nhanh_nhat", "BALANCED": "can_bang", "CHEAPEST": "re_nhat"}
    rec_supplier_id = int(rec_line["supplier_id"])
    snapshot_options: List[Dict[str, Any]] = []
    for sup_item in resolved_opt.get("all_ranked_suppliers") or []:
        sid = int(sup_item["supplier_id"])
        is_blocked = sup_item.get("compliance_status") == "BLOCKED"
        roles: List[str] = []
        if not is_blocked:
            for rk, rlabel in role_key_to_label.items():
                if rk in options_map and int(options_map[rk]["supplier_id"]) == sid:
                    roles.append(rlabel)
            if sid == rec_supplier_id:
                roles.append("khuyen_nghi")
        is_rec_opt = (not is_blocked) and (sid == rec_supplier_id)
        snapshot_options.append({
            "supplier_id": sid,
            "role_labels": roles,
            "base_unit_price": round(float(sup_item["base_unit_price"]), 2),
            "unit_price": round(float(sup_item["applicable_unit_price"]), 2),
            "net_unit_price": round(float(sup_item.get("net_unit_price", sup_item["applicable_unit_price"])), 2),
            "qty": int(sup_item["qty"]),
            "moq_used": int(sup_item["moq_used"]) if sup_item.get("moq_used") is not None else None,
            "lead_time_used": int(sup_item["lead_time_used"]) if sup_item.get("lead_time_used") is not None else None,
            "eta_date": sup_item.get("expected_delivery_date"),
            "discount_source": sup_item.get("discount_source") or "NONE",
            "discount_pct": float(sup_item.get("discount_pct", 0) or 0),
            "discount_clause": sup_item.get("discount_clause"),
            "total_before_discount": round(float(sup_item.get("total_before_discount", 0) or 0), 2),
            "total_after_discount": round(float(sup_item.get("total_after_discount", 0) or 0), 2),
            "score": round(float(sup_item["composite_score"]), 2) if sup_item.get("composite_score") is not None else None,
            "compliance_status": sup_item.get("compliance_status") or "OK",
            "compliance_checks": sup_item.get("compliance_checks") or [],
            "order_plan": (
                _build_plan_snap(sup_item["order_plan"])
                if isinstance(sup_item.get("order_plan"), dict)
                else None
            ),
            "no_history": bool(sup_item.get("no_history", False)),
            "is_recommended": is_rec_opt,
            "is_selected": is_rec_opt,
        })

    total_val = round(float(rec_line.get("total_after_discount", round(rec_line["qty"] * rec_line["unit_price"], 2))), 2)
    currency = _lookup_quote_currency(rec_line["quote_id"], p_id, l_id, rec_line.get("currency"))

    rec_opt_vi = OPTION_VI_LABELS.get(rec_line["option_type"], rec_line["option_type"])
    sup_clean = _supplier_display(rec_line["supplier_name"])
    sup_label = f"NCC {sup_clean}" if sup_clean else rec_line["supplier_name"]

    final_summary = (
        f"Đề xuất mua {fmt_number(rec_line['qty'], 0)} đv {sku_code} tại {store_code}. "
        f"Khuyến nghị phương án {rec_opt_vi} — {sup_label}, "
        f"{fmt_money(rec_line['unit_price'], currency)}/đv, giao dự kiến {fmt_date(rec_line['needed_by_date'])}. "
        f"Tổng {fmt_money(total_val, currency)}."
    )

    raw_llm_note = (summary or kwargs.get("summary") or "").strip()
    agent_note = _validate_agent_note(
        raw_note=raw_llm_note,
        rec_supplier_id=rec_line["supplier_id"],
        rec_supplier_name=rec_line["supplier_name"],
        eval_res=eval_res,
        ctx=ctx,
    )

    pr_res = _insert_pr_and_lines(
        built_lines=built_lines,
        total_val=total_val,
        currency=currency,
        final_summary=final_summary,
        agent_note=agent_note,
        stockout_date_estimate=stockout_date_estimate,
        business_date=str(biz_date),
        recommendation_basis=recommendation_basis,
        recommendation_reason=recommendation_reason,
        order_plan=order_plan,
        snapshot_options=snapshot_options,
        run_id=run_id,
        actor_id=actor_id,
        audit_today=audit_today,
    )
    # Đính kèm dữ liệu đánh giá phương án & hợp đồng để build_answer_slots/verify_answer_numbers luôn có đủ ngay cả khi LLM gọi thẳng create_purchase_request
    pr_res["options"] = options_map
    pr_res["all_ranked_suppliers"] = resolved_opt.get("all_ranked_suppliers") or []
    pr_res["sku_code"] = sku_code
    pr_res["store_code"] = store_code
    return pr_res


def _insert_pr_and_lines(
    built_lines: List[Dict[str, Any]],
    total_val: float,
    currency: str,
    final_summary: str,
    agent_note: Optional[str],
    stockout_date_estimate: Optional[str],
    run_id: Optional[int],
    actor_id: Optional[int],
    audit_today: dt.date,
    business_date: Optional[str] = None,
    recommendation_basis: Optional[str] = None,
    recommendation_reason: Optional[str] = None,
    order_plan: Optional[Dict[str, Any]] = None,
    snapshot_options: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    prefix = f"PR-{audit_today:%Y%m%d}-"
    seq_rows = execute_sql(
        """SELECT COALESCE(MAX(CAST(SUBSTRING(code FROM 13) AS INTEGER)), 0) AS max_seq
           FROM purchase_requests
           WHERE code LIKE %(prefix)s AND SUBSTRING(code FROM 13) ~ '^[0-9]+$'""",
        {"prefix": f"{prefix}%"},
    )
    seq = (seq_rows[0]["max_seq"] if seq_rows else 0) + 1
    code = f"{prefix}{seq:04d}"

    if not actor_id:
        user_rows = execute_sql("SELECT id FROM users ORDER BY id ASC LIMIT 1")
        actor_id = user_rows[0]["id"] if user_rows else None

    pr_settings_version = get_current_settings_version()

    with get_db() as session:
        ins_req_sql = """
            INSERT INTO purchase_requests (
                code, status, total_value, currency, summary,
                agent_note, business_date, stockout_date_estimate,
                recommendation_basis, recommendation_reason, order_plan,
                settings_version, created_by_run_id, created_by_user, created_at
            ) VALUES (
                %(code)s, 'DRAFT', %(total_value)s, %(currency)s, %(summary)s,
                %(agent_note)s, %(business_date)s, %(stockout_date_estimate)s,
                %(recommendation_basis)s, %(recommendation_reason)s, %(order_plan)s::jsonb,
                %(settings_version)s, %(run_id)s, %(actor_id)s, now()
            ) RETURNING id;
        """
        result = session.execute(
            text(ins_req_sql),
            {
                "code": code,
                "total_value": total_val,
                "currency": currency,
                "summary": final_summary,
                "agent_note": agent_note,
                "business_date": business_date,
                "stockout_date_estimate": stockout_date_estimate,
                "recommendation_basis": recommendation_basis,
                "recommendation_reason": recommendation_reason,
                "order_plan": json.dumps(order_plan, ensure_ascii=False) if order_plan is not None else None,
                "settings_version": pr_settings_version,
                "run_id": run_id,
                "actor_id": actor_id,
            }
        )
        request_id = result.fetchone()[0]

        ins_line_sql = """
            INSERT INTO purchase_request_lines (
                request_id, product_id, location_id, supplier_id, quote_id,
                option_type, qty, unit_price, needed_by_date,
                is_recommended, is_selected, score, confidence, reason,
                forecast_run_id, alert_id
            ) VALUES (
                %(request_id)s, %(product_id)s, %(location_id)s, %(supplier_id)s, %(quote_id)s,
                %(option_type)s, %(qty)s, %(unit_price)s, %(needed_by_date)s,
                %(is_recommended)s, %(is_selected)s, %(score)s, %(confidence)s, %(reason)s,
                %(forecast_run_id)s, %(alert_id)s
            ) RETURNING id;
        """

        inserted_lines = []
        for line in built_lines:
            line_res = session.execute(
                text(ins_line_sql),
                {
                    "request_id": request_id,
                    "product_id": line["product_id"],
                    "location_id": line["location_id"],
                    "supplier_id": line["supplier_id"],
                    "quote_id": line["quote_id"],
                    "option_type": line["option_type"],
                    "qty": line["qty"],
                    "unit_price": line["unit_price"],
                    "needed_by_date": line["needed_by_date"],
                    "is_recommended": line["is_recommended"],
                    "is_selected": line["is_selected"],
                    "score": line.get("score"),
                    "confidence": line["confidence"],
                    "reason": line["reason"],
                    "forecast_run_id": line["forecast_run_id"],
                    "alert_id": line.get("alert_id"),
                }
            )
            inserted_lines.append(line_res.fetchone()[0])

        if snapshot_options:
            ins_opt_sql = """
                INSERT INTO purchase_request_options (
                    purchase_request_id, supplier_id, role_labels,
                    base_unit_price, unit_price, net_unit_price, qty,
                    moq_used, lead_time_used, eta_date,
                    discount_source, discount_pct, discount_clause,
                    total_before_discount, total_after_discount, score,
                    compliance_status, compliance_checks, order_plan, no_history,
                    is_recommended, is_selected
                ) VALUES (
                    %(pr_id)s, %(supplier_id)s, %(role_labels)s,
                    %(base_unit_price)s, %(unit_price)s, %(net_unit_price)s, %(qty)s,
                    %(moq_used)s, %(lead_time_used)s, %(eta_date)s,
                    %(discount_source)s, %(discount_pct)s, %(discount_clause)s,
                    %(total_before_discount)s, %(total_after_discount)s, %(score)s,
                    %(compliance_status)s, %(compliance_checks)s::jsonb, %(order_plan)s::jsonb, %(no_history)s,
                    %(is_recommended)s, %(is_selected)s
                )
            """
            for opt in snapshot_options:
                session.execute(
                    text(ins_opt_sql),
                    {
                        "pr_id": request_id,
                        "supplier_id": opt["supplier_id"],
                        "role_labels": opt["role_labels"],
                        "base_unit_price": opt["base_unit_price"],
                        "unit_price": opt["unit_price"],
                        "net_unit_price": opt["net_unit_price"],
                        "qty": opt["qty"],
                        "moq_used": opt["moq_used"],
                        "lead_time_used": opt["lead_time_used"],
                        "eta_date": opt["eta_date"],
                        "discount_source": opt["discount_source"],
                        "discount_pct": opt["discount_pct"],
                        "discount_clause": opt["discount_clause"],
                        "total_before_discount": opt["total_before_discount"],
                        "total_after_discount": opt["total_after_discount"],
                        "score": opt["score"],
                        "compliance_status": opt["compliance_status"],
                        "compliance_checks": json.dumps(opt["compliance_checks"], ensure_ascii=False),
                        "order_plan": (
                            json.dumps(opt["order_plan"], ensure_ascii=False)
                            if opt.get("order_plan") is not None
                            else None
                        ),
                        "no_history": opt["no_history"],
                        "is_recommended": opt["is_recommended"],
                        "is_selected": opt["is_selected"],
                    },
                )

    rec_line = next((l for l in built_lines if l["is_recommended"]), built_lines[0])
    return {
        "request_id": request_id,
        "code": code,
        "status": "DRAFT",
        "total_value": total_val,
        "total_value_display": fmt_money(total_val, currency),
        "qty": rec_line.get("qty"),
        "qty_display": format_vn_number(rec_line.get("qty"), 1) if rec_line.get("qty") is not None else None,
        "unit_price": rec_line.get("unit_price"),
        "unit_price_display": fmt_money(rec_line.get("unit_price"), currency) if rec_line.get("unit_price") is not None else None,
        "currency": currency,
        "lines_count": len(inserted_lines),
        "recommended_option": rec_line.get("option_type"),
        "recommendation_basis": recommendation_basis,
        "recommendation_reason": recommendation_reason,
        "order_plan": order_plan,
        "business_date": business_date,
        "settings_version": pr_settings_version,
        "summary": final_summary,
        "agent_note": agent_note,
        "stockout_date_estimate": stockout_date_estimate,
        "created_at": str(dt.datetime.now()),
    }


def _legacy_create_from_lines(
    lines: List[Dict[str, Any]],
    summary: Optional[str] = None,
    run_id: Optional[int] = None,
    actor_id: Optional[int] = None,
    **kwargs
) -> Dict[str, Any]:
    from backend.core.contract_compliance import check_option_compliance

    _ensure_schema_migrations()
    biz_date = resolve_business_date(None)
    audit_today = dt.date.today()
    final_summary = summary or kwargs.get("summary") or "Phiếu đề xuất mua hàng tự động tạo bởi AI Procurement Agent."
    recommended_line = next((line for line in lines if line.get("is_recommended")), lines[0])
    unit_p = round(float(recommended_line.get("unit_price") or 1.89), 2)
    qty = int(recommended_line.get("qty") or recommended_line.get("quantity") or 100)

    # S2.5: Chốt chặn trong code không cho lập phiếu với phương án BLOCKED kể cả đường legacy
    rec_pid, rec_sku = _resolve_product(recommended_line.get("product_id") or 1)
    rec_lid, rec_store = _resolve_location(recommended_line.get("location_id") or 1)
    rec_sid = _resolve_sid(recommended_line.get("supplier_id") or 1)
    if rec_sku and rec_store:
        sup_meta = execute_sql(
            "SELECT moq, lead_time_days FROM suppliers WHERE id = %(sid)s LIMIT 1",
            {"sid": rec_sid},
        )
        s_moq = int(sup_meta[0]["moq"]) if sup_meta else 1
        s_lt = int(sup_meta[0]["lead_time_days"]) if sup_meta else 7
        comp = check_option_compliance(
            None,
            supplier_id=rec_sid,
            sku_code=rec_sku,
            store_code=rec_store,
            unit_price=unit_p,
            qty=qty,
            data_moq=s_moq,
            data_lead_time_days=s_lt,
            as_of=biz_date,
        )
        if comp["status"] == "BLOCKED":
            hard_msgs = [c["message_vi"] for c in comp["checks"] if c.get("severity") == "HARD"]
            return {
                "error": "OPTION_BLOCKED",
                "status_code": 422,
                "message": f"Phương án bị chặn do vi phạm hợp đồng: {'; '.join(hard_msgs)}",
                "compliance_checks": comp["checks"],
            }

    total_val = round(qty * unit_p, 2)

    p_id0 = _resolve_pid(recommended_line.get("product_id") or 1)
    l_id0 = _resolve_lid(recommended_line.get("location_id") or 1)
    currency = _lookup_quote_currency(recommended_line.get("quote_id"), p_id0, l_id0, recommended_line.get("currency"))

    built_lines = []
    for line in lines:
        p_id = _resolve_pid(line.get("product_id") or 1)
        l_id = _resolve_lid(line.get("location_id") or 1)
        s_id = _resolve_sid(line.get("supplier_id") or 1)
        q_id = line.get("quote_id")
        if q_id:
            try:
                q_rows = execute_sql("SELECT id FROM supplier_quotes WHERE id = %(qid)s LIMIT 1;", {"qid": int(q_id)})
                q_id = q_rows[0]["id"] if q_rows else None
            except Exception:
                q_id = None

        opt_type = line.get("option_type") or "BALANCED"
        if opt_type not in ("CHEAPEST", "FASTEST", "BALANCED", "MANUAL"):
            opt_type = "BALANCED"

        l_qty = int(line.get("qty") or line.get("quantity") or 100)
        l_unit_price = round(float(line.get("unit_price") or 1.89), 2)
        needed_by = line.get("needed_by_date") or str(biz_date + dt.timedelta(days=7))
        f_run_id = line.get("forecast_run_id")
        if f_run_id:
            try:
                fr_rows = execute_sql("SELECT id FROM forecast_runs WHERE id = %(frid)s AND is_valid = TRUE LIMIT 1;", {"frid": int(f_run_id)})
                f_run_id = fr_rows[0]["id"] if fr_rows else None
            except Exception:
                f_run_id = None

        confidence = line.get("confidence")
        if confidence is None:
            acc_q, f_run_id = _compute_acc_quantile(p_id, l_id, f_run_id)
            perf_rows = execute_sql(
                "SELECT on_time_rate FROM supplier_evaluations WHERE supplier_id = %(s)s ORDER BY period_end DESC LIMIT 1",
                {"s": s_id}
            )
            on_time = float(perf_rows[0]["on_time_rate"]) if perf_rows and perf_rows[0]["on_time_rate"] else 0.85
            confidence = round(0.5 * acc_q + 0.5 * on_time, 3)

        built_lines.append({
            "product_id": p_id,
            "location_id": l_id,
            "supplier_id": s_id,
            "quote_id": q_id,
            "option_type": opt_type,
            "qty": l_qty,
            "unit_price": l_unit_price,
            "needed_by_date": needed_by,
            "is_recommended": bool(line.get("is_recommended", False)),
            "is_selected": bool(line.get("is_selected", False)),
            "score": line.get("score"),
            "confidence": confidence,
            "reason": line.get("reason", "Đề xuất bổ sung tồn kho tự động theo chính sách ROP."),
            "forecast_run_id": f_run_id,
            "alert_id": line.get("alert_id"),
        })

    return _insert_pr_and_lines(
        built_lines=built_lines,
        total_val=total_val,
        currency=currency,
        final_summary=final_summary,
        agent_note=None,
        stockout_date_estimate=None,
        business_date=str(biz_date),
        run_id=run_id,
        actor_id=actor_id,
        audit_today=audit_today,
    )
