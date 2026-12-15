import calendar
from dataclasses import dataclass, field
import json
import time
from typing import Any, Dict, List, Optional
import pandas as pd

from backend.core.business_date import resolve_business_date
from backend.core.contract_compliance import (
    _no_active_contract_check,
    check_option_compliance,
)
from backend.core.contract_terms import get_supplier_effective_terms
from backend.core.database import execute_sql, get_db
from backend.core.forecaster import _get_latest_valid_trained_until, get_core_series_pairs
from backend.core.series_state import refresh_series_state
from backend.core.vn_format import fmt_date


@dataclass
class ImportResult:
    rows_total:       int = 0
    rows_inserted:    int = 0
    rows_updated:     int = 0
    rows_skipped:     int = 0
    errors:           list = field(default_factory=list)
    warnings:         list = field(default_factory=list)
    created_policies: list = field(default_factory=list)
    duration_ms:      int = 0

    def to_dict(self) -> dict:
        out = {
            "rows_total":    self.rows_total,
            "rows_inserted": self.rows_inserted,
            "rows_updated":  self.rows_updated,
            "rows_skipped":  self.rows_skipped,
            "errors":        self.errors,
            "warnings":      self.warnings,
            "duration_ms":   self.duration_ms,
        }
        if self.created_policies:
            out["created_policies"] = self.created_policies
        return out


def _get_product_map() -> dict:
    """Trả về {sku_code: product_id} cho tất cả products."""
    rows = execute_sql("SELECT id, sku_code FROM products", {})
    return {r["sku_code"]: r["id"] for r in rows}


def _get_location_map() -> dict:
    """Trả về {code: location_id} cho tất cả locations."""
    rows = execute_sql("SELECT id, code FROM locations", {})
    return {r["code"]: r["id"] for r in rows}


def _get_supplier_map() -> dict:
    """Trả về {code: supplier_id} cho tất cả suppliers."""
    rows = execute_sql("SELECT id, code FROM suppliers", {})
    return {r["code"]: r["id"] for r in rows}


def _write_audit_log(user_id: Optional[int], action: str, entity: str, after_data: dict):
    execute_sql(
        """
        INSERT INTO audit_logs
          (actor_type, actor_id, action, entity, after_data)
        VALUES (%(atype)s, %(uid)s, %(action)s, %(entity)s, %(data)s::jsonb)
        """,
        {
            "atype": "SYSTEM" if user_id is None else "USER",
            "uid": user_id,
            "action": action,
            "entity": entity,
            "data": json.dumps(after_data),
        },
    )


def import_products(data: List[Dict[str, Any]], user_id: int) -> ImportResult:
    t0 = time.perf_counter()
    result = ImportResult(rows_total=len(data))

    for item in data:
        sku_code = str(item["sku_code"]).strip()
        name = str(item["name"]).strip()
        category = str(item["category"]).strip()
        unit = str(item.get("unit") or "pcs").strip() or "pcs"

        rows = execute_sql(
            """
            INSERT INTO products (sku_code, name, category, unit, is_active)
            VALUES (%(sku_code)s, %(name)s, %(category)s, %(unit)s, TRUE)
            ON CONFLICT (sku_code)
            DO UPDATE SET name     = EXCLUDED.name,
                          category = EXCLUDED.category,
                          unit     = EXCLUDED.unit
            RETURNING (xmax = 0) AS inserted
            """,
            {
                "sku_code": sku_code,
                "name": name,
                "category": category,
                "unit": unit,
            },
        )
        if rows and rows[0]["inserted"]:
            result.rows_inserted += 1
        else:
            result.rows_updated += 1

    if result.rows_inserted + result.rows_updated > 0:
        refresh_series_state()

    result.duration_ms = int((time.perf_counter() - t0) * 1000)
    _write_audit_log(
        user_id,
        "IMPORT_PRODUCTS",
        "products",
        {
            "rows": result.rows_inserted + result.rows_updated,
            "rows_inserted": result.rows_inserted,
            "rows_updated": result.rows_updated,
        },
    )
    return result


