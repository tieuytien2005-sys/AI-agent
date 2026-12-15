"""5A (A3 & A3b): API nhận dữ liệu bán hàng/tồn kho/nhận hàng từ cửa hàng và API quản trị kết nối."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import secrets
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend.core.database import execute_sql, get_db, text
from backend.core.forecaster import _get_latest_valid_trained_until
from backend.core.importers import import_inventory, import_sales
from backend.core.ingest_pipeline import (
    get_store_statuses,
    pipeline_coordinator,
    store_ingest_tables_ready,
)
from backend.core.security import require_role
from backend.core.settings import get_setting
from backend.core.validators import validate_inventory_csv, validate_sales_csv
from backend.core.vn_format import fmt_date

router = APIRouter(prefix="/api/ingest", tags=["Store Ingest"])

MAX_INGEST_ROWS = 5000
MAX_BACKFILL_DAYS = 14
_NOT_ENABLED_MSG = "Tính năng kết nối cửa hàng chưa bật trên DB này."


class SalesItem(BaseModel):
    sku: str
    qty: Any
    sell_price: Optional[Any] = None


class InventoryItem(BaseModel):
    sku: str
    on_hand: Any


class ReceiptItem(BaseModel):
    pr_code: str
    sku: str
    qty: Any


class DailyIngestPayload(BaseModel):
    batch_id: str = Field(..., min_length=1, max_length=100)
    date: str = Field(..., description="Ngày dữ liệu YYYY-MM-DD")
    sales: List[SalesItem] = Field(default_factory=list)
    inventory: List[InventoryItem] = Field(default_factory=list)
    receipts: List[ReceiptItem] = Field(default_factory=list)


def _not_enabled_response() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "enabled": False,
            "code": "STORE_INGEST_NOT_ENABLED",
            "detail": _NOT_ENABLED_MSG,
            "message": _NOT_ENABLED_MSG,
        },
    )


def _hash_store_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _canonical_payload_sha256(payload: DailyIngestPayload) -> str:
    raw = json.dumps(payload.model_dump(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _write_ingest_audit(
    action: str,
    entity: str,
    after_data: Dict[str, Any],
    *,
    actor_type: str = "SYSTEM",
    actor_id: Optional[int] = None,
    entity_id: Optional[int] = None,
) -> None:
    execute_sql(
        """
        INSERT INTO audit_logs (actor_type, actor_id, action, entity, entity_id, after_data)
        VALUES (%(atype)s, %(aid)s, %(act)s, %(ent)s, %(eid)s, %(data)s::jsonb)
        """,
        {
            "atype": actor_type,
            "aid": actor_id,
            "act": action,
            "ent": entity,
            "eid": entity_id,
            "data": json.dumps(after_data, ensure_ascii=False),
        },
    )


def _resolve_system_ingest_user_id() -> Optional[int]:
    """Dùng tài khoản hệ thống sẵn có system@poc.local (is_active=false); fallback None -> SYSTEM."""
    rows = execute_sql("SELECT id FROM users WHERE email = 'system@poc.local' LIMIT 1", {})
    return int(rows[0]["id"]) if rows else None


def _get_location_by_code(store_code: str) -> Optional[Dict[str, Any]]:
    rows = execute_sql(
        "SELECT id, code, name, region FROM locations WHERE code = %(code)s LIMIT 1",
        {"code": store_code.strip()},
    )
    return rows[0] if rows else None


def _authenticate_store_key(store_code: str, x_store_key: Optional[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Xác thực X-Store-Key thuộc đúng store_code và đang hoạt động (401/403 nếu sai)."""
    if not x_store_key or not x_store_key.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Thiếu khóa xác thực X-Store-Key.",
        )

    loc = _get_location_by_code(store_code)
    if not loc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy cửa hàng '{store_code}'.",
        )

    provided_hash = _hash_store_key(x_store_key.strip())
    conn_rows = execute_sql(
        """
        SELECT location_id, api_key_hash, is_active, last_push_at, last_data_date
        FROM store_connections
        WHERE location_id = %(lid)s
        LIMIT 1
        """,
        {"lid": int(loc["id"])},
    )
    conn = conn_rows[0] if conn_rows else None
    if conn is not None and hmac.compare_digest(str(conn["api_key_hash"]), provided_hash):
        if not conn["is_active"]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Khóa của cửa hàng '{store_code}' đã bị thu hồi.",
            )
        return loc, conn

    # Phân biệt khóa của cửa hàng khác (403) với khóa không hợp lệ (401)
    other = execute_sql(
        "SELECT location_id FROM store_connections WHERE api_key_hash = %(h)s LIMIT 1",
        {"h": provided_hash},
    )
    if other:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Khóa X-Store-Key không thuộc cửa hàng '{store_code}'.",
        )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Khóa X-Store-Key không hợp lệ.",
    )


