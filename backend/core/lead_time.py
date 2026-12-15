import datetime as dt
import logging
import math
from typing import Any, Dict, List, Optional, Union

from backend.core.business_date import get_active_forecast_run, resolve_business_date
from backend.core.database import execute_sql, get_db, text
from backend.core.settings import get_setting
from backend.core.vn_format import fmt_date, fmt_money, fmt_number, format_vn_number

logger = logging.getLogger("procurement_backend")
_POLICY_LT_SCHEMA_READY = False


def _to_date_str(business_date: Optional[Union[str, dt.date]] = None) -> str:
    if business_date is None:
        return str(resolve_business_date())
    if isinstance(business_date, dt.date):
        return business_date.isoformat()
    return dt.date.fromisoformat(str(business_date)[:10]).isoformat()


def ensure_policy_lead_time_schema() -> None:
    """Đảm bảo cột inventory_policies.lead_time_days và bảng inventory_policy_changes tồn tại (idempotent)."""
    global _POLICY_LT_SCHEMA_READY
    if _POLICY_LT_SCHEMA_READY:
        return
    with get_db() as session:
        session.execute(
            text("ALTER TABLE inventory_policies ADD COLUMN IF NOT EXISTS lead_time_days INTEGER CHECK (lead_time_days >= 0);")
        )
        session.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS inventory_policy_changes (
                    id          BIGSERIAL PRIMARY KEY,
                    product_id  BIGINT NOT NULL REFERENCES products(id),
                    location_id BIGINT NOT NULL REFERENCES locations(id),
                    field       VARCHAR(50) NOT NULL,
                    old_value   TEXT,
                    new_value   TEXT,
                    reason      TEXT NOT NULL,
                    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
                );
                """
            )
        )
    _POLICY_LT_SCHEMA_READY = True


def _get_valid_quote_for_supplier(
    product_id: int,
    location_id: int,
    supplier_id: int,
    eff_date: str,
) -> Optional[Dict[str, Any]]:
    rows = execute_sql(
        """SELECT sq.id AS quote_id, sq.lead_time_days, sq.supplier_id,
                  s.code AS supplier_code, s.name AS supplier_name
           FROM supplier_quotes sq
           JOIN suppliers s ON s.id = sq.supplier_id
           WHERE sq.product_id = %(p)s
             AND (sq.location_id = %(l)s OR sq.location_id IS NULL)
             AND sq.supplier_id = %(sid)s
             AND sq.valid_from <= %(d)s
             AND (sq.valid_to IS NULL OR sq.valid_to >= %(d)s)
           ORDER BY (sq.location_id IS NULL) ASC, sq.valid_from DESC, sq.id DESC
           LIMIT 1""",
        {"p": int(product_id), "l": int(location_id), "sid": int(supplier_id), "d": eff_date},
    )
    return rows[0] if rows else None


def resolve_lead_time(
    product_id: int,
    location_id: int,
    business_date: Optional[Union[str, dt.date]] = None,
) -> Dict[str, Any]:
    """
    Nguồn duy nhất cho thời gian giao hàng (lead_time_days) của cặp (product_id, location_id).
    Ưu tiên báo giá hiệu lực của nhà cung cấp mặc định; chỉ dùng POLICY_FALLBACK khi thiếu báo giá hiệu lực.
    """
    ensure_policy_lead_time_schema()
    eff_date = _to_date_str(business_date)

    pol_rows = execute_sql(
        """SELECT ip.lead_time_days AS policy_lead_time_days,
                  ip.default_supplier_id,
                  s.code AS supplier_code,
                  s.name AS supplier_name,
                  s.lead_time_days AS supplier_lead_time_days
           FROM inventory_policies ip
           LEFT JOIN suppliers s ON s.id = ip.default_supplier_id
           WHERE ip.product_id = %(p)s AND ip.location_id = %(l)s
           LIMIT 1""",
        {"p": int(product_id), "l": int(location_id)},
    )
    pol = pol_rows[0] if pol_rows else None
    def_sup_id = pol.get("default_supplier_id") if pol else None

    if def_sup_id is not None:
        q = _get_valid_quote_for_supplier(int(product_id), int(location_id), int(def_sup_id), eff_date)
        if q is not None:
            return {
                "lead_time_days": int(q["lead_time_days"]),
                "supplier_id": int(q["supplier_id"]),
                "supplier_code": str(q["supplier_code"]),
                "supplier_name": str(q["supplier_name"]),
                "quote_id": int(q["quote_id"]),
                "source": "DEFAULT_SUPPLIER_QUOTE",
            }

    if pol and pol.get("policy_lead_time_days") is not None:
        fallback_lt = int(pol["policy_lead_time_days"])
    elif pol and pol.get("supplier_lead_time_days") is not None:
        fallback_lt = int(pol["supplier_lead_time_days"])
    else:
        fallback_lt = 7

    logger.warning(
        "POLICY_FALLBACK: Không tìm thấy báo giá hiệu lực tại %s cho NCC mặc định (product_id=%s, location_id=%s, supplier_id=%s); dùng lead_time_days=%s.",
        eff_date,
        product_id,
        location_id,
        def_sup_id,
        fallback_lt,
    )
    return {
        "lead_time_days": fallback_lt,
        "supplier_id": int(def_sup_id) if def_sup_id is not None else None,
        "supplier_code": pol.get("supplier_code") if pol else None,
        "supplier_name": pol.get("supplier_name") if pol else None,
        "quote_id": None,
        "source": "POLICY_FALLBACK",
    }


def check_policy_consistency(
    business_date: Optional[Union[str, dt.date]] = None,
) -> List[Dict[str, Any]]:
    """
    Trả danh sách các cặp SKU × cửa hàng mà:
    - nhà cung cấp mặc định không có báo giá hiệu lực tại business_date, HOẶC
    - inventory_policies.lead_time_days khác lead_time_days trên báo giá hiệu lực của NCC mặc định.
    """
    ensure_policy_lead_time_schema()
    eff_date = _to_date_str(business_date)

    policies = execute_sql(
        """SELECT ip.product_id, ip.location_id, ip.lead_time_days AS policy_lead_time_days,
                  ip.default_supplier_id,
                  p.sku_code, l.code AS store_code,
                  s.code AS supplier_code, s.name AS supplier_name
           FROM inventory_policies ip
           JOIN products p ON p.id = ip.product_id
           JOIN locations l ON l.id = ip.location_id
           LEFT JOIN suppliers s ON s.id = ip.default_supplier_id
           ORDER BY p.sku_code, l.code"""
    )

    issues: List[Dict[str, Any]] = []
    for pol in policies:
        pid = int(pol["product_id"])
        lid = int(pol["location_id"])
        def_sup_id = pol.get("default_supplier_id")
        pol_lt = pol.get("policy_lead_time_days")

        q = (
            _get_valid_quote_for_supplier(pid, lid, int(def_sup_id), eff_date)
            if def_sup_id is not None
            else None
        )
        if q is None:
            any_q = execute_sql(
                """SELECT id FROM supplier_quotes
                   WHERE product_id = %(p)s
                     AND (location_id = %(l)s OR location_id IS NULL)
                     AND valid_from <= %(d)s
                     AND (valid_to IS NULL OR valid_to >= %(d)s)
                   LIMIT 1""",
                {"p": pid, "l": lid, "d": eff_date},
            )
            issues.append(
                {
                    "product_id": pid,
                    "location_id": lid,
                    "sku_code": pol["sku_code"],
                    "store_code": pol["store_code"],
                    "issue": "DEFAULT_SUPPLIER_NO_VALID_QUOTE",
                    "policy_lead_time_days": int(pol_lt) if pol_lt is not None else None,
                    "default_supplier_id": int(def_sup_id) if def_sup_id is not None else None,
                    "default_supplier_code": pol.get("supplier_code"),
                    "quote_id": None,
                    "quote_lead_time_days": None,
                    "has_any_valid_quote": bool(any_q),
                }
            )
            continue

        q_lt = int(q["lead_time_days"])
        if pol_lt is None or int(pol_lt) != q_lt:
            issues.append(
                {
                    "product_id": pid,
                    "location_id": lid,
                    "sku_code": pol["sku_code"],
                    "store_code": pol["store_code"],
                    "issue": "LEAD_TIME_MISMATCH",
                    "policy_lead_time_days": int(pol_lt) if pol_lt is not None else None,
                    "default_supplier_id": int(def_sup_id),
                    "default_supplier_code": pol.get("supplier_code"),
                    "quote_id": int(q["quote_id"]),
                    "quote_lead_time_days": q_lt,
                    "has_any_valid_quote": True,
                }
            )

        dom_info = _check_default_supplier_dominance(pid, lid, int(def_sup_id), eff_date)
        if dom_info is not None:
            issues.append(
                {
                    "product_id": pid,
                    "location_id": lid,
                    "sku_code": pol["sku_code"],
                    "store_code": pol["store_code"],
                    "issue": "DEFAULT_SUPPLIER_DOMINATED",
                    "policy_lead_time_days": int(pol_lt) if pol_lt is not None else None,
                    "default_supplier_id": int(def_sup_id),
                    "default_supplier_code": pol.get("supplier_code"),
                    "quote_id": int(q["quote_id"]),
                    "quote_lead_time_days": q_lt,
                    "has_any_valid_quote": True,
                    "ref_qty": dom_info["ref_qty"],
                    "dominated_by": [d["supplier_code"] for d in dom_info["dominators"]],
                    "recommended_supplier_code": dom_info["best"]["supplier_code"],
                    "recommended_score": dom_info["best"]["composite_score"],
                }
            )
    return issues


def _find_dominating_suppliers(
    def_q: Dict[str, Any],
    scored_quotes: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Tìm các NCC có báo giá hiệu lực lấn át NCC mặc định (giá ≤, giao ≤, đúng hạn ≥, và ít nhất 1 chỉ số tốt hơn hẳn)."""
    doms: List[Dict[str, Any]] = []
    dp = float(def_q["applicable_unit_price"])
    dl = int(def_q["lead_time_days"])
    do = float(def_q["on_time_rate"])
    def_sid = int(def_q["supplier_id"])
    for b in scored_quotes:
        if int(b["supplier_id"]) == def_sid:
            continue
        bp = float(b["applicable_unit_price"])
        bl = int(b["lead_time_days"])
        bo = float(b["on_time_rate"])
        if bp <= dp and bl <= dl and bo >= do and (bp < dp or bl < dl or bo > do):
            doms.append(b)
    return doms