def import_locations(data: List[Dict[str, Any]], user_id: int) -> ImportResult:
    t0 = time.perf_counter()
    result = ImportResult(rows_total=len(data))

    for item in data:
        code = str(item["code"]).strip()
        name = str(item["name"]).strip()
        region = item.get("region")
        region_val = None if region is None or str(region).strip() == "" else str(region).strip()

        rows = execute_sql(
            """
            INSERT INTO locations (code, name, region)
            VALUES (%(code)s, %(name)s, %(region)s)
            ON CONFLICT (code)
            DO UPDATE SET name = EXCLUDED.name, region = EXCLUDED.region
            RETURNING (xmax = 0) AS inserted
            """,
            {"code": code, "name": name, "region": region_val},
        )
        if rows and rows[0]["inserted"]:
            result.rows_inserted += 1
        else:
            result.rows_updated += 1

    result.duration_ms = int((time.perf_counter() - t0) * 1000)
    _write_audit_log(
        user_id,
        "IMPORT_LOCATIONS",
        "locations",
        {
            "rows": result.rows_inserted + result.rows_updated,
            "rows_inserted": result.rows_inserted,
            "rows_updated": result.rows_updated,
        },
    )
    return result


def import_suppliers(df: pd.DataFrame, user_id: int) -> ImportResult:
    t0 = time.perf_counter()
    result = ImportResult(rows_total=len(df))
    existing_sup_rows = execute_sql(
        "SELECT code, lead_time_days, moq FROM suppliers", {}
    )
    existing_sups = {
        r["code"]: (int(r["lead_time_days"]), int(r["moq"]))
        for r in existing_sup_rows
    }
    ref_date = resolve_business_date()
    imported_rows: List[tuple[int, int, str, int, int]] = []

    for i, row in df.iterrows():
        code = str(row["supplier_code"]).strip()
        name = str(row["name"]).strip()
        lead_time_days = int(float(row["lead_time_days"]))
        moq = int(float(row["moq"]))

        # S7: Cảnh báo ghi đè khi NCC đã có mà lead_time_days hoặc moq thay đổi
        if code in existing_sups:
            old_lt, old_moq = existing_sups[code]
            diff_parts: List[str] = []
            if old_lt != lead_time_days:
                diff_parts.append(f"thời gian giao {old_lt} → {lead_time_days} ngày")
            if old_moq != moq:
                diff_parts.append(f"MOQ {old_moq} → {moq}")
            if diff_parts:
                result.warnings.append(
                    {
                        "row": int(i) + 2,
                        "supplier_code": code,
                        "code": "SUPPLIER_OVERWRITE",
                        "message_vi": f"Ghi đè NCC {code}: " + ", ".join(diff_parts),
                    }
                )

        category = None
        if "category" in df.columns and not pd.isna(row["category"]) and str(row["category"]).strip() != "":
            category = str(row["category"]).strip()

        payment_terms_days = 30
        if (
            "payment_terms_days" in df.columns
            and not pd.isna(row["payment_terms_days"])
            and str(row["payment_terms_days"]).strip() != ""
        ):
            payment_terms_days = int(float(row["payment_terms_days"]))

        rows = execute_sql(
            """
            INSERT INTO suppliers (code, name, category,
              lead_time_days, moq, payment_terms_days, is_active)
            VALUES (%(code)s, %(name)s, %(category)s,
                    %(lead_time_days)s, %(moq)s, %(payment_terms_days)s, TRUE)
            ON CONFLICT (code)
            DO UPDATE SET name = EXCLUDED.name,
                          category = EXCLUDED.category,
                          lead_time_days = EXCLUDED.lead_time_days,
                          moq = EXCLUDED.moq,
                          payment_terms_days = EXCLUDED.payment_terms_days
            RETURNING id, (xmax = 0) AS inserted
            """,
            {
                "code": code,
                "name": name,
                "category": category,
                "lead_time_days": lead_time_days,
                "moq": moq,
                "payment_terms_days": payment_terms_days,
            },
        )
        if rows and rows[0]["inserted"]:
            result.rows_inserted += 1
        else:
            result.rows_updated += 1
        if rows:
            imported_rows.append((int(i) + 2, int(rows[0]["id"]), code, moq, lead_time_days))

    # S4.3: Cảnh báo lệch hợp đồng sau khi nhập (không chặn import)
    with get_db() as session:
        for row_no, sid, code, moq, lt in imported_rows:
            eff = get_supplier_effective_terms(sid, as_of=ref_date, conn=session)
            if not (eff.get("active_contracts") or []):
                chk = _no_active_contract_check(session, sid, ref_date)
                result.warnings.append(
                    {
                        "row": row_no,
                        "supplier_code": code,
                        "code": "NO_ACTIVE_CONTRACT",
                        "message_vi": chk["message_vi"],
                    }
                )
                continue
            terms = eff.get("terms") or []
            moq_t = next((t for t in terms if t["term_type"] == "MOQ"), None)
            if moq_t is None:
                result.warnings.append(
                    {
                        "row": row_no,
                        "supplier_code": code,
                        "code": "TERMS_UNCONFIRMED",
                        "message_vi": "chưa kiểm tra được MOQ do điều khoản chưa được xác nhận",
                    }
                )
            else:
                c_moq = int(round(float(moq_t["value_num"])))
                if moq != c_moq:
                    result.warnings.append(
                        {
                            "row": row_no,
                            "supplier_code": code,
                            "code": "MOQ_MISMATCH",
                            "message_vi": f"số lượng tối thiểu (MOQ) nhập {moq} đv lệch hợp đồng {c_moq} đv",
                        }
                    )
            lt_t = next((t for t in terms if t["term_type"] == "LEAD_TIME_DAYS"), None)
            if lt_t is None:
                result.warnings.append(
                    {
                        "row": row_no,
                        "supplier_code": code,
                        "code": "TERMS_UNCONFIRMED",
                        "message_vi": "chưa kiểm tra được thời gian giao hàng do điều khoản chưa được xác nhận",
                    }
                )
            else:
                c_lt = int(round(float(lt_t["value_num"])))
                if lt != c_lt:
                    result.warnings.append(
                        {
                            "row": row_no,
                            "supplier_code": code,
                            "code": "LEAD_TIME_MISMATCH",
                            "message_vi": f"thời gian giao nhập {lt} ngày lệch hợp đồng {c_lt} ngày",
                        }
                    )

    result.duration_ms = int((time.perf_counter() - t0) * 1000)
    _write_audit_log(
        user_id,
        "IMPORT_SUPPLIERS",
        "suppliers",
        {
            "rows": result.rows_inserted + result.rows_updated,
            "rows_inserted": result.rows_inserted,
            "rows_updated": result.rows_updated,
        },
    )
    return result