def _validate_receipts(
    receipts: List[ReceiptItem],
    location_id: int,
    store_code: str,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    A3b: Kiểm tra mảng receipts (pr_code, sku, qty):
    - qty nguyên > 0; SKU tồn tại; PR tồn tại & APPROVED;
    - tồn tại bản ghi inbound_shipments đúng cửa hàng; tổng nhận (đã nhận + lô này) <= qty_ordered.
    Trả về (validated_ops, errors).
    """
    if not receipts:
        return [], []

    prod_rows = execute_sql("SELECT id, sku_code FROM products", {})
    prod_map = {str(r["sku_code"]): int(r["id"]) for r in prod_rows}

    pr_codes = sorted({str(item.pr_code or "").strip() for item in receipts if str(item.pr_code or "").strip()})
    pr_rows = (
        execute_sql(
            "SELECT id, code, status FROM purchase_requests WHERE code = ANY(%(codes)s::text[])",
            {"codes": pr_codes},
        )
        if pr_codes
        else []
    )
    pr_map = {str(r["code"]): r for r in pr_rows}

    pr_ids = [int(r["id"]) for r in pr_rows]
    ship_rows = (
        execute_sql(
            """
            SELECT id, pr_id, product_id, location_id, qty_ordered, qty_received, status
            FROM inbound_shipments
            WHERE pr_id = ANY(%(pids)s::bigint[]) AND location_id = %(lid)s
            """,
            {"pids": pr_ids, "lid": location_id},
        )
        if pr_ids
        else []
    )
    ship_map = {(int(r["pr_id"]), int(r["product_id"])): r for r in ship_rows}

    errors: List[Dict[str, Any]] = []
    ops: List[Dict[str, Any]] = []
    cumulative_by_ship: Dict[int, int] = {}

    for idx, item in enumerate(receipts, start=1):
        pr_code = str(item.pr_code or "").strip()
        sku = str(item.sku or "").strip()
        raw_qty = item.qty

        # Kiểm tra qty nguyên dương
        qty_val: Optional[int] = None
        try:
            if isinstance(raw_qty, bool):
                raise ValueError("bool")
            fval = float(raw_qty)
            if not fval.is_integer() or int(fval) <= 0:
                raise ValueError("non-positive")
            qty_val = int(fval)
        except Exception:
            errors.append(
                {
                    "section": "receipts",
                    "row": idx,
                    "column": "qty",
                    "value": str(raw_qty),
                    "message": "Số lượng nhận (qty) phải là số nguyên > 0",
                }
            )

        pid = prod_map.get(sku)
        if pid is None:
            errors.append(
                {
                    "section": "receipts",
                    "row": idx,
                    "column": "sku",
                    "value": sku,
                    "message": f"SKU '{sku}' chưa có trong hệ thống",
                }
            )

        pr_row = pr_map.get(pr_code)
        if pr_row is None:
            errors.append(
                {
                    "section": "receipts",
                    "row": idx,
                    "column": "pr_code",
                    "value": pr_code,
                    "message": f"Không tìm thấy phiếu đề xuất '{pr_code}'",
                }
            )
            continue

        if str(pr_row["status"]).upper() != "APPROVED":
            errors.append(
                {
                    "section": "receipts",
                    "row": idx,
                    "column": "pr_code",
                    "value": pr_code,
                    "message": f"Phiếu '{pr_code}' không ở trạng thái APPROVED (hiện tại: {pr_row['status']})",
                }
            )
            continue

        if pid is None or qty_val is None:
            continue

        ship = ship_map.get((int(pr_row["id"]), pid))
        if ship is None:
            errors.append(
                {
                    "section": "receipts",
                    "row": idx,
                    "column": "pr_code,sku",
                    "value": f"{pr_code},{sku}",
                    "message": f"Không tìm thấy lô hàng đang về cho phiếu '{pr_code}', SKU '{sku}' tại cửa hàng '{store_code}'",
                }
            )
            continue

        sid = int(ship["id"])
        already = int(ship["qty_received"]) + cumulative_by_ship.get(sid, 0)
        ordered = int(ship["qty_ordered"])
        if already + qty_val > ordered:
            errors.append(
                {
                    "section": "receipts",
                    "row": idx,
                    "column": "qty",
                    "value": str(qty_val),
                    "message": (
                        f"Số lượng nhận vượt quá số đặt cho phiếu '{pr_code}' ({sku}): "
                        f"đã nhận {already} + nhận thêm {qty_val} > đặt {ordered}"
                    ),
                }
            )
            continue

        cumulative_by_ship[sid] = cumulative_by_ship.get(sid, 0) + qty_val
        ops.append(
            {
                "shipment_id": sid,
                "pr_code": pr_code,
                "product_id": pid,
                "location_id": location_id,
                "sku": sku,
                "qty": qty_val,
            }
        )

    return ops, errors


def _record_rejected_batch(
    location_id: int,
    store_code: str,
    batch_id: str,
    payload_sha256: str,
    parsed_date: Optional[dt.date],
    sales_rows: int,
    inv_rows: int,
    errors: List[Dict[str, Any]],
) -> int:
    rows = execute_sql(
        """
        INSERT INTO ingest_batches (
            location_id, batch_id, payload_sha256, data_date,
            sales_rows, inventory_rows, status, errors
        )
        VALUES (
            %(lid)s, %(bid)s, %(sha)s, %(d)s,
            %(sr)s, %(ir)s, 'REJECTED', %(errs)s::jsonb
        )
        RETURNING id
        """,
        {
            "lid": location_id,
            "bid": batch_id,
            "sha": payload_sha256,
            "d": parsed_date,
            "sr": sales_rows,
            "ir": inv_rows,
            "errs": json.dumps(errors, ensure_ascii=False),
        },
    )
    ingest_batch_id = int(rows[0]["id"])
    _write_ingest_audit(
        "INGEST_BATCH_REJECTED",
        "ingest_batches",
        {
            "store_code": store_code,
            "batch_id": batch_id,
            "data_date": parsed_date.isoformat() if parsed_date else None,
            "error_count": len(errors),
        },
        entity_id=ingest_batch_id,
    )
    return ingest_batch_id


@router.post("/{store_code}/daily", summary="Cửa hàng gửi dữ liệu bán hàng, tồn kho và nhận hàng hằng ngày")
def ingest_store_daily(
    store_code: str,
    payload: DailyIngestPayload,
    x_store_key: Optional[str] = Header(None, alias="X-Store-Key"),
):
    if not store_ingest_tables_ready():
        return _not_enabled_response()

    loc, conn = _authenticate_store_key(store_code, x_store_key)
    location_id = int(loc["id"])
    clean_store = str(loc["code"])
    batch_id = payload.batch_id.strip()
    payload_sha = _canonical_payload_sha256(payload)

    # 1. Chống gửi trùng / xung đột batch_id
    existing_rows = execute_sql(
        """
        SELECT id, payload_sha256, status, data_date, sales_rows, inventory_rows, errors
        FROM ingest_batches
        WHERE location_id = %(lid)s AND batch_id = %(bid)s
        LIMIT 1
        """,
        {"lid": location_id, "bid": batch_id},
    )
    if existing_rows:
        ex = existing_rows[0]
        if str(ex["payload_sha256"]) == payload_sha:
            if ex["status"] == "ACCEPTED":
                _write_ingest_audit(
                    "INGEST_BATCH_DUPLICATE",
                    "ingest_batches",
                    {"store_code": clean_store, "batch_id": batch_id},
                    entity_id=int(ex["id"]),
                )
                return JSONResponse(
                    status_code=status.HTTP_200_OK,
                    content={
                        "status": "DUPLICATE",
                        "ingest_batch_id": int(ex["id"]),
                        "batch_id": batch_id,
                        "store_code": clean_store,
                        "message": "Lô đã được ghi nhận trước đó, không ghi lại.",
                    },
                )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "message": "Lô này đã bị từ chối trước đó với cùng nội dung.",
                    "ingest_batch_id": int(ex["id"]),
                    "batch_id": batch_id,
                    "status": "REJECTED",
                    "errors": ex.get("errors") or [],
                },
            )
        _write_ingest_audit(
            "INGEST_BATCH_CONFLICT",
            "ingest_batches",
            {"store_code": clean_store, "batch_id": batch_id},
            entity_id=int(ex["id"]),
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": f"batch_id '{batch_id}' đã tồn tại cho cửa hàng '{clean_store}' với nội dung khác.",
                "ingest_batch_id": int(ex["id"]),
                "batch_id": batch_id,
            },
        )

    # 2. Kiểm tra kích thước lô (tối đa 5.000 dòng)
    total_rows = len(payload.sales) + len(payload.inventory) + len(payload.receipts)
    errors: List[Dict[str, Any]] = []
    parsed_date: Optional[dt.date] = None

    try:
        parsed_date = dt.date.fromisoformat(str(payload.date).strip())
    except ValueError:
        errors.append(
            {
                "section": "header",
                "row": 0,
                "column": "date",
                "value": str(payload.date),
                "message": "date phải đúng định dạng YYYY-MM-DD",
            }
        )

    if total_rows == 0:
        errors.append(
            {
                "section": "header",
                "row": 0,
                "column": "payload",
                "value": "0",
                "message": "Lô gửi không được rỗng (cần ít nhất 1 dòng sales, inventory hoặc receipts).",
            }
        )
    elif total_rows > MAX_INGEST_ROWS:
        errors.append(
            {
                "section": "header",
                "row": 0,
                "column": "payload",
                "value": str(total_rows),
                "message": f"Kích thước lô vượt giới hạn tối đa {MAX_INGEST_ROWS} dòng (nhận {total_rows}).",
            }
        )

    # 3. Kiểm tra quy tắc ngày: không cũ hơn last_data_date quá 14 ngày; không vượt quá trained_until + max_days_after
    if parsed_date is not None:
        ref_last: Optional[dt.date] = conn.get("last_data_date")
        if ref_last is None:
            hist_rows = execute_sql(
                "SELECT MAX(sale_date) AS max_d FROM demand_history WHERE location_id = %(lid)s",
                {"lid": location_id},
            )
            ref_last = hist_rows[0]["max_d"] if hist_rows else None
        if ref_last is not None:
            if isinstance(ref_last, str):
                ref_last = dt.date.fromisoformat(ref_last[:10])
            if parsed_date < ref_last - dt.timedelta(days=MAX_BACKFILL_DAYS):
                errors.append(
                    {
                        "section": "header",
                        "row": 0,
                        "column": "date",
                        "value": parsed_date.isoformat(),
                        "message": (
                            f"Ngày dữ liệu {fmt_date(parsed_date)} cũ hơn ngày dữ liệu cuối "
                            f"{fmt_date(ref_last)} của cửa hàng quá {MAX_BACKFILL_DAYS} ngày."
                        ),
                    }
                )
        # Kiểm tra ngày quá xa tương tự validate_sales_csv cả khi sales rỗng
        if not payload.sales:
            trained_raw = _get_latest_valid_trained_until()
            max_days_after = int(get_setting("import.max_sales_days_after_business_date"))
            if trained_raw:
                tu = dt.date.fromisoformat(str(trained_raw)[:10])
                if parsed_date > tu + dt.timedelta(days=max_days_after):
                    errors.append(
                        {
                            "section": "header",
                            "row": 0,
                            "column": "date",
                            "value": parsed_date.isoformat(),
                            "message": (
                                f"Ngày dữ liệu {fmt_date(parsed_date)} vượt quá ngày nghiệp vụ "
                                f"{fmt_date(tu)} hơn {max_days_after} ngày."
                            ),
                        }
                    )

    # 4. Kiểm tra sales bằng validate_sales_csv có sẵn
    df_sales = pd.DataFrame()
    if payload.sales and parsed_date is not None:
        sales_records = [
            {
                "item_id": str(item.sku).strip(),
                "store_id": clean_store,
                "date": parsed_date.isoformat(),
                "qty_sold": item.qty,
                **({"sell_price": item.sell_price} if item.sell_price is not None else {}),
            }
            for item in payload.sales
        ]
        df_sales = pd.DataFrame(sales_records)
        sales_ok, sales_errs = validate_sales_csv(df_sales)
        if not sales_ok:
            for e in sales_errs:
                errors.append({"section": "sales", **e})

    # 5. Kiểm tra inventory bằng validate_inventory_csv (cách a: không bắt cột on_order, cho phép SKU mới)
    df_inv = pd.DataFrame()
    if payload.inventory:
        inv_records = [
            {
                "item_id": str(item.sku).strip(),
                "store_id": clean_store,
                "on_hand": item.on_hand,
            }
            for item in payload.inventory
        ]
        df_inv = pd.DataFrame(inv_records)
        inv_ok, inv_errs = validate_inventory_csv(
            df_inv,
            check_db=True,
            require_on_order=False,
            allow_new_pair=True,
        )
        if not inv_ok:
            for e in inv_errs:
                errors.append({"section": "inventory", **e})

    # 6. Kiểm tra receipts (A3b)
    receipt_ops, receipt_errs = _validate_receipts(payload.receipts, location_id, clean_store)
    errors.extend(receipt_errs)

    # Ghi cả lô hoặc từ chối cả lô (422)
    if errors:
        rej_id = _record_rejected_batch(
            location_id,
            clean_store,
            batch_id,
            payload_sha,
            parsed_date,
            len(payload.sales),
            len(payload.inventory),
            errors,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "Lô dữ liệu bị từ chối do có dòng lỗi; không có dòng nào được ghi.",
                "ingest_batch_id": rej_id,
                "batch_id": batch_id,
                "status": "REJECTED",
                "errors": errors,
            },
        )

    # 7. Lô hợp lệ: ghi dữ liệu bán hàng + tồn kho (chỉ on_hand) + receipts + cập nhật store_connections
    sys_uid = _resolve_system_ingest_user_id()
    sales_written = 0
    inv_written = 0

    if not df_sales.empty:
        s_res = import_sales(df_sales, sys_uid)
        sales_written = s_res.rows_inserted + s_res.rows_updated

    if not df_inv.empty:
        i_res = import_inventory(df_inv, sys_uid, update_on_order=False)
        inv_written = i_res.rows_inserted + i_res.rows_updated

    receipts_applied = 0
    with get_db() as session:
        for op in receipt_ops:
            session.execute(
                text(
                    """
                    UPDATE inbound_shipments
                    SET qty_received = qty_received + %(qty)s,
                        status       = CASE WHEN qty_received + %(qty)s >= qty_ordered THEN 'RECEIVED' ELSE 'OPEN' END,
                        received_at  = CASE WHEN qty_received + %(qty)s >= qty_ordered THEN now() ELSE received_at END
                    WHERE id = %(sid)s
                    """
                ),
                {"qty": op["qty"], "sid": op["shipment_id"]},
            )
            session.execute(
                text(
                    """
                    UPDATE inventory_levels
                    SET on_order   = GREATEST(0, on_order - %(qty)s),
                        updated_at = now()
                    WHERE product_id = %(pid)s AND location_id = %(lid)s
                    """
                ),
                {"qty": op["qty"], "pid": op["product_id"], "lid": op["location_id"]},
            )
            receipts_applied += 1

        session.execute(
            text(
                """
                UPDATE store_connections
                SET last_push_at   = now(),
                    last_data_date = GREATEST(COALESCE(last_data_date, %(d)s::date), %(d)s::date)
                WHERE location_id = %(lid)s
                """
            ),
            {"d": parsed_date, "lid": location_id},
        )

        cur_res = session.execute(
            text(
                """
                INSERT INTO ingest_batches (
                    location_id, batch_id, payload_sha256, data_date,
                    sales_rows, inventory_rows, status, errors
                )
                VALUES (
                    %(lid)s, %(bid)s, %(sha)s, %(d)s,
                    %(sr)s, %(ir)s, 'ACCEPTED', NULL
                )
                RETURNING id
                """
            ),
            {
                "lid": location_id,
                "bid": batch_id,
                "sha": payload_sha,
                "d": parsed_date,
                "sr": sales_written,
                "ir": inv_written,
            },
        )
        ingest_batch_id = int(cur_res.fetchone()[0])

    _write_ingest_audit(
        "INGEST_BATCH_ACCEPTED",
        "ingest_batches",
        {
            "store_code": clean_store,
            "batch_id": batch_id,
            "data_date": parsed_date.isoformat() if parsed_date else None,
            "sales_rows": sales_written,
            "inventory_rows": inv_written,
            "receipts_applied": receipts_applied,
        },
        entity_id=ingest_batch_id,
    )

    pipeline_coordinator.enqueue(ingest_batch_id, max(1, sales_written + inv_written + receipts_applied))

    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={
            "status": "ACCEPTED",
            "ingest_batch_id": ingest_batch_id,
            "batch_id": batch_id,
            "store_code": clean_store,
            "date": parsed_date.isoformat() if parsed_date else None,
            "sales_rows": sales_written,
            "inventory_rows": inv_written,
            "receipts_applied": receipts_applied,
        },
    )


@router.get("/stores", summary="Danh sách trạng thái kết nối của các cửa hàng (ADMIN)")
def list_store_connections(
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    if not store_ingest_tables_ready():
        return _not_enabled_response()
    return {"enabled": True, "items": get_store_statuses()}


@router.post("/stores/{store_code}/key", summary="Tạo mới hoặc đổi khóa API của cửa hàng (chỉ trả khóa gốc 1 lần)")
def create_or_rotate_store_key(
    store_code: str,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    if not store_ingest_tables_ready():
        return _not_enabled_response()

    loc = _get_location_by_code(store_code)
    if not loc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy cửa hàng '{store_code}'.",
        )

    lid = int(loc["id"])
    clean_store = str(loc["code"])
    existing = execute_sql(
        "SELECT location_id FROM store_connections WHERE location_id = %(lid)s LIMIT 1",
        {"lid": lid},
    )
    raw_key = f"sk_{secrets.token_urlsafe(32)}"
    key_hash = _hash_store_key(raw_key)

    execute_sql(
        """
        INSERT INTO store_connections (location_id, api_key_hash, is_active, created_at, revoked_at)
        VALUES (%(lid)s, %(h)s, TRUE, now(), NULL)
        ON CONFLICT (location_id) DO UPDATE
        SET api_key_hash = EXCLUDED.api_key_hash,
            is_active    = TRUE,
            created_at   = now(),
            revoked_at   = NULL
        """,
        {"lid": lid, "h": key_hash},
    )

    action = "STORE_KEY_ROTATED" if existing else "STORE_KEY_CREATED"
    _write_ingest_audit(
        action,
        "store_connections",
        {"store_code": clean_store, "rotated": bool(existing)},
        actor_type="USER",
        actor_id=int(current_user["id"]),
        entity_id=lid,
    )

    return {
        "store_code": clean_store,
        "api_key": raw_key,
        "rotated": bool(existing),
        "note": "Khóa gốc chỉ hiển thị duy nhất lần này; hãy lưu lại an toàn.",
    }


@router.post("/stores/{store_code}/revoke", summary="Thu hồi khóa API của cửa hàng (ADMIN)")
def revoke_store_key(
    store_code: str,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    if not store_ingest_tables_ready():
        return _not_enabled_response()

    loc = _get_location_by_code(store_code)
    if not loc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy cửa hàng '{store_code}'.",
        )

    lid = int(loc["id"])
    clean_store = str(loc["code"])
    updated = execute_sql(
        """
        UPDATE store_connections
        SET is_active = FALSE, revoked_at = now()
        WHERE location_id = %(lid)s
        RETURNING location_id, revoked_at
        """,
        {"lid": lid},
    )
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Cửa hàng '{clean_store}' chưa có khóa kết nối.",
        )

    _write_ingest_audit(
        "STORE_KEY_REVOKED",
        "store_connections",
        {"store_code": clean_store},
        actor_type="USER",
        actor_id=int(current_user["id"]),
        entity_id=lid,
    )
    return {
        "store_code": clean_store,
        "status": "REVOKED",
        "revoked_at": updated[0]["revoked_at"].isoformat() if updated[0].get("revoked_at") else None,
    }


@router.get("/batches", summary="Nhật ký các lô dữ liệu cửa hàng đã gửi (ADMIN)")
def list_ingest_batches(
    store: Optional[str] = Query(None, description="Lọc theo mã cửa hàng"),
    limit: int = Query(50, ge=1, le=500),
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    if not store_ingest_tables_ready():
        return _not_enabled_response()

    rows = execute_sql(
        """
        SELECT b.id, b.location_id, l.code AS store_code, b.batch_id, b.payload_sha256,
               b.data_date, b.sales_rows, b.inventory_rows, b.status, b.errors, b.received_at
        FROM ingest_batches b
        JOIN locations l ON l.id = b.location_id
        WHERE (%(st)s::text IS NULL OR l.code = %(st)s)
        ORDER BY b.received_at DESC, b.id DESC
        LIMIT %(lim)s
        """,
        {"st": store.strip() if store else None, "lim": limit},
    )
    items = [
        {
            "id": int(r["id"]),
            "location_id": int(r["location_id"]),
            "store_code": r["store_code"],
            "batch_id": r["batch_id"],
            "payload_sha256": r["payload_sha256"],
            "data_date": str(r["data_date"]) if r.get("data_date") else None,
            "sales_rows": int(r["sales_rows"]),
            "inventory_rows": int(r["inventory_rows"]),
            "status": r["status"],
            "errors": r.get("errors"),
            "received_at": r["received_at"].isoformat() if r.get("received_at") else None,
        }
        for r in rows
    ]
    return {"enabled": True, "items": items}


@router.get("/pipeline-runs", summary="Nhật ký các lượt chạy của bộ điều phối tự động (ADMIN)")
def list_pipeline_runs(
    limit: int = Query(50, ge=1, le=500),
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    if not store_ingest_tables_ready():
        return _not_enabled_response()

    rows = execute_sql(
        """
        SELECT id, started_at, finished_at, trigger_batch_ids,
               forecast_decision, forecast_reason,
               forecast_run_id_before, forecast_run_id_after,
               business_date_before, business_date_after,
               alerts_opened, alerts_closed, step_timings, status, error
        FROM ingest_pipeline_runs
        ORDER BY started_at DESC, id DESC
        LIMIT %(lim)s
        """,
        {"lim": limit},
    )
    items = [
        {
            "id": int(r["id"]),
            "started_at": r["started_at"].isoformat() if r.get("started_at") else None,
            "finished_at": r["finished_at"].isoformat() if r.get("finished_at") else None,
            "trigger_batch_ids": [int(x) for x in (r.get("trigger_batch_ids") or [])],
            "forecast_decision": r.get("forecast_decision"),
            "forecast_reason": r.get("forecast_reason"),
            "forecast_run_id_before": int(r["forecast_run_id_before"]) if r.get("forecast_run_id_before") is not None else None,
            "forecast_run_id_after": int(r["forecast_run_id_after"]) if r.get("forecast_run_id_after") is not None else None,
            "business_date_before": str(r["business_date_before"]) if r.get("business_date_before") else None,
            "business_date_after": str(r["business_date_after"]) if r.get("business_date_after") else None,
            "alerts_opened": int(r.get("alerts_opened") or 0),
            "alerts_closed": int(r.get("alerts_closed") or 0),
            "step_timings": r.get("step_timings"),
            "status": r["status"],
            "error": r.get("error"),
        }
        for r in rows
    ]
    return {"enabled": True, "items": items}