def _pick_best_scored_supplier(scored_quotes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Chọn NCC có điểm tổng hợp cao nhất; bằng điểm thì chọn bên giao chậm hơn."""
    return max(
        scored_quotes,
        key=lambda x: (
            float(x["composite_score"]),
            int(x["lead_time_days"]),
            -float(x["applicable_unit_price"]),
            int(x["supplier_id"]),
        ),
    )


def _check_default_supplier_dominance(
    product_id: int,
    location_id: int,
    default_supplier_id: int,
    eff_date: str,
) -> Optional[Dict[str, Any]]:
    from backend.agent.tools.supplier_options import score_supplier_quotes
    from backend.agent.tools.supplier_quotes import reprice_quote_for_qty

    valid_quotes = _load_valid_quotes_with_breaks(product_id, location_id, eff_date)
    if len(valid_quotes) < 2:
        return None
    ref_qty = _fixed_ref_qty_28d(product_id, location_id, eff_date)
    repriced = [reprice_quote_for_qty(q, ref_qty) for q in valid_quotes]
    scored = score_supplier_quotes(repriced)
    def_q = next((q for q in scored if int(q["supplier_id"]) == int(default_supplier_id)), None)
    if def_q is None:
        return None
    dominators = _find_dominating_suppliers(def_q, scored)
    if not dominators:
        return None
    best = _pick_best_scored_supplier(scored)
    return {
        "ref_qty": ref_qty,
        "default_quote": def_q,
        "dominators": dominators,
        "best": best,
        "scored": scored,
    }


def _load_valid_quotes_with_breaks(product_id: int, location_id: int, eff_date: str) -> List[Dict[str, Any]]:
    rows = execute_sql(
        """SELECT sq.id AS quote_id, sq.supplier_id, sq.base_unit_price, sq.currency,
                  sq.lead_time_days, sq.moq, sq.valid_from, sq.valid_to,
                  s.code AS supplier_code, s.name AS supplier_name,
                  se.on_time_rate, se.defect_rate, se.total_score,
                  qpb.min_qty, qpb.unit_price AS break_unit_price
           FROM supplier_quotes sq
           JOIN suppliers s ON s.id = sq.supplier_id
           LEFT JOIN (
               SELECT DISTINCT ON (supplier_id) supplier_id, on_time_rate, defect_rate, total_score
               FROM supplier_evaluations
               ORDER BY supplier_id, period_end DESC
           ) se ON se.supplier_id = sq.supplier_id
           LEFT JOIN quote_price_breaks qpb ON qpb.quote_id = sq.id
           WHERE sq.product_id = %(p)s
             AND (sq.location_id = %(l)s OR sq.location_id IS NULL)
             AND sq.valid_from <= %(d)s
             AND (sq.valid_to IS NULL OR sq.valid_to >= %(d)s)
           ORDER BY sq.supplier_id, (sq.location_id IS NULL) ASC, sq.valid_from DESC, sq.id DESC, qpb.min_qty ASC""",
        {"p": int(product_id), "l": int(location_id), "d": eff_date},
    )
    by_sup: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        sid = int(r["supplier_id"])
        qid = int(r["quote_id"])
        if sid not in by_sup:
            by_sup[sid] = {
                "quote_id": qid,
                "supplier_id": sid,
                "supplier_code": r["supplier_code"],
                "supplier_name": r["supplier_name"],
                "base_unit_price": float(r["base_unit_price"]),
                "currency": str(r["currency"]).strip(),
                "lead_time_days": int(r["lead_time_days"]),
                "moq": int(r["moq"]),
                "on_time_rate": float(r["on_time_rate"]) if r["on_time_rate"] is not None else 0.85,
                "defect_rate": float(r["defect_rate"]) if r["defect_rate"] is not None else 0.02,
                "price_breaks": [],
            }
        if by_sup[sid]["quote_id"] == qid and r["min_qty"] is not None and r["break_unit_price"] is not None:
            by_sup[sid]["price_breaks"].append(
                {"min_qty": int(r["min_qty"]), "unit_price": float(r["break_unit_price"])}
            )
    return list(by_sup.values())


def _fixed_ref_qty_28d(product_id: int, location_id: int, eff_date: str) -> int:
    active_run = get_active_forecast_run()
    if active_run:
        fc = execute_sql(
            """SELECT SUM(COALESCE(mean, p50)) AS total_demand
               FROM demand_forecasts
               WHERE run_id = %(rid)s AND product_id = %(p)s AND location_id = %(l)s""",
            {"rid": int(active_run["id"]), "p": int(product_id), "l": int(location_id)},
        )
        if fc and fc[0].get("total_demand") is not None:
            return max(1, int(math.ceil(float(fc[0]["total_demand"]))))
    hist = execute_sql(
        """SELECT SUM(qty_sold) AS sum_qty
           FROM (
               SELECT qty_sold FROM demand_history
               WHERE product_id = %(p)s AND location_id = %(l)s AND sale_date <= %(d)s
               ORDER BY sale_date DESC LIMIT 28
           ) t""",
        {"p": int(product_id), "l": int(location_id), "d": eff_date},
    )
    if hist and hist[0].get("sum_qty") is not None:
        return max(1, int(math.ceil(float(hist[0]["sum_qty"]))))
    return 1


def sync_policy_lead_times(
    business_date: Optional[Union[str, dt.date]] = None,
) -> Dict[str, Any]:
    """
    Migration dữ liệu idempotent (A2):
    - NCC mặc định có báo giá hiệu lực & lead_time khớp: giữ nguyên.
    - NCC mặc định có báo giá hiệu lực & lead_time lệch (hoặc NULL): cập nhật inventory_policies.lead_time_days.
    - NCC mặc định không có báo giá hiệu lực: đổi default_supplier_id sang NCC điểm tổng hợp cao nhất
      (cố định ref_qty = ceil(total_mean 28 ngày), hòa điểm chọn giao chậm hơn) rồi cập nhật lead_time_days.
    - SKU không có báo giá hiệu lực nào: giữ nguyên, ghi vào no_valid_quotes.
    Mọi thay đổi đều ghi 1 dòng vào inventory_policy_changes.
    """
    from backend.agent.tools.supplier_options import score_supplier_quotes
    from backend.agent.tools.supplier_quotes import reprice_quote_for_qty

    ensure_policy_lead_time_schema()
    eff_date = _to_date_str(business_date)

    policies = execute_sql(
        """SELECT ip.product_id, ip.location_id, ip.lead_time_days, ip.default_supplier_id,
                  p.sku_code, l.code AS store_code,
                  s.code AS supplier_code
           FROM inventory_policies ip
           JOIN products p ON p.id = ip.product_id
           JOIN locations l ON l.id = ip.location_id
           LEFT JOIN suppliers s ON s.id = ip.default_supplier_id
           ORDER BY p.sku_code, l.code"""
    )

    changes: List[Dict[str, Any]] = []
    no_valid_quotes: List[Dict[str, Any]] = []

    with get_db() as session:
        for pol in policies:
            pid = int(pol["product_id"])
            lid = int(pol["location_id"])
            old_lt = pol.get("lead_time_days")
            old_sup_id = pol.get("default_supplier_id")
            old_sup_code = pol.get("supplier_code")

            def_q = (
                _get_valid_quote_for_supplier(pid, lid, int(old_sup_id), eff_date)
                if old_sup_id is not None
                else None
            )

            if def_q is not None:
                new_lt = int(def_q["lead_time_days"])
                if old_lt is None or int(old_lt) != new_lt:
                    reason = f"Đồng bộ thời gian giao theo NCC mặc định {def_q['supplier_code']}, báo giá #{def_q['quote_id']}"
                    session.execute(
                        text(
                            "UPDATE inventory_policies SET lead_time_days = %(lt)s WHERE product_id = %(p)s AND location_id = %(l)s"
                        ),
                        {"lt": new_lt, "p": pid, "l": lid},
                    )
                    session.execute(
                        text(
                            """INSERT INTO inventory_policy_changes
                               (product_id, location_id, field, old_value, new_value, reason)
                               VALUES (%(p)s, %(l)s, 'lead_time_days', %(old)s, %(new)s, %(reason)s)"""
                        ),
                        {
                            "p": pid,
                            "l": lid,
                            "old": str(old_lt) if old_lt is not None else None,
                            "new": str(new_lt),
                            "reason": reason,
                        },
                    )
                    changes.append(
                        {
                            "sku_code": pol["sku_code"],
                            "store_code": pol["store_code"],
                            "field": "lead_time_days",
                            "old_value": str(old_lt) if old_lt is not None else None,
                            "new_value": str(new_lt),
                            "reason": reason,
                        }
                    )
                continue

            # Trường hợp 3 & 4: NCC mặc định không có báo giá hiệu lực
            valid_quotes = _load_valid_quotes_with_breaks(pid, lid, eff_date)
            if not valid_quotes:
                no_valid_quotes.append(
                    {
                        "product_id": pid,
                        "location_id": lid,
                        "sku_code": pol["sku_code"],
                        "store_code": pol["store_code"],
                    }
                )
                continue

            ref_qty = _fixed_ref_qty_28d(pid, lid, eff_date)
            repriced = [reprice_quote_for_qty(q, ref_qty) for q in valid_quotes]
            scored = score_supplier_quotes(repriced)
            # Điểm cao nhất; bằng điểm chọn giao chậm hơn để cảnh báo thận trọng hơn
            best = max(
                scored,
                key=lambda x: (
                    float(x["composite_score"]),
                    int(x["lead_time_days"]),
                    -float(x["applicable_unit_price"]),
                    int(x["supplier_id"]),
                ),
            )
            new_sup_id = int(best["supplier_id"])
            new_sup_code = str(best["supplier_code"])
            new_lt = int(best["lead_time_days"])
            qid = int(best["quote_id"])

            session.execute(
                text(
                    """UPDATE inventory_policies
                       SET default_supplier_id = %(sid)s, lead_time_days = %(lt)s
                       WHERE product_id = %(p)s AND location_id = %(l)s"""
                ),
                {"sid": new_sup_id, "lt": new_lt, "p": pid, "l": lid},
            )

            sup_reason = (
                f"Đổi NCC mặc định từ {old_sup_code or 'trống'} sang {new_sup_code} "
                f"(điểm {format_vn_number(best['composite_score'], 2)}, ref_qty={ref_qty}, báo giá #{qid}) "
                f"do NCC mặc định cũ không có báo giá hiệu lực tại {eff_date}"
            )
            session.execute(
                text(
                    """INSERT INTO inventory_policy_changes
                       (product_id, location_id, field, old_value, new_value, reason)
                       VALUES (%(p)s, %(l)s, 'default_supplier_id', %(old)s, %(new)s, %(reason)s)"""
                ),
                {
                    "p": pid,
                    "l": lid,
                    "old": str(old_sup_id) if old_sup_id is not None else None,
                    "new": str(new_sup_id),
                    "reason": sup_reason,
                },
            )
            changes.append(
                {
                    "sku_code": pol["sku_code"],
                    "store_code": pol["store_code"],
                    "field": "default_supplier_id",
                    "old_value": str(old_sup_id) if old_sup_id is not None else None,
                    "new_value": str(new_sup_id),
                    "reason": sup_reason,
                }
            )

            if old_lt is None or int(old_lt) != new_lt:
                lt_reason = f"Đồng bộ thời gian giao theo NCC mặc định {new_sup_code}, báo giá #{qid}"
                session.execute(
                    text(
                        """INSERT INTO inventory_policy_changes
                           (product_id, location_id, field, old_value, new_value, reason)
                           VALUES (%(p)s, %(l)s, 'lead_time_days', %(old)s, %(new)s, %(reason)s)"""
                    ),
                    {
                        "p": pid,
                        "l": lid,
                        "old": str(old_lt) if old_lt is not None else None,
                        "new": str(new_lt),
                        "reason": lt_reason,
                    },
                )
                changes.append(
                    {
                        "sku_code": pol["sku_code"],
                        "store_code": pol["store_code"],
                        "field": "lead_time_days",
                        "old_value": str(old_lt) if old_lt is not None else None,
                        "new_value": str(new_lt),
                        "reason": lt_reason,
                    }
                )

    return {
        "business_date": eff_date,
        "changes_count": len(changes),
        "changes": changes,
        "no_valid_quotes": no_valid_quotes,
    }


def replace_dominated_default_suppliers(
    business_date: Optional[Union[str, dt.date]] = None,
) -> Dict[str, Any]:
    """
    Migration dữ liệu idempotent (A1):
    Đổi default_supplier_id sang NCC có điểm tổng hợp cao nhất (bằng điểm chọn giao chậm hơn)
    CHỈ KHI NCC mặc định hiện tại bị lấn át tại ngày nghiệp vụ, sau đó đồng bộ lead_time_days.
    Mọi thay đổi đều ghi vào inventory_policy_changes kèm giá trị cũ.
    """
    ensure_policy_lead_time_schema()
    eff_date = _to_date_str(business_date)

    policies = execute_sql(
        """SELECT ip.product_id, ip.location_id, ip.lead_time_days, ip.default_supplier_id,
                  p.sku_code, l.code AS store_code,
                  s.code AS supplier_code, s.name AS supplier_name
           FROM inventory_policies ip
           JOIN products p ON p.id = ip.product_id
           JOIN locations l ON l.id = ip.location_id
           LEFT JOIN suppliers s ON s.id = ip.default_supplier_id
           ORDER BY p.sku_code, l.code"""
    )

    changes: List[Dict[str, Any]] = []
    report_rows: List[Dict[str, Any]] = []

    with get_db() as session:
        for pol in policies:
            pid = int(pol["product_id"])
            lid = int(pol["location_id"])
            old_sup_id = pol.get("default_supplier_id")
            old_sup_code = pol.get("supplier_code")
            old_lt = pol.get("lead_time_days")

            dom_info = (
                _check_default_supplier_dominance(pid, lid, int(old_sup_id), eff_date)
                if old_sup_id is not None
                else None
            )

            if dom_info is None:
                report_rows.append(
                    {
                        "sku_code": pol["sku_code"],
                        "store_code": pol["store_code"],
                        "old_supplier_code": old_sup_code,
                        "dominated": False,
                        "dominated_by": None,
                        "new_supplier_code": old_sup_code,
                        "old_lead_time_days": int(old_lt) if old_lt is not None else None,
                        "new_lead_time_days": int(old_lt) if old_lt is not None else None,
                    }
                )
                continue

            def_q = dom_info["default_quote"]
            best = dom_info["best"]
            dom = max(dom_info["dominators"], key=lambda x: float(x["composite_score"]))
            new_sup_id = int(best["supplier_id"])
            new_sup_code = str(best["supplier_code"])
            new_lt = int(best["lead_time_days"])

            reason = (
                f"NCC mặc định {old_sup_code} bị lấn át bởi {dom['supplier_code']} "
                f"({format_vn_number(dom['applicable_unit_price'], 2)} ≤ {format_vn_number(def_q['applicable_unit_price'], 2)} USD; "
                f"{int(dom['lead_time_days'])} ≤ {int(def_q['lead_time_days'])} ngày; "
                f"{format_vn_number(dom['on_time_rate'] * 100, 1)}% ≥ {format_vn_number(def_q['on_time_rate'] * 100, 1)}%). "
                f"Đổi sang {new_sup_code} (điểm {format_vn_number(best['composite_score'], 2)})."
            )

            session.execute(
                text(
                    """UPDATE inventory_policies
                       SET default_supplier_id = %(sid)s, lead_time_days = %(lt)s
                       WHERE product_id = %(p)s AND location_id = %(l)s"""
                ),
                {"sid": new_sup_id, "lt": new_lt, "p": pid, "l": lid},
            )
            session.execute(
                text(
                    """INSERT INTO inventory_policy_changes
                       (product_id, location_id, field, old_value, new_value, reason)
                       VALUES (%(p)s, %(l)s, 'default_supplier_id', %(old)s, %(new)s, %(reason)s)"""
                ),
                {
                    "p": pid,
                    "l": lid,
                    "old": str(old_sup_id),
                    "new": str(new_sup_id),
                    "reason": reason,
                },
            )
            changes.append(
                {
                    "sku_code": pol["sku_code"],
                    "store_code": pol["store_code"],
                    "field": "default_supplier_id",
                    "old_value": str(old_sup_id),
                    "new_value": str(new_sup_id),
                    "old_supplier_code": old_sup_code,
                    "new_supplier_code": new_sup_code,
                    "reason": reason,
                }
            )

            if old_lt is None or int(old_lt) != new_lt:
                lt_reason = (
                    f"Đồng bộ thời gian giao từ {old_lt} sang {new_lt} ngày "
                    f"theo NCC mặc định mới {new_sup_code} (báo giá #{int(best['quote_id'])})."
                )
                session.execute(
                    text(
                        """INSERT INTO inventory_policy_changes
                           (product_id, location_id, field, old_value, new_value, reason)
                           VALUES (%(p)s, %(l)s, 'lead_time_days', %(old)s, %(new)s, %(reason)s)"""
                    ),
                    {
                        "p": pid,
                        "l": lid,
                        "old": str(old_lt) if old_lt is not None else None,
                        "new": str(new_lt),
                        "reason": lt_reason,
                    },
                )
                changes.append(
                    {
                        "sku_code": pol["sku_code"],
                        "store_code": pol["store_code"],
                        "field": "lead_time_days",
                        "old_value": str(old_lt) if old_lt is not None else None,
                        "new_value": str(new_lt),
                        "reason": lt_reason,
                    }
                )

            report_rows.append(
                {
                    "sku_code": pol["sku_code"],
                    "store_code": pol["store_code"],
                    "old_supplier_code": old_sup_code,
                    "dominated": True,
                    "dominated_by": (
                        f"{dom['supplier_code']} ({format_vn_number(dom['applicable_unit_price'], 2)} ≤ "
                        f"{format_vn_number(def_q['applicable_unit_price'], 2)} USD; "
                        f"{int(dom['lead_time_days'])} ≤ {int(def_q['lead_time_days'])} ngày; "
                        f"{format_vn_number(dom['on_time_rate'] * 100, 1)}% ≥ {format_vn_number(def_q['on_time_rate'] * 100, 1)}%)"
                    ),
                    "new_supplier_code": new_sup_code,
                    "old_lead_time_days": int(old_lt) if old_lt is not None else None,
                    "new_lead_time_days": new_lt,
                }
            )

    return {
        "business_date": eff_date,
        "changes_count": len(changes),
        "replaced_skus": sum(1 for r in report_rows if r["dominated"]),
        "changes": changes,
        "rows": report_rows,
    }


def rename_misleading_cheap_suppliers(
    business_date: Optional[Union[str, dt.date]] = None,
) -> Dict[str, Any]:
    """
    A2 (idempotent): Kiểm tra trên toàn bộ báo giá hiệu lực tại business_date xem từng SUP_*_CHEAP
    có rẻ nhất ở đa số SKU thuộc nhóm hay không. Nếu không rẻ nhất ở đa số, đổi suppliers.name
    thành 'NCC giao chậm (<CATEGORY>)', giữ nguyên code, ghi audit_logs kèm tên cũ.
    """
    import json
    from backend.agent.tools.supplier_quotes import reprice_quote_for_qty

    eff_date = _to_date_str(business_date)
    pols = execute_sql(
        """SELECT ip.product_id, ip.location_id, p.sku_code, p.category
           FROM inventory_policies ip
           JOIN products p ON p.id = ip.product_id
           ORDER BY p.sku_code"""
    )

    stats: Dict[str, Dict[str, Any]] = {}
    for pol in pols:
        pid, lid = int(pol["product_id"]), int(pol["location_id"])
        ref_qty = _fixed_ref_qty_28d(pid, lid, eff_date)
        qs = [reprice_quote_for_qty(q, ref_qty) for q in _load_valid_quotes_with_breaks(pid, lid, eff_date)]
        if not qs:
            continue
        min_price = min(float(q["applicable_unit_price"]) for q in qs)
        cheap_q = next((q for q in qs if str(q["supplier_code"]).endswith("_CHEAP")), None)
        if not cheap_q:
            continue
        code = str(cheap_q["supplier_code"])
        st = stats.setdefault(
            code,
            {
                "supplier_id": int(cheap_q["supplier_id"]),
                "supplier_code": code,
                "category": str(pol["category"]),
                "current_name": str(cheap_q["supplier_name"]),
                "cheapest_skus": 0,
                "total_skus": 0,
            },
        )
        st["total_skus"] += 1
        if float(cheap_q["applicable_unit_price"]) <= min_price + 1e-9:
            st["cheapest_skus"] += 1

    renamed: List[Dict[str, Any]] = []
    with get_db() as session:
        for code, st in sorted(stats.items()):
            total = st["total_skus"]
            wins = st["cheapest_skus"]
            st["ratio"] = round(wins / total, 4) if total else 0.0
            is_majority = wins * 2 > total
            st["is_cheapest_majority"] = is_majority
            if not is_majority:
                new_name = f"NCC giao chậm ({st['category']})"
                old_name = st["current_name"]
                if old_name != new_name:
                    session.execute(
                        text("UPDATE suppliers SET name = %(new_name)s WHERE id = %(sid)s"),
                        {"new_name": new_name, "sid": st["supplier_id"]},
                    )
                    session.execute(
                        text(
                            """INSERT INTO audit_logs
                               (actor_type, actor_id, action, entity, entity_id, before_data, after_data)
                               VALUES ('SYSTEM', NULL, 'SUPPLIER_RENAME', 'suppliers', %(sid)s, %(before)s::jsonb, %(after)s::jsonb)"""
                        ),
                        {
                            "sid": st["supplier_id"],
                            "before": json.dumps({"code": code, "name": old_name}, ensure_ascii=False),
                            "after": json.dumps(
                                {
                                    "code": code,
                                    "name": new_name,
                                    "reason": f"{code} chỉ rẻ nhất ở {wins}/{total} SKU tại {eff_date}",
                                },
                                ensure_ascii=False,
                            ),
                        },
                    )
                    st["new_name"] = new_name
                    renamed.append({"supplier_id": st["supplier_id"], "code": code, "old_name": old_name, "new_name": new_name})

    total_wins = sum(s["cheapest_skus"] for s in stats.values())
    total_all = sum(s["total_skus"] for s in stats.values())
    return {
        "business_date": eff_date,
        "overall_cheapest_skus": total_wins,
        "overall_total_skus": total_all,
        "overall_ratio": round(total_wins / total_all, 4) if total_all else 0.0,
        "by_supplier": stats,
        "renamed": renamed,
    }


_OPTION_VI_LABELS: Dict[str, str] = {
    "FASTEST": "Nhanh nhất",
    "BALANCED": "Cân bằng",
    "CHEAPEST": "Rẻ nhất",
}


def _dedupe_quote_rows(rows: List[Dict[str, Any]], biz_date: dt.date) -> List[Dict[str, Any]]:
    """Gom nhóm báo giá theo supplier_id (ưu tiên khớp location, valid_from mới nhất) kèm price_breaks."""
    by_sup: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        sid = int(r["supplier_id"])
        qid = int(r["quote_id"])
        if sid not in by_sup:
            vf = r.get("valid_from")
            vt = r.get("valid_to")
            vt_date = dt.date.fromisoformat(str(vt)[:10]) if vt is not None else None
            has_ot = r.get("on_time_rate") is not None
            by_sup[sid] = {
                "quote_id": qid,
                "quote_valid_from": str(vf) if vf is not None else None,
                "quote_valid_to": str(vt) if vt is not None else None,
                "quote_is_stale": bool(vt_date is not None and vt_date < biz_date),
                "supplier_id": sid,
                "supplier_code": str(r["supplier_code"]),
                "supplier_name": str(r["supplier_name"]),
                "supplier_category": r.get("supplier_category"),
                "base_unit_price": float(r["base_unit_price"]),
                "currency": str(r.get("currency") or "USD").strip(),
                "lead_time_days": int(r["lead_time_days"]),
                "moq": int(r.get("moq") or 1),
                "on_time_rate": float(r["on_time_rate"]) if has_ot else None,
                "no_history": not has_ot,
                "defect_rate": float(r["defect_rate"]) if r.get("defect_rate") is not None else 0.02,
                "performance_score": float(r["total_score"]) if r.get("total_score") is not None else 80.0,
                "price_breaks": [],
            }
        if by_sup[sid]["quote_id"] == qid and r.get("min_qty") is not None and r.get("break_unit_price") is not None:
            by_sup[sid]["price_breaks"].append(
                {"min_qty": int(r["min_qty"]), "unit_price": float(r["break_unit_price"])}
            )
    return list(by_sup.values())


def preload_scan_cache(
    business_date: Optional[Union[str, dt.date]] = None,
    forecast_run_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Đọc trước dữ liệu tồn kho, chính sách, dự báo và báo giá hiệu lực trong MỘT lượt quét (A4).
    Chỉ sống trong phạm vi một lần gọi POST /api/alerts/scan, tuyệt đối không cache giữa các lần gọi.
    """
    ensure_policy_lead_time_schema()
    eff_date = _to_date_str(business_date)
    biz_date = dt.date.fromisoformat(eff_date)
    start_date = biz_date + dt.timedelta(days=1)

    active_run = get_active_forecast_run()
    target_run_id = int(forecast_run_id) if forecast_run_id else (int(active_run["id"]) if active_run else None)
    interval_calibration = active_run.get("interval_calibration") if active_run else None

    with get_db() as session:
        if target_run_id and (not active_run or int(active_run["id"]) != target_run_id):
            cal_r = session.execute(
                text("SELECT interval_calibration FROM forecast_runs WHERE id = %(rid)s LIMIT 1"),
                {"rid": target_run_id},
            ).cursor.fetchone()
            interval_calibration = cal_r["interval_calibration"] if cal_r else None

        pair_rows = session.execute(
            text(
                """SELECT il.product_id, il.location_id, il.on_hand, il.on_order,
                          p.sku_code, l.code AS store_code,
                          ip.safety_days, ip.target_cover_days, ip.max_stock_days,
                          ip.default_supplier_id, ip.lead_time_days AS policy_lead_time_days,
                          s.code AS def_supplier_code, s.name AS def_supplier_name,
                          s.lead_time_days AS def_supplier_lt,
                          ss.forecast_method, ss.data_status, ss.history_days, ss.lag_days, ss.last_sales_date
                   FROM inventory_levels il
                   JOIN products p ON p.id = il.product_id
                   JOIN locations l ON l.id = il.location_id
                   LEFT JOIN inventory_policies ip ON ip.product_id = il.product_id AND ip.location_id = il.location_id
                   LEFT JOIN suppliers s ON s.id = ip.default_supplier_id
                   LEFT JOIN series_state ss ON ss.product_id = il.product_id AND ss.location_id = il.location_id
                   ORDER BY il.product_id, il.location_id"""
            )
        ).cursor.fetchall()

        forecasts_by_pair: Dict[tuple[int, int], List[Dict[str, Any]]] = {}
        if target_run_id:
            fc_rows = session.execute(
                text(
                    """SELECT product_id, location_id, p50, mean
                       FROM demand_forecasts
                       WHERE run_id = %(rid)s AND forecast_date >= %(sd)s
                       ORDER BY product_id, location_id, forecast_date ASC"""
                ),
                {"rid": target_run_id, "sd": start_date},
            ).cursor.fetchall()
            for r in fc_rows:
                key = (int(r["product_id"]), int(r["location_id"]))
                lst = forecasts_by_pair.setdefault(key, [])
                if len(lst) < 28:
                    lst.append({"p50": r["p50"], "mean": r["mean"]})

        q_rows = session.execute(
            text(
                """SELECT sq.id AS quote_id, sq.product_id, sq.location_id, sq.supplier_id,
                          sq.base_unit_price, sq.currency, sq.lead_time_days, sq.moq,
                          sq.valid_from, sq.valid_to,
                          s.code AS supplier_code, s.name AS supplier_name, s.category AS supplier_category,
                          se.on_time_rate, se.defect_rate, se.total_score,
                          qpb.min_qty, qpb.unit_price AS break_unit_price
                   FROM supplier_quotes sq
                   JOIN suppliers s ON s.id = sq.supplier_id
                   LEFT JOIN (
                       SELECT DISTINCT ON (supplier_id) supplier_id, on_time_rate, defect_rate, total_score
                       FROM supplier_evaluations
                       ORDER BY supplier_id, period_end DESC
                   ) se ON se.supplier_id = sq.supplier_id
                   LEFT JOIN quote_price_breaks qpb ON qpb.quote_id = sq.id
                   WHERE sq.valid_from <= %(d)s
                     AND (sq.valid_to IS NULL OR sq.valid_to >= %(d)s)
                   ORDER BY sq.product_id, sq.supplier_id, (sq.location_id IS NULL) ASC,
                            sq.valid_from DESC, sq.id DESC, qpb.min_qty ASC"""
            ),
            {"d": eff_date},
        ).cursor.fetchall()

        existing_alerts = session.execute(
            text("SELECT id, product_id, location_id FROM stock_alerts WHERE status = 'OPEN'")
        ).cursor.fetchall()

    pairs_map: Dict[tuple[int, int], Dict[str, Any]] = {}
    pair_order: List[tuple[int, int]] = []
    for r in pair_rows:
        k = (int(r["product_id"]), int(r["location_id"]))
        pairs_map[k] = dict(r)
        pair_order.append(k)

    quotes_by_product: Dict[int, List[Dict[str, Any]]] = {}
    for r in q_rows:
        quotes_by_product.setdefault(int(r["product_id"]), []).append(dict(r))

    open_alerts_map: Dict[tuple[int, int], int] = {
        (int(a["product_id"]), int(a["location_id"])): int(a["id"])
        for a in existing_alerts
    }

    return {
        "business_date": eff_date,
        "forecast_run_id": target_run_id,
        "interval_calibration": interval_calibration,
        "pair_order": pair_order,
        "pairs": pairs_map,
        "forecasts": forecasts_by_pair,
        "quotes_by_product": quotes_by_product,
        "open_alerts": open_alerts_map,
    }


def resolve_order_option(
    product_id: int,
    location_id: int,
    business_date: Optional[Union[str, dt.date]] = None,
    forecast_run_id: Optional[int] = None,
    *,
    fallback_qty: int = 100,
    weights: Optional[Dict[str, float]] = None,
    allow_stale_fallback: bool = False,
    scan_cache: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Hàm dùng chung thuần chỉ đọc (A1, RAG 3A/3B) chọn phương án nhà cung cấp khuyến nghị duy nhất cho:
    get_stock_risk, POST /api/alerts/scan, evaluate_supplier_options và create_purchase_request.
    Cùng cách chấm điểm 40/30/30, cùng quy tắc khẩn cấp và cùng số lượng riêng theo lead_time của từng NCC.

    Quy tắc chiết khấu (RAG 3B 0.3):
    - Chiết khấu bậc số lượng trong hợp đồng đã xác nhận (discount_source='CONTRACT') THAY CHO bậc giá
      trong báo giá (quote_price_breaks), tuyệt đối không cộng dồn.
    - Khi hợp đồng chưa xác nhận điều khoản chiết khấu, hệ thống dùng bậc giá trong báo giá
      (discount_source='QUOTE_BREAK' nếu được giảm, ngược lại 'NONE').
    - Giá trần luôn so với base_unit_price (đơn giá gốc trước chiết khấu).
    - total_after_discount = round(qty * base_unit_price * (1 - d), 2) tính từ đơn giá gốc
      (nên có thể lệch vài xu so với qty * net_unit_price).
    """
    from backend.agent.tools.purchase_request import compute_order_plan
    from backend.agent.tools.stock_risk import classify_stock_risk
    from backend.agent.tools.supplier_options import score_supplier_quotes
    from backend.agent.tools.supplier_quotes import reprice_quote_for_qty
    from backend.core.contract_compliance import (
        check_option_compliance,
        get_category_median_on_time_rate,
    )

    p_id = int(product_id)
    l_id = int(location_id)
    eff_date = _to_date_str(business_date)
    biz_date = dt.date.fromisoformat(eff_date)
    eff_fallback_qty = max(1, int(fallback_qty or 100))

    # 1. Đọc tồn kho, chính sách, dự báo (dùng scan_cache nếu có)
    from backend.core.series_state import format_forecast_method_note, get_series_state_map

    cached_pair = scan_cache["pairs"].get((p_id, l_id)) if isinstance(scan_cache, dict) else None
    series_method = "LGBM"
    series_data_status: Optional[str] = None
    series_history_days: Optional[int] = None
    series_lag_days: Optional[int] = None
    series_last_sales_date: Any = None
    if cached_pair is not None:
        sku_code = str(cached_pair["sku_code"])
        store_code = str(cached_pair["store_code"])
        on_hand = int(cached_pair["on_hand"])
        on_order = int(cached_pair["on_order"])
        safety_days = float(cached_pair["safety_days"]) if cached_pair.get("safety_days") is not None else 7.0
        target_cover_days = float(cached_pair["target_cover_days"]) if cached_pair.get("target_cover_days") is not None else 21.0
        max_stock_days = float(cached_pair["max_stock_days"]) if cached_pair.get("max_stock_days") is not None else 60.0
        def_sup_id = int(cached_pair["default_supplier_id"]) if cached_pair.get("default_supplier_id") is not None else None
        pol_lt = int(cached_pair["policy_lead_time_days"]) if cached_pair.get("policy_lead_time_days") is not None else None
        def_sup_code = cached_pair.get("def_supplier_code")
        def_sup_name = cached_pair.get("def_supplier_name")
        def_sup_lt = int(cached_pair["def_supplier_lt"]) if cached_pair.get("def_supplier_lt") is not None else None
        target_run_id = scan_cache.get("forecast_run_id")
        interval_calibration = scan_cache.get("interval_calibration")
        forecast_rows = scan_cache["forecasts"].get((p_id, l_id), [])
        if cached_pair.get("forecast_method"):
            series_method = str(cached_pair["forecast_method"])
        series_data_status = cached_pair.get("data_status")
        if cached_pair.get("history_days") is not None:
            series_history_days = int(cached_pair["history_days"])
        if cached_pair.get("lag_days") is not None:
            series_lag_days = int(cached_pair["lag_days"])
        series_last_sales_date = cached_pair.get("last_sales_date")
    else:
        ensure_policy_lead_time_schema()
        meta_rows = execute_sql(
            "SELECT p.sku_code, l.code AS store_code FROM products p, locations l WHERE p.id = %(p)s AND l.id = %(l)s LIMIT 1",
            {"p": p_id, "l": l_id},
        )
        sku_code = str(meta_rows[0]["sku_code"]) if meta_rows else ""
        store_code = str(meta_rows[0]["store_code"]) if meta_rows else ""
        inv_rows = execute_sql(
            "SELECT on_hand, on_order FROM inventory_levels WHERE product_id = %(p)s AND location_id = %(l)s",
            {"p": p_id, "l": l_id},
        )
        if not inv_rows:
            return {
                "error": "NO_INVENTORY",
                "product_id": p_id,
                "location_id": l_id,
                "sku_code": sku_code,
                "store_code": store_code,
                "message": (
                    f"Chưa có dữ liệu tồn kho của {sku_code} tại {store_code}. "
                    "Vui lòng nạp file tồn kho (inventory) trước khi kiểm tra rủi ro hoặc lập phiếu."
                ),
            }
        on_hand = int(inv_rows[0]["on_hand"])
        on_order = int(inv_rows[0]["on_order"])

        pol_rows = execute_sql(
            """SELECT ip.safety_days, ip.target_cover_days, ip.max_stock_days,
                      ip.default_supplier_id, ip.lead_time_days AS policy_lead_time_days,
                      s.code AS def_supplier_code, s.name AS def_supplier_name,
                      s.lead_time_days AS def_supplier_lt
               FROM inventory_policies ip
               LEFT JOIN suppliers s ON s.id = ip.default_supplier_id
               WHERE ip.product_id = %(p)s AND ip.location_id = %(l)s
               LIMIT 1""",
            {"p": p_id, "l": l_id},
        )
        pol = pol_rows[0] if pol_rows else None
        safety_days = float(pol["safety_days"]) if pol and pol.get("safety_days") is not None else 7.0
        target_cover_days = float(pol["target_cover_days"]) if pol and pol.get("target_cover_days") is not None else 21.0
        max_stock_days = float(pol["max_stock_days"]) if pol and pol.get("max_stock_days") is not None else 60.0
        def_sup_id = int(pol["default_supplier_id"]) if pol and pol.get("default_supplier_id") is not None else None
        pol_lt = int(pol["policy_lead_time_days"]) if pol and pol.get("policy_lead_time_days") is not None else None
        def_sup_code = pol.get("def_supplier_code") if pol else None
        def_sup_name = pol.get("def_supplier_name") if pol else None
        def_sup_lt = int(pol["def_supplier_lt"]) if pol and pol.get("def_supplier_lt") is not None else None

        active_run = get_active_forecast_run()
        target_run_id = int(forecast_run_id) if forecast_run_id else (int(active_run["id"]) if active_run else None)
        interval_calibration = None
        if target_run_id:
            if active_run and int(active_run["id"]) == target_run_id:
                interval_calibration = active_run.get("interval_calibration")
            else:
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
                     AND df.forecast_date >= %(sd)s
                   ORDER BY df.forecast_date ASC
                   LIMIT 28""",
                {"rid": target_run_id, "p": p_id, "l": l_id, "sd": biz_date + dt.timedelta(days=1)},
            )
            if not forecast_rows:
                # Khi business_date bị dời qua cuối horizon (vd SIMULATION_TODAY_OVERRIDE), dùng lại 28 ngày đã có của run
                forecast_rows = execute_sql(
                    """SELECT df.p50, df.mean
                       FROM demand_forecasts df
                       WHERE df.run_id = %(rid)s AND df.product_id = %(p)s AND df.location_id = %(l)s
                       ORDER BY df.forecast_date ASC
                       LIMIT 28""",
                    {"rid": target_run_id, "p": p_id, "l": l_id},
                )

        ss_entry = get_series_state_map(product_id=p_id, location_id=l_id).get((p_id, l_id))
        if ss_entry:
            if ss_entry.get("forecast_method"):
                series_method = str(ss_entry["forecast_method"])
            series_data_status = ss_entry.get("data_status")
            if ss_entry.get("history_days") is not None:
                series_history_days = int(ss_entry["history_days"])
            if ss_entry.get("lag_days") is not None:
                series_lag_days = int(ss_entry["lag_days"])
            series_last_sales_date = ss_entry.get("last_sales_date")

    if not forecast_rows:
        return {
            "error": "NO_FORECAST",
            "product_id": p_id,
            "location_id": l_id,
            "sku_code": sku_code,
            "store_code": store_code,
            "message": (
                f"Chưa có dữ liệu dự báo cho {sku_code} tại {store_code}. "
                "Vui lòng nạp dữ liệu bán hàng và chạy dự báo bổ sung trước khi kiểm tra rủi ro hoặc lập phiếu."
            ),
        }

    # S4: FALLBACK_MEAN7 không dùng hiệu chỉnh khoảng 80% của LightGBM
    if series_method.upper() == "FALLBACK_MEAN7":
        interval_calibration = None

    net_inventory = on_hand + on_order
    use_mean = False
    daily_demand: List[float] = []
    if all(r.get("mean") is not None for r in forecast_rows):
        daily_demand = [float(r["mean"]) for r in forecast_rows]
        use_mean = True
    else:
        daily_demand = [float(r["p50"]) for r in forecast_rows]
    raw_avg_demand = sum(daily_demand) / len(daily_demand)
    forecast_28d_total = sum(daily_demand)

    avg_demand = max(raw_avg_demand, 0.05)
    days_of_cover = 999.0 if raw_avg_demand <= 0 else round(on_hand / avg_demand, 1)
    stockout_date = biz_date + dt.timedelta(days=max(0, math.floor(days_of_cover)))
    target_cover_val: Union[int, float] = int(target_cover_days) if float(target_cover_days).is_integer() else target_cover_days
    basis = "MEAN" if (use_mean and interval_calibration) else "P50"
    forecast_method_note = format_forecast_method_note(
        series_method,
        series_history_days or 0,
        series_lag_days,
        data_status=series_data_status,
        last_sales_date=series_last_sales_date,
    )

    plan_inputs = {
        "on_hand": on_hand,
        "on_order": on_order,
        "net_inventory": net_inventory,
        "safety_days": safety_days,
        "target_cover_days": target_cover_days,
        "target_cover_val": target_cover_val,
        "max_stock_days": max_stock_days,
        "target_run_id": target_run_id,
        "interval_calibration": interval_calibration,
        "daily_demand": daily_demand,
        "use_mean": use_mean,
        "raw_avg_demand": raw_avg_demand,
        "avg_demand": avg_demand,
        "forecast_28d_total": forecast_28d_total,
        "days_of_cover": days_of_cover,
        "basis": basis,
        "forecast_method": series_method,
        "data_status": series_data_status,
        "history_days": series_history_days,
        "lag_days": series_lag_days,
        "forecast_method_note": forecast_method_note,
    }

    # 2. Đọc danh sách báo giá hiệu lực tại business_date
    if isinstance(scan_cache, dict):
        raw_q_rows = [
            r for r in scan_cache["quotes_by_product"].get(p_id, [])
            if r.get("location_id") is None or int(r["location_id"]) == l_id
        ]
        quotes_raw = _dedupe_quote_rows(raw_q_rows, biz_date)
    else:
        q_sql = """
            SELECT sq.id AS quote_id, sq.supplier_id, sq.base_unit_price, sq.currency,
                   sq.lead_time_days, sq.moq, sq.valid_from, sq.valid_to,
                   s.code AS supplier_code, s.name AS supplier_name, s.category AS supplier_category,
                   se.on_time_rate, se.defect_rate, se.total_score,
                   qpb.min_qty, qpb.unit_price AS break_unit_price
            FROM supplier_quotes sq
            JOIN suppliers s ON s.id = sq.supplier_id
            LEFT JOIN (
                SELECT DISTINCT ON (supplier_id) supplier_id, on_time_rate, defect_rate, total_score
                FROM supplier_evaluations
                ORDER BY supplier_id, period_end DESC
            ) se ON se.supplier_id = sq.supplier_id
            LEFT JOIN quote_price_breaks qpb ON qpb.quote_id = sq.id
            WHERE sq.product_id = %(p)s
              AND (sq.location_id = %(l)s OR sq.location_id IS NULL)
              AND sq.valid_from <= %(d)s
              AND (sq.valid_to IS NULL OR sq.valid_to >= %(d)s)
            ORDER BY sq.supplier_id, (sq.location_id IS NULL) ASC, sq.valid_from DESC, sq.id DESC, qpb.min_qty ASC
        """
        raw_q_rows = execute_sql(q_sql, {"p": p_id, "l": l_id, "d": eff_date})
        if not raw_q_rows and allow_stale_fallback:
            prior = execute_sql(
                "SELECT MAX(valid_from) AS latest_from FROM supplier_quotes WHERE product_id = %(p)s AND valid_from <= %(d)s",
                {"p": p_id, "d": eff_date},
            )
            fb_date = str(prior[0]["latest_from"]) if prior and prior[0]["latest_from"] else None
            if not fb_date:
                any_r = execute_sql(
                    "SELECT MAX(valid_from) AS latest_from FROM supplier_quotes WHERE product_id = %(p)s",
                    {"p": p_id},
                )
                fb_date = str(any_r[0]["latest_from"]) if any_r and any_r[0]["latest_from"] else None
            if fb_date and fb_date != eff_date:
                raw_q_rows = execute_sql(q_sql, {"p": p_id, "l": l_id, "d": fb_date})
        quotes_raw = _dedupe_quote_rows(raw_q_rows, biz_date)

    # Thông tin nhà cung cấp mặc định (chỉ để tham khảo và làm dự phòng A1.3)
    def_quote_match = (
        next((q for q in quotes_raw if def_sup_id is not None and int(q["supplier_id"]) == def_sup_id), None)
    )
    if def_quote_match is not None:
        def_lt = int(def_quote_match["lead_time_days"])
    elif pol_lt is not None:
        def_lt = pol_lt
    elif def_sup_lt is not None:
        def_lt = def_sup_lt
    else:
        def_lt = 7
    default_supplier = {
        "supplier_code": def_sup_code,
        "supplier_name": def_sup_name,
        "lead_time_days": def_lt,
    }

    # 3. A1.3: Không có báo giá hiệu lực nào -> dùng phương án dự phòng NCC mặc định + WARNING
    if not quotes_raw:
        logger.warning(
            "DEFAULT_FALLBACK: Không tìm thấy báo giá hiệu lực tại %s (product_id=%s, location_id=%s); "
            "dùng NCC mặc định supplier_id=%s (%s, lead_time_days=%s).",
            eff_date,
            p_id,
            l_id,
            def_sup_id,
            def_sup_code,
            def_lt,
        )
        fb_plan = compute_order_plan(
            daily_demand=daily_demand,
            lead_time_days=def_lt,
            safety_days=safety_days,
            target_cover_days=target_cover_days,
            net_inventory=net_inventory,
            interval_calibration=interval_calibration,
            use_mean=use_mean,
        )
        return {
            "option_type": "DEFAULT_FALLBACK",
            "recommendation_basis": "FALLBACK",
            "supplier_id": def_sup_id,
            "supplier_code": def_sup_code,
            "supplier_name": def_sup_name,
            "quote_id": None,
            "lead_time_days": def_lt,
            "unit_price": None,
            "total_value": None,
            "currency": "USD",
            "qty": int(fb_plan["recommended_qty"]),
            "recommended_qty": int(fb_plan["recommended_qty"]),
            "expected_delivery_date": str(biz_date + dt.timedelta(days=def_lt)),
            "score": None,
            "recommendation_reason": (
                f"Dự phòng theo chính sách tồn kho: không có báo giá hiệu lực tại {fmt_date(biz_date)}, "
                f"dùng NCC mặc định ({def_lt} ngày)."
            ),
            "stockout_date_estimate": str(stockout_date),
            "order_plan": fb_plan,
            "options": [],
            "options_map": {},
            "all_ranked_suppliers": [],
            "default_supplier": default_supplier,
            "lead_time_source": {
                "lead_time_days": def_lt,
                "supplier_id": def_sup_id,
                "supplier_code": def_sup_code,
                "supplier_name": def_sup_name,
                "quote_id": None,
                "source": "POLICY_FALLBACK",
            },
            "plan_inputs": plan_inputs,
        }

    # 4. Kiểm tra hợp đồng (S1/S2) cho từng phương án, áp dụng MOQ (Q4), thời gian giao (Q5), chiết khấu (Q6) và Q10
    evaluated_quotes: List[Dict[str, Any]] = []
    median_cache: Dict[Optional[str], float] = {}
    with get_db() as comp_session:
        for q in quotes_raw:
            item_q = dict(q)
            if item_q.get("no_history") or item_q.get("on_time_rate") is None:
                cat_key = item_q.get("supplier_category")
                if cat_key not in median_cache:
                    median_cache[cat_key] = get_category_median_on_time_rate(comp_session, cat_key)
                item_q["on_time_rate"] = median_cache[cat_key]
                item_q["no_history"] = True
            else:
                item_q["no_history"] = False

            data_moq = int(item_q["moq"])
            data_lt = int(item_q["lead_time_days"])
            base_up = round(float(item_q["base_unit_price"]), 2)

            comp = check_option_compliance(
                comp_session,
                supplier_id=int(item_q["supplier_id"]),
                sku_code=sku_code,
                store_code=store_code,
                unit_price=base_up,
                qty=eff_fallback_qty,
                data_moq=data_moq,
                data_lead_time_days=data_lt,
                as_of=biz_date,
            )
            moq_used = int(comp["moq_used"])
            lead_time_used = int(comp["lead_time_used"])

            sup_plan = compute_order_plan(
                daily_demand=daily_demand,
                lead_time_days=lead_time_used,
                safety_days=safety_days,
                target_cover_days=target_cover_days,
                net_inventory=net_inventory,
                interval_calibration=interval_calibration,
                use_mean=use_mean,
            )
            raw_plan_qty = int(sup_plan["recommended_qty"])
            plan_qty = max(raw_plan_qty, moq_used) if raw_plan_qty > 0 else 0
            sup_plan["raw_recommended_qty"] = raw_plan_qty
            sup_plan["recommended_qty"] = plan_qty
            eff_sup_qty = plan_qty if plan_qty > 0 else max(eff_fallback_qty, moq_used)

            if eff_sup_qty != eff_fallback_qty:
                comp = check_option_compliance(
                    comp_session,
                    supplier_id=int(item_q["supplier_id"]),
                    sku_code=sku_code,
                    store_code=store_code,
                    unit_price=base_up,
                    qty=eff_sup_qty,
                    data_moq=data_moq,
                    data_lead_time_days=data_lt,
                    as_of=biz_date,
                )

            discount_unconfirmed = any(
                c.get("code") == "TERMS_UNCONFIRMED" and "chiết khấu" in str(c.get("message_vi") or "")
                for c in comp["checks"]
            )
            use_contract_discount = (
                comp["contract_no"] is not None
                and (float(comp["discount_pct"]) > 0 or not discount_unconfirmed)
            )
            if use_contract_discount:
                discount_pct = comp["discount_pct"]
                discount_source = comp.get("discount_source") or ("CONTRACT" if float(discount_pct) > 0 else "NONE")
                discount_clause = comp.get("discount_clause") if discount_source == "CONTRACT" else None
                # Tổng tính từ đơn giá gốc (base_unit_price), có thể lệch vài xu so với qty × net_unit_price
                total_before_discount = comp["total_before_discount"]
                total_after_discount = comp["total_after_discount"]
                net_unit_price = round(base_up * (1.0 - float(discount_pct) / 100.0), 2)
                applicable_unit_price = net_unit_price
                applied_disc_rate = round(float(discount_pct) / 100.0, 4)
            else:
                repriced = reprice_quote_for_qty(item_q, eff_sup_qty)
                applicable_unit_price = repriced["applicable_unit_price"]
                net_unit_price = applicable_unit_price
                applied_disc_rate = repriced["applied_discount_rate"]
                disc_p = round(applied_disc_rate * 100.0, 2)
                discount_pct = int(disc_p) if float(disc_p).is_integer() else disc_p
                discount_source = "QUOTE_BREAK" if applied_disc_rate > 0 else "NONE"
                discount_clause = None
                total_before_discount = round(eff_sup_qty * base_up, 2)
                total_after_discount = repriced["total_value"]

            item_q["data_moq"] = data_moq
            item_q["data_lead_time_days"] = data_lt
            item_q["moq_used"] = moq_used
            item_q["lead_time_used"] = lead_time_used
            item_q["lead_time_days"] = lead_time_used
            item_q["qty"] = eff_sup_qty
            item_q["recommended_qty"] = plan_qty
            item_q["base_unit_price"] = base_up
            item_q["net_unit_price"] = net_unit_price
            item_q["applicable_unit_price"] = applicable_unit_price
            item_q["applied_discount_rate"] = applied_disc_rate
            item_q["discount_source"] = discount_source
            item_q["discount_pct"] = discount_pct
            item_q["discount_clause"] = discount_clause
            item_q["total_before_discount"] = total_before_discount
            item_q["total_after_discount"] = total_after_discount
            item_q["total_value"] = total_after_discount
            item_q["expected_delivery_date"] = str(biz_date + dt.timedelta(days=lead_time_used))
            item_q["contract_no"] = comp["contract_no"]
            item_q["compliance_status"] = comp["status"]
            item_q["compliance_checks"] = comp["checks"]
            item_q["compliance"] = comp
            item_q["order_plan"] = sup_plan
            evaluated_quotes.append(item_q)

    valid_quotes = [x for x in evaluated_quotes if x["compliance_status"] != "BLOCKED"]
    blocked_quotes = [x for x in evaluated_quotes if x["compliance_status"] == "BLOCKED"]
    for b in blocked_quotes:
        b["composite_score"] = None
        b["score"] = None

    # Q8: Mọi phương án đều vi phạm cứng -> không chọn khuyến nghị, trả lý do từng NCC
    if not valid_quotes:
        reason_parts = []
        for b in blocked_quotes:
            hard_msgs = [
                c["message_vi"]
                for c in b["compliance_checks"]
                if c.get("severity") == "HARD" and c.get("message_vi")
            ]
            reason_parts.append(
                f"{b['supplier_name']}: {'; '.join(hard_msgs) if hard_msgs else 'vi phạm điều khoản hợp đồng'}"
            )
        no_valid_reason = "Mọi phương án đều vi phạm hợp đồng: " + " | ".join(reason_parts)
        fb_plan = compute_order_plan(
            daily_demand=daily_demand,
            lead_time_days=def_lt,
            safety_days=safety_days,
            target_cover_days=target_cover_days,
            net_inventory=net_inventory,
            interval_calibration=interval_calibration,
            use_mean=use_mean,
        )
        return {
            "option_type": None,
            "recommended": None,
            "all_blocked": True,
            "no_valid_option_reason": no_valid_reason,
            "recommendation_basis": None,
            "supplier_id": None,
            "supplier_code": None,
            "supplier_name": None,
            "quote_id": None,
            "lead_time_days": def_lt,
            "unit_price": None,
            "total_value": None,
            "currency": str(blocked_quotes[0].get("currency", "USD")).strip(),
            "qty": int(fb_plan["recommended_qty"]),
            "recommended_qty": int(fb_plan["recommended_qty"]),
            "expected_delivery_date": str(biz_date + dt.timedelta(days=def_lt)),
            "score": None,
            "recommendation_reason": no_valid_reason,
            "stockout_date_estimate": str(stockout_date),
            "order_plan": fb_plan,
            "options": [],
            "options_map": {},
            "all_ranked_suppliers": blocked_quotes,
            "default_supplier": default_supplier,
            "lead_time_source": {
                "lead_time_days": def_lt,
                "supplier_id": def_sup_id,
                "supplier_code": def_sup_code,
                "supplier_name": def_sup_name,
                "quote_id": None,
                "source": "POLICY_FALLBACK",
            },
            "plan_inputs": plan_inputs,
        }

    # 5. Chấm điểm 40/30/30 chỉ trên các phương án hợp lệ (không gồm BLOCKED)
    scored_valid = score_supplier_quotes(valid_quotes, weights=weights, biz_date=biz_date)
    scored_valid.sort(key=lambda x: (-float(x["composite_score"]), int(x["supplier_id"])))
    all_ranked = scored_valid + blocked_quotes

    cheapest_item = min(scored_valid, key=lambda x: (x["applicable_unit_price"], -x["composite_score"]))
    fastest_item = min(scored_valid, key=lambda x: (x["lead_time_days"], -x["composite_score"]))
    balanced_item = max(scored_valid, key=lambda x: x["composite_score"])

    def _build_option(opt_type: str, item: Dict[str, Any], pros: str, trade_offs: str) -> Dict[str, Any]:
        return {
            "option_type": opt_type,
            "supplier_id": item["supplier_id"],
            "supplier_code": item["supplier_code"],
            "supplier_name": item["supplier_name"],
            "quote_id": item["quote_id"],
            "quote_valid_from": item.get("quote_valid_from"),
            "quote_valid_to": item.get("quote_valid_to"),
            "quote_is_stale": bool(item.get("quote_is_stale", False)),
            "qty": item["qty"],
            "recommended_qty": item["recommended_qty"],
            "base_unit_price": item["base_unit_price"],
            "unit_price": item["applicable_unit_price"],
            "net_unit_price": item["net_unit_price"],
            "discount_source": item["discount_source"],
            "discount_pct": item["discount_pct"],
            "discount_clause": item["discount_clause"],
            "total_before_discount": item["total_before_discount"],
            "total_after_discount": item["total_after_discount"],
            "total_value": item["total_after_discount"],
            "currency": str(item.get("currency", "USD")).strip(),
            "moq_used": item["moq_used"],
            "lead_time_used": item["lead_time_used"],
            "lead_time_days": item["lead_time_days"],
            "expected_delivery_date": item["expected_delivery_date"],
            "on_time_rate": item["on_time_rate"],
            "no_history": bool(item.get("no_history", False)),
            "defect_rate": item["defect_rate"],
            "score": item["composite_score"],
            "contract_no": item.get("contract_no"),
            "compliance_status": item["compliance_status"],
            "compliance_checks": item["compliance_checks"],
            "compliance": item["compliance"],
            "price_breaks": item.get("price_breaks", []),
            "pros": pros,
            "trade_offs": trade_offs,
            "order_plan": item["order_plan"],
        }

    options_map = {
        "CHEAPEST": _build_option(
            "CHEAPEST",
            cheapest_item,
            f"Đơn giá thấp nhất ({fmt_money(cheapest_item['applicable_unit_price'], cheapest_item['currency'])}), tối ưu tổng chi phí.",
            f"Lead time {cheapest_item['lead_time_days']} ngày và tỷ lệ giao đúng hạn {fmt_number(cheapest_item['on_time_rate'] * 100, 1)}%.",
        ),
        "FASTEST": _build_option(
            "FASTEST",
            fastest_item,
            f"Thời gian giao nhanh nhất ({fastest_item['lead_time_days']} ngày), độ tin cậy giao hàng {fmt_number(fastest_item['on_time_rate'] * 100, 1)}%.",
            f"Đơn giá {fmt_money(fastest_item['applicable_unit_price'], fastest_item['currency'])} (cao hơn phương án rẻ nhất).",
        ),
        "BALANCED": _build_option(
            "BALANCED",
            balanced_item,
            f"Điểm tổng hợp cao nhất ({fmt_number(balanced_item['composite_score'], 2)}/100), cân bằng hài hòa giữa giá, tốc độ và chất lượng.",
            "Mức giá và thời gian giao hàng nằm ở khoảng trung bình.",
        ),
    }

    # 6. Chọn phương án điểm cao nhất và áp dụng quy tắc khẩn cấp (URGENCY)
    tie_priority = {"BALANCED": 0, "CHEAPEST": 1, "FASTEST": 2}
    score_key = lambda k: (
        -float(options_map[k]["score"]),
        float(options_map[k]["unit_price"]),
        int(options_map[k]["lead_time_days"]),
        tie_priority.get(k, 9),
    )
    best_key = min(options_map.keys(), key=score_key)
    best_opt = options_map[best_key]

    best_risk_level, best_risk_type = classify_stock_risk(
        net_inventory=net_inventory,
        on_hand=on_hand,
        reorder_point=best_opt["order_plan"]["reorder_point"],
        days_of_cover=days_of_cover,
        safety_days=safety_days,
        avg_demand=avg_demand,
        max_stock_days=max_stock_days,
        order_up_to=best_opt["order_plan"]["order_up_to"],
        raw_avg_demand=raw_avg_demand,
    )

    recommended = best_key
    recommendation_basis = "SCORE"
    best_delivery = dt.date.fromisoformat(best_opt["expected_delivery_date"])

    urgency_enabled = bool(get_setting("scoring.urgency_enabled"))
    if urgency_enabled and best_risk_type == "SHORTAGE" and best_risk_level in ("HIGH", "MEDIUM") and best_delivery > stockout_date:
        on_time_keys = [
            k for k in options_map
            if dt.date.fromisoformat(options_map[k]["expected_delivery_date"]) <= stockout_date
        ]
        if on_time_keys:
            recommended = min(on_time_keys, key=score_key)
        else:
            recommended = min(
                options_map.keys(),
                key=lambda k: (
                    int(options_map[k]["lead_time_days"]),
                    -float(options_map[k]["score"]),
                    float(options_map[k]["unit_price"]),
                    tie_priority.get(k, 9),
                ),
            )
        recommendation_basis = "URGENCY"

    chosen_opt = options_map[recommended]
    currency = chosen_opt["currency"]
    chosen_vi = _OPTION_VI_LABELS.get(recommended, recommended)
    best_vi = _OPTION_VI_LABELS.get(best_key, best_key)

    if recommendation_basis == "URGENCY":
        late_days = (best_delivery - stockout_date).days
        cost_diff = round(float(chosen_opt["total_value"]) - float(best_opt["total_value"]), 2)
        if recommended != best_key:
            if cost_diff > 0:
                cost_text = f"chi phí cao hơn {fmt_money(cost_diff, currency)}"
            elif cost_diff < 0:
                cost_text = f"tiết kiệm {fmt_money(abs(cost_diff), currency)}"
            else:
                cost_text = "cùng chi phí"
            recommendation_reason = (
                f"Khẩn cấp: dự kiến hết hàng {fmt_date(stockout_date)}; "
                f"phương án {best_vi} (điểm cao nhất {fmt_number(best_opt['score'], 2)}) về {fmt_date(best_delivery)}, trễ {late_days} ngày. "
                f"Chọn {chosen_vi} về {fmt_date(chosen_opt['expected_delivery_date'])}, {cost_text}."
            )
        else:
            recommendation_reason = (
                f"Khẩn cấp: dự kiến hết hàng {fmt_date(stockout_date)}; "
                f"phương án {chosen_vi} (điểm {fmt_number(chosen_opt['score'], 2)}) đã là phương án về sớm nhất "
                f"({fmt_date(chosen_opt['expected_delivery_date'])}, trễ {late_days} ngày)."
            )
    else:
        recommendation_reason = (
            f"Theo điểm tổng hợp: phương án {chosen_vi} đạt điểm cao nhất ({fmt_number(chosen_opt['score'], 2)}/100), "
            f"dự kiến giao {fmt_date(chosen_opt['expected_delivery_date'])}, tổng {fmt_money(chosen_opt['total_value'], currency)}."
        )

    if chosen_opt.get("quote_is_stale"):
        vf = fmt_date(chosen_opt.get("quote_valid_from")) if chosen_opt.get("quote_valid_from") else "?"
        vt = fmt_date(chosen_opt.get("quote_valid_to")) if chosen_opt.get("quote_valid_to") else "?"
        recommendation_reason += (
            f" Lưu ý: dùng báo giá kỳ {vf}–{vt} (đã hết hạn) làm tham chiếu gần nhất."
        )

    return {
        "option_type": recommended,
        "recommended": recommended,
        "all_blocked": False,
        "no_valid_option_reason": None,
        "recommendation_basis": recommendation_basis,
        "supplier_id": chosen_opt["supplier_id"],
        "supplier_code": chosen_opt["supplier_code"],
        "supplier_name": chosen_opt["supplier_name"],
        "quote_id": chosen_opt["quote_id"],
        "lead_time_days": chosen_opt["lead_time_days"],
        "lead_time_used": chosen_opt["lead_time_used"],
        "moq_used": chosen_opt["moq_used"],
        "base_unit_price": chosen_opt["base_unit_price"],
        "unit_price": chosen_opt["unit_price"],
        "net_unit_price": chosen_opt["net_unit_price"],
        "discount_source": chosen_opt["discount_source"],
        "discount_pct": chosen_opt["discount_pct"],
        "discount_clause": chosen_opt["discount_clause"],
        "total_before_discount": chosen_opt["total_before_discount"],
        "total_after_discount": chosen_opt["total_after_discount"],
        "total_value": chosen_opt["total_after_discount"],
        "currency": currency,
        "qty": chosen_opt["qty"],
        "recommended_qty": chosen_opt["recommended_qty"],
        "expected_delivery_date": chosen_opt["expected_delivery_date"],
        "on_time_rate": chosen_opt["on_time_rate"],
        "no_history": chosen_opt["no_history"],
        "defect_rate": chosen_opt["defect_rate"],
        "score": chosen_opt["score"],
        "compliance_status": chosen_opt["compliance_status"],
        "compliance_checks": chosen_opt["compliance_checks"],
        "recommendation_reason": recommendation_reason,
        "stockout_date_estimate": str(stockout_date),
        "order_plan": chosen_opt["order_plan"],
        "options": [options_map[k] for k in ("FASTEST", "BALANCED", "CHEAPEST") if k in options_map],
        "options_map": options_map,
        "all_ranked_suppliers": all_ranked,
        "default_supplier": default_supplier,
        "lead_time_source": {
            "lead_time_days": chosen_opt["lead_time_days"],
            "supplier_id": chosen_opt["supplier_id"],
            "supplier_code": chosen_opt["supplier_code"],
            "supplier_name": chosen_opt["supplier_name"],
            "quote_id": chosen_opt["quote_id"],
            "source": "RECOMMENDED_OPTION",
        },
        "plan_inputs": plan_inputs,
    }