def import_sales(df: pd.DataFrame, user_id: Optional[int]) -> ImportResult:
    t0 = time.perf_counter()
    result = ImportResult(rows_total=len(df))
    product_map = _get_product_map()
    location_map = _get_location_map()

    dates_imported: List[str] = []
    first_row_by_date: Dict[str, int] = {}

    for i, row in df.iterrows():
        item_id = "" if pd.isna(row["item_id"]) else str(row["item_id"]).strip()
        store_id = "" if pd.isna(row["store_id"]) else str(row["store_id"]).strip()
        pid = product_map.get(item_id)
        lid = location_map.get(store_id)

        if pid is None or lid is None:
            result.rows_skipped += 1
            result.errors.append(
                {
                    "row": int(i) + 2,
                    "column": "item_id,store_id",
                    "value": f"{item_id},{store_id}",
                    "message": "Không tìm thấy SKU hoặc cửa hàng trong hệ thống",
                    "hint": "Gọi POST /api/import/products hoặc /api/import/locations trước",
                }
            )
            continue

        sale_date = str(row["date"]).strip()
        qty_sold = int(float(row["qty_sold"]))
        sell_price = None
        if (
            "sell_price" in df.columns
            and not pd.isna(row["sell_price"])
            and str(row["sell_price"]).strip() != ""
        ):
            sell_price = round(float(row["sell_price"]), 2)

        rows = execute_sql(
            """
            INSERT INTO demand_history
              (product_id, location_id, sale_date, qty_sold, sell_price)
            VALUES (%(pid)s, %(lid)s, %(date)s, %(qty)s, %(price)s)
            ON CONFLICT (product_id, location_id, sale_date)
            DO UPDATE SET qty_sold   = EXCLUDED.qty_sold,
                          sell_price = EXCLUDED.sell_price
            RETURNING (xmax = 0) AS inserted
            """,
            {
                "pid": pid,
                "lid": lid,
                "date": sale_date,
                "qty": qty_sold,
                "price": sell_price,
            },
        )
        if rows and rows[0]["inserted"]:
            result.rows_inserted += 1
        else:
            result.rows_updated += 1
        dates_imported.append(sale_date)
        first_row_by_date.setdefault(sale_date, int(i) + 2)

    if dates_imported:
        refresh_series_state()
        # S3.2: Cảnh báo khi ngày mới (> trained_until) chỉ có một phần chuỗi lõi
        trained_until = _get_latest_valid_trained_until()
        core_pairs = get_core_series_pairs()
        if trained_until and core_pairs:
            new_dates = sorted({d for d in dates_imported if d > trained_until})
            if new_dates:
                c_pids = [p for p, _ in core_pairs]
                c_lids = [l for _, l in core_pairs]
                total_core = len(core_pairs)
                for nd in new_dates:
                    pres = execute_sql(
                        """
                        WITH core_pairs AS (
                            SELECT * FROM unnest(%(pids)s::bigint[], %(lids)s::bigint[]) AS t(product_id, location_id)
                        )
                        SELECT COUNT(*) AS cnt
                        FROM core_pairs cp
                        JOIN demand_history dh
                          ON dh.product_id = cp.product_id
                         AND dh.location_id = cp.location_id
                         AND dh.sale_date = %(d)s::date
                        """,
                        {"pids": c_pids, "lids": c_lids, "d": nd},
                    )
                    present = int(pres[0]["cnt"]) if pres else 0
                    if present < total_core:
                        result.warnings.append(
                            {
                                "row": first_row_by_date.get(nd, 2),
                                "date": nd,
                                "code": "PARTIAL_CORE_DATE",
                                "message_vi": (
                                    f"Ngày {fmt_date(nd)} có {present}/{total_core} chuỗi lõi; "
                                    "dự báo toàn hệ thống chưa chạy lại cho tới khi đủ."
                                ),
                            }
                        )

    result.duration_ms = int((time.perf_counter() - t0) * 1000)
    min_date = min(dates_imported) if dates_imported else None
    max_date = max(dates_imported) if dates_imported else None
    _write_audit_log(
        user_id,
        "IMPORT_SALES",
        "demand_history",
        {
            "rows": result.rows_inserted + result.rows_updated,
            "date_range": [min_date, max_date],
        },
    )
    return result


