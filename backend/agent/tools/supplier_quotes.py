import datetime as dt
from typing import Optional, Union, List, Dict, Any
from backend.core.business_date import resolve_business_date
from backend.core.database import execute_sql
from backend.core.validators import resolve_sku_and_location


def reprice_quote_for_qty(quote: Dict[str, Any], qty: int) -> Dict[str, Any]:
    """Tính lại đơn giá bậc thang và thành tiền của một báo giá theo số lượng qty cụ thể."""
    eff_qty = max(0, int(qty))
    base_price = float(quote["base_unit_price"])
    applicable_price = base_price
    applied_min_qty = 0
    discount_applied = 0.0

    for pb in sorted(quote.get("price_breaks") or [], key=lambda x: x["min_qty"], reverse=True):
        if eff_qty >= int(pb["min_qty"]):
            applicable_price = float(pb["unit_price"])
            applied_min_qty = int(pb["min_qty"])
            discount_applied = round((1.0 - applicable_price / base_price), 4) if base_price > 0 else 0.0
            break

    unit_price = round(applicable_price, 2)
    updated = dict(quote)
    updated["qty"] = eff_qty
    updated["applicable_unit_price"] = unit_price
    updated["total_value"] = round(eff_qty * unit_price, 2)
    updated["applied_discount_rate"] = discount_applied
    updated["applied_tier_min_qty"] = applied_min_qty
    return updated


def get_supplier_quotes(
    product_id: Union[int, str] = "FOODS_3_795",
    location_id: Optional[Union[int, str]] = None,
    qty: Optional[int] = None,
    as_of_date: Optional[str] = None,
    context: Optional[Dict[str, Any]] = None,
    **kwargs
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Lấy danh sách báo giá hiệu lực của các nhà cung cấp cho sản phẩm tại địa điểm theo số lượng qty.
    Luôn dùng ngày nghiệp vụ làm as_of_date và chặn cặp SKU–cửa hàng không tồn tại (C1).
    """
    eff_qty = int(qty if qty is not None else (kwargs.get("quantity") or 100))

    err, resolved = resolve_sku_and_location(product_id, location_id, allow_auto_single=True)
    if err is not None:
        return err

    p_id = resolved["product_id"]
    sku_code = resolved["sku_code"]
    l_id = resolved["location_id"]
    store_code = resolved["store_code"]

    # Bỏ qua as_of_date từ LLM; luôn dùng ngày nghiệp vụ của hệ thống
    biz_date = resolve_business_date(context)
    effective_date = str(biz_date)

    sql = """
        SELECT sq.id as quote_id, sq.supplier_id, sq.base_unit_price, sq.currency,
               sq.lead_time_days, sq.moq, sq.valid_from, sq.valid_to,
               s.code as supplier_code, s.name as supplier_name,
               se.on_time_rate, se.defect_rate, se.total_score,
               qpb.min_qty, qpb.unit_price as break_unit_price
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
          AND sq.valid_from <= %(as_of_date)s
          AND (sq.valid_to IS NULL OR sq.valid_to >= %(as_of_date)s)
        ORDER BY sq.supplier_id, qpb.min_qty ASC
    """
    rows = execute_sql(sql, {"p": p_id, "l": l_id, "as_of_date": effective_date})
    if not rows:
        prior_rows = execute_sql(
            "SELECT MAX(valid_from) AS latest_from FROM supplier_quotes WHERE product_id = %(p)s AND valid_from <= %(d)s",
            {"p": p_id, "d": effective_date},
        )
        fallback_date = str(prior_rows[0]["latest_from"]) if prior_rows and prior_rows[0]["latest_from"] else None
        if not fallback_date:
            any_rows = execute_sql(
                "SELECT MAX(valid_from) AS latest_from FROM supplier_quotes WHERE product_id = %(p)s",
                {"p": p_id},
            )
            fallback_date = str(any_rows[0]["latest_from"]) if any_rows and any_rows[0]["latest_from"] else None
        if fallback_date and fallback_date != effective_date:
            rows = execute_sql(sql, {"p": p_id, "l": l_id, "as_of_date": fallback_date})

    quotes_by_id: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        qid = r["quote_id"]
        if qid not in quotes_by_id:
            quotes_by_id[qid] = {
                "quote_id": qid,
                "supplier_id": r["supplier_id"],
                "supplier_code": r["supplier_code"],
                "supplier_name": r["supplier_name"],
                "product_id": p_id,
                "sku_code": sku_code,
                "base_unit_price": float(r["base_unit_price"]),
                "currency": r["currency"],
                "lead_time_days": int(r["lead_time_days"]),
                "moq": int(r["moq"]),
                "valid_from": r["valid_from"],
                "valid_to": r["valid_to"],
                "on_time_rate": float(r["on_time_rate"]) if r["on_time_rate"] is not None else 0.85,
                "defect_rate": float(r["defect_rate"]) if r["defect_rate"] is not None else 0.02,
                "total_score": float(r["total_score"]) if r["total_score"] is not None else 80.0,
                "price_breaks": [],
            }
        if r["min_qty"] is not None and r["break_unit_price"] is not None:
            quotes_by_id[qid]["price_breaks"].append({
                "min_qty": int(r["min_qty"]),
                "unit_price": float(r["break_unit_price"])
            })

    final_quotes = []
    for q in quotes_by_id.values():
        vf = q["valid_from"]
        vt = q["valid_to"]
        vt_date = dt.date.fromisoformat(str(vt)[:10]) if vt is not None else None
        is_stale = bool(vt_date is not None and vt_date < biz_date)

        base_entry = {
            "quote_id": q["quote_id"],
            "quote_valid_from": str(vf) if vf is not None else None,
            "quote_valid_to": str(vt) if vt is not None else None,
            "quote_is_stale": is_stale,
            "supplier_id": q["supplier_id"],
            "supplier_code": q["supplier_code"],
            "supplier_name": q["supplier_name"],
            "product_id": q["product_id"],
            "sku_code": q["sku_code"],
            "location_id": l_id,
            "store_code": store_code,
            "base_unit_price": q["base_unit_price"],
            "currency": str(q["currency"]).strip(),
            "lead_time_days": q["lead_time_days"],
            "moq": q["moq"],
            "on_time_rate": q["on_time_rate"],
            "defect_rate": q["defect_rate"],
            "performance_score": q["total_score"],
            "price_breaks": q["price_breaks"],
        }
        final_quotes.append(reprice_quote_for_qty(base_entry, eff_qty))

    return final_quotes