def _resolve_default_policy_values(category: str, location_id: int, store_code: str) -> Dict[str, Any]:
    """S2: Tính chính sách tồn kho mặc định theo trung vị: (nhóm, cửa hàng) -> nhóm -> toàn hệ thống."""
    tiers = [
        (
            """
            SELECT COUNT(*) AS n,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY ip.safety_days) AS safety_days,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY ip.target_cover_days) AS target_cover_days,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY ip.max_stock_days) AS max_stock_days,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY ip.lead_time_days) AS lead_time_days
            FROM inventory_policies ip
            JOIN products p ON p.id = ip.product_id
            WHERE p.category = %(cat)s AND ip.location_id = %(lid)s
            """,
            {"cat": category, "lid": location_id},
            f"trung vị nhóm {category} tại {store_code}",
        ),
        (
            """
            SELECT COUNT(*) AS n,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY ip.safety_days) AS safety_days,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY ip.target_cover_days) AS target_cover_days,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY ip.max_stock_days) AS max_stock_days,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY ip.lead_time_days) AS lead_time_days
            FROM inventory_policies ip
            JOIN products p ON p.id = ip.product_id
            WHERE p.category = %(cat)s
            """,
            {"cat": category},
            f"trung vị nhóm {category}",
        ),
        (
            """
            SELECT COUNT(*) AS n,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY safety_days) AS safety_days,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY target_cover_days) AS target_cover_days,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY max_stock_days) AS max_stock_days,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY lead_time_days) AS lead_time_days
            FROM inventory_policies
            """,
            {},
            "trung vị toàn hệ thống",
        ),
    ]
    for sql, params, source_label in tiers:
        rows = execute_sql(sql, params)
        if rows and int(rows[0]["n"] or 0) > 0:
            r = rows[0]
            return {
                "safety_days": round(float(r["safety_days"]), 2) if r["safety_days"] is not None else 7.0,
                "target_cover_days": round(float(r["target_cover_days"]), 2) if r["target_cover_days"] is not None else 21.0,
                "max_stock_days": round(float(r["max_stock_days"]), 2) if r["max_stock_days"] is not None else 60.0,
                "lead_time_days": int(round(float(r["lead_time_days"]))) if r["lead_time_days"] is not None else 5,
                "median_source": source_label,
            }
    return {
        "safety_days": 7.0,
        "target_cover_days": 21.0,
        "max_stock_days": 60.0,
        "lead_time_days": 5,
        "median_source": "mặc định hệ thống",
    }


def import_inventory(df: pd.DataFrame, user_id: Optional[int], *, update_on_order: bool = True) -> ImportResult:
    t0 = time.perf_counter()
    result = ImportResult(rows_total=len(df))
    prod_rows = execute_sql("SELECT id, sku_code, category FROM products", {})
    product_map = {r["sku_code"]: (int(r["id"]), str(r["category"])) for r in prod_rows}
    location_map = _get_location_map()

    for i, row in df.iterrows():
        item_id = "" if pd.isna(row["item_id"]) else str(row["item_id"]).strip()
        store_id = "" if pd.isna(row["store_id"]) else str(row["store_id"]).strip()
        pinfo = product_map.get(item_id)
        lid = location_map.get(store_id)

        if pinfo is None or lid is None:
            result.rows_skipped += 1
            result.errors.append(
                {
                    "row": int(i) + 2,
                    "column": "item_id,store_id",
                    "value": f"{item_id},{store_id}",
                    "message": "Chưa có bản ghi tồn kho, bỏ qua",
                    "hint": "Gọi POST /api/import/products hoặc /api/import/locations trước",
                }
            )
            continue

        pid, category = pinfo
        on_hand = int(float(row["on_hand"]))

        # S2 + 5A (A3 cách a): API kết nối cửa hàng chỉ cập nhật on_hand, giữ nguyên on_order nguyên tử trên DB
        if update_on_order:
            on_order = int(float(row["on_order"]))
            upserted = execute_sql(
                """
                INSERT INTO inventory_levels (product_id, location_id, on_hand, on_order, updated_at)
                VALUES (%(pid)s, %(lid)s, %(on_hand)s, %(on_order)s, now())
                ON CONFLICT (product_id, location_id) DO UPDATE
                SET on_hand    = EXCLUDED.on_hand,
                    on_order   = EXCLUDED.on_order,
                    updated_at = now()
                RETURNING (xmax = 0) AS inserted
                """,
                {
                    "on_hand": on_hand,
                    "on_order": on_order,
                    "pid": pid,
                    "lid": lid,
                },
            )
        else:
            upserted = execute_sql(
                """
                INSERT INTO inventory_levels (product_id, location_id, on_hand, on_order, updated_at)
                VALUES (%(pid)s, %(lid)s, %(on_hand)s, 0, now())
                ON CONFLICT (product_id, location_id) DO UPDATE
                SET on_hand    = EXCLUDED.on_hand,
                    updated_at = now()
                RETURNING (xmax = 0) AS inserted
                """,
                {
                    "on_hand": on_hand,
                    "pid": pid,
                    "lid": lid,
                },
            )
        if upserted and upserted[0]["inserted"]:
            result.rows_inserted += 1
            existing_pol = execute_sql(
                "SELECT 1 FROM inventory_policies WHERE product_id = %(pid)s AND location_id = %(lid)s LIMIT 1",
                {"pid": pid, "lid": lid},
            )
            if not existing_pol:
                pol = _resolve_default_policy_values(category, lid, store_id)
                execute_sql(
                    """
                    INSERT INTO inventory_policies
                      (product_id, location_id, safety_days, target_cover_days, max_stock_days,
                       default_supplier_id, lead_time_days)
                    VALUES (%(pid)s, %(lid)s, %(sd)s, %(tc)s, %(ms)s, NULL, %(lt)s)
                    ON CONFLICT (product_id, location_id) DO NOTHING
                    """,
                    {
                        "pid": pid,
                        "lid": lid,
                        "sd": pol["safety_days"],
                        "tc": pol["target_cover_days"],
                        "ms": pol["max_stock_days"],
                        "lt": pol["lead_time_days"],
                    },
                )
                result.created_policies.append(
                    {
                        "sku_code": item_id,
                        "store_code": store_id,
                        "category": category,
                        "safety_days": pol["safety_days"],
                        "target_cover_days": pol["target_cover_days"],
                        "max_stock_days": pol["max_stock_days"],
                        "lead_time_days": pol["lead_time_days"],
                        "default_supplier_id": None,
                        "median_source": pol["median_source"],
                    }
                )
        else:
            result.rows_updated += 1

    if result.rows_inserted + result.rows_updated > 0:
        refresh_series_state()

    result.duration_ms = int((time.perf_counter() - t0) * 1000)
    _write_audit_log(
        user_id,
        "IMPORT_INVENTORY",
        "inventory_levels",
        {
            "rows": result.rows_inserted + result.rows_updated,
            "rows_inserted": result.rows_inserted,
            "rows_updated": result.rows_updated,
            "rows_skipped": result.rows_skipped,
            "created_policies": len(result.created_policies),
        },
    )
    return result


def import_quotes(df: pd.DataFrame, user_id: int) -> ImportResult:
    t0 = time.perf_counter()
    result = ImportResult(rows_total=len(df))
    supplier_map = _get_supplier_map()
    product_map = _get_product_map()
    location_map = _get_location_map()

    sup_defaults_rows = execute_sql(
        "SELECT id, lead_time_days, moq FROM suppliers", {}
    )
    sup_defaults = {r["id"]: (r["lead_time_days"], r["moq"]) for r in sup_defaults_rows}

    for i, row in df.iterrows():
        sup_code = "" if pd.isna(row["supplier_code"]) else str(row["supplier_code"]).strip()
        item_id = "" if pd.isna(row["item_id"]) else str(row["item_id"]).strip()
        store_id = "" if pd.isna(row["store_id"]) else str(row["store_id"]).strip()

        sid = supplier_map.get(sup_code)
        pid = product_map.get(item_id)
        lid = location_map.get(store_id)

        if sid is None or pid is None or lid is None:
            result.rows_skipped += 1
            result.errors.append(
                {
                    "row": int(i) + 2,
                    "column": "supplier_code,item_id,store_id",
                    "value": f"{sup_code},{item_id},{store_id}",
                    "message": "Không tìm thấy nhà cung cấp, SKU hoặc cửa hàng",
                    "hint": "Import danh mục gốc trước khi import báo giá",
                }
            )
            continue

        month_str = str(row["month"]).strip()
        year_int, month_int = [int(x) for x in month_str.split("-")]
        last_day = calendar.monthrange(year_int, month_int)[1]
        valid_from = f"{month_str}-01"
        valid_to = f"{month_str}-{last_day:02d}"

        unit_cost = round(float(row["unit_cost"]), 2)
        default_lt, default_moq = sup_defaults.get(sid, (7, 1))

        lead_time_days = default_lt
        if (
            "lead_time_days" in df.columns
            and not pd.isna(row["lead_time_days"])
            and str(row["lead_time_days"]).strip() != ""
        ):
            lead_time_days = int(float(row["lead_time_days"]))

        moq = default_moq
        if "moq" in df.columns and not pd.isna(row["moq"]) and str(row["moq"]).strip() != "":
            moq = int(float(row["moq"]))

        currency = "USD"
        if "currency" in df.columns and not pd.isna(row["currency"]) and str(row["currency"]).strip() != "":
            currency = str(row["currency"]).strip().upper()[:3]

        # Vô hiệu hóa báo giá cũ cùng kỳ (đảm bảo valid_to >= valid_from theo CHECK constraint)
        execute_sql(
            """
            UPDATE supplier_quotes
            SET valid_to = GREATEST(valid_from, %(valid_from)s::date - 1)
            WHERE supplier_id = %(sid)s
              AND product_id  = %(pid)s
              AND location_id = %(lid)s
              AND valid_from <= %(valid_from)s::date
              AND (valid_to IS NULL OR valid_to >= %(valid_from)s::date)
            """,
            {
                "valid_from": valid_from,
                "sid": sid,
                "pid": pid,
                "lid": lid,
            },
        )

        quote_rows = execute_sql(
            """
            INSERT INTO supplier_quotes
              (supplier_id, product_id, location_id, base_unit_price, currency,
               lead_time_days, moq, valid_from, valid_to)
            VALUES
              (%(sid)s, %(pid)s, %(lid)s, %(unit_cost)s, %(currency)s,
               %(lt)s, %(moq)s, %(valid_from)s::date, %(valid_to)s::date)
            RETURNING id
            """,
            {
                "sid": sid,
                "pid": pid,
                "lid": lid,
                "unit_cost": unit_cost,
                "currency": currency,
                "lt": lead_time_days,
                "moq": moq,
                "valid_from": valid_from,
                "valid_to": valid_to,
            },
        )
        quote_id = quote_rows[0]["id"]

        # Bậc 1: (quote_id, 1, unit_cost)
        breaks = [(1, unit_cost)]

        # Bậc 2: tier1
        if (
            "tier1_min_qty" in df.columns
            and not pd.isna(row["tier1_min_qty"])
            and str(row["tier1_min_qty"]).strip() != ""
        ):
            t1_qty = int(float(row["tier1_min_qty"]))
            t1_disc = 0.0
            if (
                "tier1_discount" in df.columns
                and not pd.isna(row["tier1_discount"])
                and str(row["tier1_discount"]).strip() != ""
            ):
                t1_disc = float(row["tier1_discount"])
            t1_price = round(unit_cost * (1.0 - t1_disc), 2)
            breaks.append((t1_qty, t1_price))

        # Bậc 3: tier2
        if (
            "tier2_min_qty" in df.columns
            and not pd.isna(row["tier2_min_qty"])
            and str(row["tier2_min_qty"]).strip() != ""
        ):
            t2_qty = int(float(row["tier2_min_qty"]))
            t2_disc = 0.0
            if (
                "tier2_discount" in df.columns
                and not pd.isna(row["tier2_discount"])
                and str(row["tier2_discount"]).strip() != ""
            ):
                t2_disc = float(row["tier2_discount"])
            t2_price = round(unit_cost * (1.0 - t2_disc), 2)
            breaks.append((t2_qty, t2_price))

        for min_qty, price in breaks:
            execute_sql(
                """
                INSERT INTO quote_price_breaks (quote_id, min_qty, unit_price)
                VALUES (%(qid)s, %(min_qty)s, %(price)s)
                ON CONFLICT (quote_id, min_qty)
                DO UPDATE SET unit_price = EXCLUDED.unit_price
                """,
                {"qid": quote_id, "min_qty": min_qty, "price": price},
            )

        result.rows_inserted += 1

        # S4.3: Cảnh báo lệch điều khoản hợp đồng đã xác nhận (không chặn import)
        comp = check_option_compliance(
            None,
            supplier_id=int(sid),
            sku_code=item_id,
            store_code=store_id,
            unit_price=unit_cost,
            qty=moq,
            data_moq=moq,
            data_lead_time_days=lead_time_days,
            as_of=valid_from,
        )
        allowed_warn_codes = {
            "NO_ACTIVE_CONTRACT",
            "PRICE_ABOVE_CEILING",
            "MOQ_MISMATCH",
            "LEAD_TIME_MISMATCH",
            "TERMS_UNCONFIRMED",
        }
        for chk in comp.get("checks") or []:
            if chk.get("code") in allowed_warn_codes:
                result.warnings.append(
                    {
                        "row": int(i) + 2,
                        "supplier_code": sup_code,
                        "sku_code": item_id,
                        "store_code": store_id,
                        "code": chk["code"],
                        "message_vi": chk["message_vi"],
                    }
                )

    result.duration_ms = int((time.perf_counter() - t0) * 1000)
    _write_audit_log(
        user_id,
        "IMPORT_QUOTES",
        "supplier_quotes",
        {
            "rows": result.rows_inserted,
            "rows_inserted": result.rows_inserted,
            "rows_skipped": result.rows_skipped,
        },
    )
    return result
