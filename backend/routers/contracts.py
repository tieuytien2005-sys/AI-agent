"""API quản lý hồ sơ hợp đồng, xem trước, nạp nền và tìm kiếm điều khoản (R3.1)."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import backend.core.config as config
from backend.core.business_date import resolve_business_date
from backend.core.contract_chunker import AMENDMENT_NO_TARGET_WARN
from backend.core.contract_ingest import (
    compute_validity_status,
    find_overlapping_contracts,
    ingest_contract,
    preview_contract_upload,
)
from backend.core.contract_parser import (
    ContractParseError,
    FileTooLargeError,
    ScannedDocumentError,
    UnsupportedFileTypeError,
    check_upload_limits,
)
from backend.core.contract_search import search_contract_clauses
from backend.core.contract_terms import (
    TERM_UNIT_MAP,
    extract_terms_for_contract,
    extract_terms_if_ready,
    normalize_unit,
)
from backend.core.database import execute_sql, get_db, text
from backend.core.security import get_current_user, require_role

logger = logging.getLogger("procurement_backend")
router = APIRouter(prefix="/api/contracts", tags=["Contracts"])


class ContractPatchRequest(BaseModel):
    contract_no: Optional[str] = None
    effective_from: Optional[str] = None
    effective_to: Optional[str] = None


class AmendmentTargetItem(BaseModel):
    target_clause_no: str = Field(..., min_length=1)
    amendment_chunk_id: int = Field(..., gt=0)


class AmendmentTargetsRequest(BaseModel):
    targets: List[AmendmentTargetItem]


class ContractTermPatchRequest(BaseModel):
    value_num: Optional[float] = Field(None, gt=0)
    unit: Optional[str] = None
    note: Optional[str] = None


class ContractTermRejectRequest(BaseModel):
    note: Optional[str] = None


def _normalize_doc_type(raw: str) -> str:
    val = (raw or "CONTRACT").strip().upper()
    if val in ("CONTRACT", "FRAMEWORK"):
        return "CONTRACT"
    if val == "AMENDMENT":
        return "AMENDMENT"
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="doc_type phải là 'CONTRACT' hoặc 'AMENDMENT'.",
    )


def _parse_date_field(raw: Optional[str], field_name: str, required: bool = False) -> Optional[dt.date]:
    if raw is None or str(raw).strip() == "":
        if required:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Thiếu trường ngày bắt buộc: {field_name}",
            )
        return None
    try:
        return dt.date.fromisoformat(str(raw).strip()[:10])
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Định dạng ngày không hợp lệ cho {field_name} (cần YYYY-MM-DD).",
        )


def _get_supplier_or_404(supplier_id: int) -> Dict[str, Any]:
    rows = execute_sql(
        "SELECT id, code, name, category FROM suppliers WHERE id = %(sid)s",
        {"sid": supplier_id},
    )
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy nhà cung cấp id={supplier_id}.",
        )
    return rows[0]


def _write_audit(
    user_id: int,
    action: str,
    entity_id: int,
    before_data: Optional[Dict[str, Any]] = None,
    after_data: Optional[Dict[str, Any]] = None,
    entity: str = "contracts",
) -> None:
    execute_sql(
        """INSERT INTO audit_logs
             (actor_type, actor_id, action, entity, entity_id, before_data, after_data)
           VALUES ('USER', %(uid)s, %(action)s, %(entity)s, %(eid)s,
                   %(before)s::jsonb, %(after)s::jsonb)""",
        {
            "uid": user_id,
            "action": action,
            "entity": entity,
            "eid": entity_id,
            "before": json.dumps(before_data, ensure_ascii=False, default=str) if before_data is not None else None,
            "after": json.dumps(after_data, ensure_ascii=False, default=str) if after_data is not None else None,
        },
    )


def _serialize_term_row(r: Dict[str, Any]) -> Dict[str, Any]:
    val = float(r["value_num"])
    return {
        "id": int(r["id"]),
        "contract_id": int(r["contract_id"]),
        "term_type": r["term_type"],
        "sku_code": r["sku_code"],
        "store_code": r["store_code"],
        "min_qty": int(r["min_qty"]) if r["min_qty"] is not None else None,
        "value_num": int(val) if val.is_integer() else val,
        "unit": r["unit"],
        "clause_no": r["clause_no"],
        "source_chunk_id": int(r["source_chunk_id"]) if r["source_chunk_id"] is not None else None,
        "source_quote": r["source_quote"],
        "extracted_by": r["extracted_by"],
        "status": r["status"],
        "confirmed_by": int(r["confirmed_by"]) if r["confirmed_by"] is not None else None,
        "confirmed_by_name": r.get("confirmed_by_name"),
        "confirmed_at": r["confirmed_at"].isoformat() if r.get("confirmed_at") else None,
        "note": r["note"],
        "created_at": r["created_at"].isoformat() if r.get("created_at") else None,
        "updated_at": r["updated_at"].isoformat() if r.get("updated_at") else None,
    }


@router.post("/preview", summary="Xem trước cách chia đoạn hợp đồng trước khi lưu (ADMIN)")
async def preview_contract(
    file: UploadFile = File(...),
    supplier_id: int = Form(...),
    contract_no: str = Form(...),
    doc_type: str = Form("CONTRACT"),
    parent_contract_no: Optional[str] = Form(None),
    effective_from: str = Form(...),
    effective_to: Optional[str] = Form(None),
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    sup = _get_supplier_or_404(supplier_id)
    norm_type = _normalize_doc_type(doc_type)
    eff_from = _parse_date_field(effective_from, "effective_from", required=True)
    eff_to = _parse_date_field(effective_to, "effective_to", required=False)
    if eff_to is not None and eff_to < eff_from:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="effective_to không được nhỏ hơn effective_from.",
        )

    raw_bytes = await file.read()
    try:
        return preview_contract_upload(
            data=raw_bytes,
            filename=file.filename or "",
            supplier_id=supplier_id,
            supplier_name=sup["name"],
            contract_no=contract_no.strip(),
            doc_type=norm_type,
            effective_from=eff_from,
            effective_to=eff_to,
        )
    except FileTooLargeError as exc:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=str(exc))
    except (UnsupportedFileTypeError, ScannedDocumentError, ContractParseError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.get("/search", summary="Tìm kiếm điều khoản hợp đồng (hybrid vector + FTS + RRF)")
def search_contracts_api(
    q: Optional[str] = Query(None, description="Câu hỏi / truy vấn cần tìm"),
    query: Optional[str] = Query(None, description="Alias cho tham số q"),
    supplier: Optional[str] = Query(None, description="ID, mã hoặc tên nhà cung cấp"),
    as_of: Optional[str] = Query(None, description="Ngày hiệu lực YYYY-MM-DD (mặc định ngày nghiệp vụ)"),
    top_k: Optional[int] = Query(None, ge=1, le=20),
    include_inactive: bool = Query(False),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    text_query = (q if q is not None else query) or ""
    if not text_query.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Thiếu tham số tìm kiếm q.",
        )
    if as_of:
        _parse_date_field(as_of, "as_of", required=False)
    return search_contract_clauses(
        query=text_query,
        supplier=supplier,
        as_of=as_of,
        top_k=top_k,
        include_inactive=include_inactive,
    )


@router.post("", status_code=status.HTTP_202_ACCEPTED, summary="Tải lên hợp đồng hoặc phụ lục (ADMIN)")
async def upload_contract(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    supplier_id: int = Form(...),
    contract_no: str = Form(...),
    doc_type: str = Form("CONTRACT"),
    parent_contract_no: Optional[str] = Form(None),
    effective_from: str = Form(...),
    effective_to: Optional[str] = Form(None),
    replace_contract_id: Optional[int] = Form(None),
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    _get_supplier_or_404(supplier_id)
    norm_type = _normalize_doc_type(doc_type)
    c_no = contract_no.strip()
    if not c_no:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Thiếu số hợp đồng.")

    eff_from = _parse_date_field(effective_from, "effective_from", required=True)
    eff_to = _parse_date_field(effective_to, "effective_to", required=False)
    if eff_to is not None and eff_to < eff_from:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="effective_to không được nhỏ hơn effective_from.",
        )

    raw_bytes = await file.read()
    try:
        file_type, page_count = check_upload_limits(raw_bytes, file.filename or "")
    except FileTooLargeError as exc:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=str(exc))
    except (UnsupportedFileTypeError, ContractParseError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()

    # Kiểm tra trùng sha256 chỉ trên hợp đồng CHƯA xóa mềm (R3.4)
    dup_sha = execute_sql(
        "SELECT id, contract_no FROM contracts WHERE file_sha256 = %(sha)s AND archived_at IS NULL",
        {"sha": sha256_hex},
    )
    if dup_sha:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "File hợp đồng đã tồn tại trong hệ thống (trùng sha256).",
                "existing_contract_id": int(dup_sha[0]["id"]),
                "existing_contract_no": dup_sha[0]["contract_no"],
            },
        )

    dup_no = execute_sql(
        "SELECT id FROM contracts WHERE contract_no = %(no)s AND archived_at IS NULL",
        {"no": c_no},
    )
    if dup_no:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Số hợp đồng '{c_no}' đã tồn tại.",
        )

    parent_contract_id: Optional[int] = None
    if norm_type == "AMENDMENT":
        if not parent_contract_no or not parent_contract_no.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Phụ lục (AMENDMENT) bắt buộc phải có parent_contract_no.",
            )
        parents = execute_sql(
            """SELECT id, supplier_id, effective_from, effective_to
               FROM contracts
               WHERE contract_no = %(pno)s
                 AND doc_type = 'CONTRACT'
                 AND archived_at IS NULL""",
            {"pno": parent_contract_no.strip()},
        )
        if not parents:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy hợp đồng gốc '{parent_contract_no.strip()}'.",
            )
        parent_contract_id = int(parents[0]["id"])
        if int(parents[0]["supplier_id"]) != supplier_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Nhà cung cấp của phụ lục không khớp với hợp đồng gốc.",
            )
    else:
        # Kiểm tra chồng thời gian hiệu lực với hợp đồng gốc đang dùng của cùng NCC (R3.4)
        overlaps = find_overlapping_contracts(supplier_id, eff_from, eff_to)
        if overlaps:
            if replace_contract_id is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "message": "Thời gian hiệu lực bị chồng lên hợp đồng đang dùng của cùng nhà cung cấp.",
                        "overlapping_contracts": overlaps,
                    },
                )
            target_old = next((o for o in overlaps if o["id"] == replace_contract_id), None)
            if target_old is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "message": f"replace_contract_id={replace_contract_id} không khớp hợp đồng bị chồng.",
                        "overlapping_contracts": overlaps,
                    },
                )
            other_overlaps = [o for o in overlaps if o["id"] != replace_contract_id]
            if other_overlaps:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "message": "Vẫn còn hợp đồng khác bị chồng thời gian hiệu lực.",
                        "overlapping_contracts": other_overlaps,
                    },
                )
            old_from = dt.date.fromisoformat(target_old["effective_from"])
            new_old_to = eff_from - dt.timedelta(days=1)
            if new_old_to < old_from:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Ngày hiệu lực hợp đồng mới phải lớn hơn ngày bắt đầu của hợp đồng bị thay thế.",
                )
            old_before = dict(target_old)
            execute_sql(
                "UPDATE contracts SET effective_to = %(new_to)s WHERE id = %(oid)s",
                {"new_to": new_old_to, "oid": replace_contract_id},
            )
            _write_audit(
                current_user["id"],
                "REPLACE_CONTRACT_TRUNCATE",
                replace_contract_id,
                before_data=old_before,
                after_data={"effective_to": new_old_to.isoformat(), "replaced_by": c_no},
            )
            logger.info(
                "Đã rút ngắn hợp đồng cũ id=%s (%s): effective_to %s -> %s do thay bằng %s",
                replace_contract_id,
                target_old["contract_no"],
                target_old["effective_to"],
                new_old_to.isoformat(),
                c_no,
            )

    # Lưu file gốc vào thư mục lưu trữ (không lưu nội dung file vào DB)
    storage_dir = config.get_contract_storage_dir()
    storage_dir.mkdir(parents=True, exist_ok=True)
    ext = "pdf" if file_type == "PDF" else "docx"
    saved_path = storage_dir / f"{sha256_hex}.{ext}"
    saved_path.write_bytes(raw_bytes)

    inserted = execute_sql(
        """INSERT INTO contracts
             (supplier_id, contract_no, doc_type, parent_contract_id,
              effective_from, effective_to, file_path, file_sha256, file_type,
              page_count, ingest_status, uploaded_by)
           VALUES
             (%(sid)s, %(cno)s, %(dtype)s, %(pid)s,
              %(efrom)s, %(eto)s, %(fpath)s, %(sha)s, %(ftype)s,
              %(pages)s, 'PENDING', %(uid)s)
           RETURNING id, contract_no, doc_type, ingest_status, created_at""",
        {
            "sid": supplier_id,
            "cno": c_no,
            "dtype": norm_type,
            "pid": parent_contract_id,
            "efrom": eff_from,
            "eto": eff_to,
            "fpath": str(saved_path),
            "sha": sha256_hex,
            "ftype": file_type,
            "pages": page_count,
            "uid": current_user["id"],
        },
    )[0]

    contract_id = int(inserted["id"])
    background_tasks.add_task(ingest_contract, contract_id)
    background_tasks.add_task(extract_terms_if_ready, contract_id)

    return {
        "id": contract_id,
        "contract_no": inserted["contract_no"],
        "doc_type": inserted["doc_type"],
        "ingest_status": inserted["ingest_status"],
        "file_sha256": sha256_hex,
        "file_type": file_type,
    }


@router.get("", summary="Danh sách hợp đồng kèm trạng thái hiệu lực và các phụ lục con")
def list_contracts(
    supplier_id: Optional[int] = Query(None),
    include_archived: bool = Query(False),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    biz_date = resolve_business_date()
    rows = execute_sql(
        """SELECT c.id, c.supplier_id, s.code AS supplier_code, s.name AS supplier_name,
                  c.contract_no, c.doc_type, c.parent_contract_id,
                  c.effective_from, c.effective_to, c.file_type, c.page_count,
                  c.ingest_status, c.ingest_error, c.ingest_ms, c.chunk_count,
                  c.structure_mode, c.ingest_warnings, c.created_at, c.archived_at,
                  p.effective_from AS parent_effective_from,
                  p.effective_to AS parent_effective_to,
                  COALESCE(ct.terms_pending, 0) AS terms_pending,
                  COALESCE(ct.terms_confirmed, 0) AS terms_confirmed
           FROM contracts c
           JOIN suppliers s ON s.id = c.supplier_id
           LEFT JOIN contracts p ON p.id = c.parent_contract_id
           LEFT JOIN (
               SELECT contract_id,
                      COUNT(*) FILTER (WHERE status = 'PENDING') AS terms_pending,
                      COUNT(*) FILTER (WHERE status = 'CONFIRMED') AS terms_confirmed
               FROM contract_terms
               GROUP BY contract_id
           ) ct ON ct.contract_id = c.id
           WHERE (%(sid)s::bigint IS NULL OR c.supplier_id = %(sid)s)
             AND (%(inc_arch)s::boolean IS TRUE OR c.archived_at IS NULL)
           ORDER BY c.supplier_id ASC, c.doc_type ASC, c.effective_from DESC, c.id ASC""",
        {"sid": supplier_id, "inc_arch": include_archived},
    )

    amendments_by_parent: Dict[int, List[Dict[str, Any]]] = {}
    items: List[Dict[str, Any]] = []

    for r in rows:
        st_code, st_label = compute_validity_status(
            r["effective_from"],
            r["effective_to"],
            biz_date,
            doc_type=r["doc_type"],
            parent_effective_from=r["parent_effective_from"],
            parent_effective_to=r["parent_effective_to"],
        )
        obj = {
            "id": int(r["id"]),
            "supplier_id": int(r["supplier_id"]),
            "supplier_code": r["supplier_code"],
            "supplier_name": r["supplier_name"],
            "contract_no": r["contract_no"],
            "doc_type": r["doc_type"],
            "parent_contract_id": int(r["parent_contract_id"]) if r["parent_contract_id"] else None,
            "effective_from": r["effective_from"].isoformat() if r["effective_from"] else None,
            "effective_to": r["effective_to"].isoformat() if r["effective_to"] else None,
            "status_code": st_code,
            "status_at_business_date": st_label,
            "file_type": r["file_type"],
            "page_count": r["page_count"],
            "ingest_status": r["ingest_status"],
            "ingest_error": r["ingest_error"],
            "ingest_ms": r["ingest_ms"],
            "chunk_count": r["chunk_count"],
            "structure_mode": r["structure_mode"],
            "ingest_warnings": r["ingest_warnings"] or [],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "archived_at": r["archived_at"].isoformat() if r["archived_at"] else None,
            "terms_pending": int(r.get("terms_pending") or 0),
            "terms_confirmed": int(r.get("terms_confirmed") or 0),
        }
        if r["doc_type"] == "AMENDMENT" and r["parent_contract_id"]:
            amendments_by_parent.setdefault(int(r["parent_contract_id"]), []).append(obj)
        items.append(obj)

    for it in items:
        if it["doc_type"] == "CONTRACT":
            it["amendments"] = amendments_by_parent.get(it["id"], [])

    return {
        "business_date": biz_date.isoformat(),
        "items": items,
    }


@router.patch("/terms/{term_id}", summary="Sửa giá trị/đơn vị/ghi chú điều khoản (ADMIN, MANAGER)")
def patch_contract_term(
    term_id: int,
    body: ContractTermPatchRequest,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN", "MANAGER")),
):
    rows = execute_sql(
        """SELECT ct.*, u.full_name AS confirmed_by_name
           FROM contract_terms ct
           LEFT JOIN users u ON u.id = ct.confirmed_by
           WHERE ct.id = %(tid)s""",
        {"tid": term_id},
    )
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy điều khoản id={term_id}.")
    old = rows[0]

    fields_set = body.model_fields_set
    new_val = body.value_num if ("value_num" in fields_set and body.value_num is not None) else float(old["value_num"])
    new_unit = normalize_unit(body.unit) if ("unit" in fields_set and body.unit is not None) else old["unit"]
    allowed_units = TERM_UNIT_MAP.get(old["term_type"], ())
    if new_unit not in allowed_units:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Đơn vị '{new_unit}' không hợp lệ cho loại điều khoản {old['term_type']} (cần {', '.join(allowed_units)}).",
        )
    new_note = body.note if "note" in fields_set else old["note"]

    with get_db() as db:
        # Nếu đang sửa một bản CONFIRMED về PENDING mà đã có sẵn bản PENDING cùng khóa, loại bản PENDING cũ để tránh trùng chỉ mục
        if old["status"] != "PENDING":
            db.execute(
                text(
                    """UPDATE contract_terms
                       SET status = 'REJECTED', updated_at = now()
                       WHERE contract_id = %(cid)s
                         AND term_type = %(tt)s
                         AND COALESCE(sku_code, '') = COALESCE(%(sku)s, '')
                         AND COALESCE(store_code, '') = COALESCE(%(store)s, '')
                         AND COALESCE(min_qty, 0) = COALESCE(%(mq)s, 0)
                         AND status = 'PENDING'
                         AND id <> %(tid)s"""
                ),
                {
                    "cid": old["contract_id"],
                    "tt": old["term_type"],
                    "sku": old["sku_code"],
                    "store": old["store_code"],
                    "mq": old["min_qty"],
                    "tid": term_id,
                },
            )
        updated = db.execute(
            text(
                """UPDATE contract_terms
                   SET value_num = %(v)s,
                       unit = %(u)s,
                       note = %(note)s,
                       extracted_by = 'MANUAL',
                       status = 'PENDING',
                       confirmed_by = NULL,
                       confirmed_at = NULL,
                       updated_at = now()
                   WHERE id = %(tid)s
                   RETURNING *"""
            ),
            {"v": new_val, "u": new_unit, "note": new_note, "tid": term_id},
        ).cursor.fetchone()

    before_data = {
        "value_num": float(old["value_num"]),
        "unit": old["unit"],
        "note": old["note"],
        "extracted_by": old["extracted_by"],
        "status": old["status"],
    }
    after_data = {
        "value_num": float(updated["value_num"]),
        "unit": updated["unit"],
        "note": updated["note"],
        "extracted_by": updated["extracted_by"],
        "status": updated["status"],
    }
    _write_audit(
        current_user["id"],
        "UPDATE_CONTRACT_TERM",
        term_id,
        before_data=before_data,
        after_data=after_data,
        entity="contract_terms",
    )
    return _serialize_term_row(dict(updated))


@router.post("/terms/{term_id}/confirm", summary="Xác nhận điều khoản đã rút (ADMIN, MANAGER)")
def confirm_contract_term(
    term_id: int,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN", "MANAGER")),
):
    rows = execute_sql("SELECT * FROM contract_terms WHERE id = %(tid)s", {"tid": term_id})
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy điều khoản id={term_id}.")
    old = rows[0]

    with get_db() as db:
        # Nếu đã có bản CONFIRMED cũ cùng khóa, chuyển bản cũ sang REJECTED trước khi xác nhận bản mới
        db.execute(
            text(
                """UPDATE contract_terms
                   SET status = 'REJECTED', updated_at = now()
                   WHERE contract_id = %(cid)s
                     AND term_type = %(tt)s
                     AND COALESCE(sku_code, '') = COALESCE(%(sku)s, '')
                     AND COALESCE(store_code, '') = COALESCE(%(store)s, '')
                     AND COALESCE(min_qty, 0) = COALESCE(%(mq)s, 0)
                     AND status = 'CONFIRMED'
                     AND id <> %(tid)s"""
            ),
            {
                "cid": old["contract_id"],
                "tt": old["term_type"],
                "sku": old["sku_code"],
                "store": old["store_code"],
                "mq": old["min_qty"],
                "tid": term_id,
            },
        )
        updated = db.execute(
            text(
                """UPDATE contract_terms
                   SET status = 'CONFIRMED',
                       confirmed_by = %(uid)s,
                       confirmed_at = now(),
                       updated_at = now()
                   WHERE id = %(tid)s
                   RETURNING *"""
            ),
            {"uid": current_user["id"], "tid": term_id},
        ).cursor.fetchone()

    _write_audit(
        current_user["id"],
        "CONFIRM_CONTRACT_TERM",
        term_id,
        before_data={"status": old["status"], "value_num": float(old["value_num"]), "unit": old["unit"]},
        after_data={"status": "CONFIRMED", "value_num": float(updated["value_num"]), "unit": updated["unit"]},
        entity="contract_terms",
    )
    out = dict(updated)
    out["confirmed_by_name"] = current_user.get("full_name")
    return _serialize_term_row(out)


@router.post("/terms/{term_id}/reject", summary="Từ chối điều khoản đã rút (ADMIN, MANAGER)")
def reject_contract_term(
    term_id: int,
    body: Optional[ContractTermRejectRequest] = Body(default=None),
    current_user: Dict[str, Any] = Depends(require_role("ADMIN", "MANAGER")),
):
    rows = execute_sql("SELECT * FROM contract_terms WHERE id = %(tid)s", {"tid": term_id})
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy điều khoản id={term_id}.")
    old = rows[0]
    new_note = body.note if (body is not None and body.note is not None) else old["note"]

    updated = execute_sql(
        """UPDATE contract_terms
           SET status = 'REJECTED',
               confirmed_by = %(uid)s,
               confirmed_at = now(),
               note = %(note)s,
               updated_at = now()
           WHERE id = %(tid)s
           RETURNING *""",
        {"uid": current_user["id"], "note": new_note, "tid": term_id},
    )[0]

    _write_audit(
        current_user["id"],
        "REJECT_CONTRACT_TERM",
        term_id,
        before_data={"status": old["status"], "note": old["note"]},
        after_data={"status": "REJECTED", "note": updated["note"]},
        entity="contract_terms",
    )
    out = dict(updated)
    out["confirmed_by_name"] = current_user.get("full_name")
    return _serialize_term_row(out)


@router.get("/{id}/terms", summary="Danh sách điều khoản đã rút của hợp đồng hoặc phụ lục")
def list_contract_terms(
    id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    c_rows = execute_sql(
        """SELECT c.id, c.contract_no, c.doc_type, c.parent_contract_id,
                  c.effective_from, c.effective_to,
                  p.contract_no AS parent_contract_no
           FROM contracts c
           LEFT JOIN contracts p ON p.id = c.parent_contract_id
           WHERE c.id = %(id)s""",
        {"id": id},
    )
    if not c_rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy hợp đồng id={id}.")
    c = c_rows[0]

    rows = execute_sql(
        """SELECT ct.*, u.full_name AS confirmed_by_name
           FROM contract_terms ct
           LEFT JOIN users u ON u.id = ct.confirmed_by
           WHERE ct.contract_id = %(id)s
           ORDER BY CASE WHEN ct.term_type = 'PRICE_CEILING' THEN 1 ELSE 0 END,
                    ct.clause_no ASC NULLS LAST,
                    ct.term_type ASC,
                    ct.sku_code ASC NULLS LAST,
                    ct.store_code ASC NULLS LAST,
                    ct.min_qty ASC NULLS LAST,
                    ct.id ASC""",
        {"id": id},
    )
    items = [_serialize_term_row(r) for r in rows]
    return {
        "contract_id": int(c["id"]),
        "contract_no": c["contract_no"],
        "doc_type": c["doc_type"],
        "parent_contract_id": int(c["parent_contract_id"]) if c["parent_contract_id"] else None,
        "parent_contract_no": c["parent_contract_no"],
        "effective_from": c["effective_from"].isoformat() if c["effective_from"] else None,
        "pending_count": sum(1 for it in items if it["status"] == "PENDING"),
        "confirmed_count": sum(1 for it in items if it["status"] == "CONFIRMED"),
        "rejected_count": sum(1 for it in items if it["status"] == "REJECTED"),
        "items": items,
    }


@router.post("/{id}/terms/confirm-all", summary="Xác nhận tất cả điều khoản PENDING của hợp đồng (ADMIN, MANAGER)")
def confirm_all_contract_terms(
    id: int,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN", "MANAGER")),
):
    c_rows = execute_sql("SELECT id, contract_no FROM contracts WHERE id = %(id)s", {"id": id})
    if not c_rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy hợp đồng id={id}.")

    pending_rows = execute_sql(
        """SELECT * FROM contract_terms
           WHERE contract_id = %(id)s AND status = 'PENDING'
           ORDER BY id ASC""",
        {"id": id},
    )
    if not pending_rows:
        return {"contract_id": id, "confirmed_count": 0, "confirmed_ids": []}

    confirmed_ids: List[int] = []
    with get_db() as db:
        for pr in pending_rows:
            tid = int(pr["id"])
            db.execute(
                text(
                    """UPDATE contract_terms
                       SET status = 'REJECTED', updated_at = now()
                       WHERE contract_id = %(cid)s
                         AND term_type = %(tt)s
                         AND COALESCE(sku_code, '') = COALESCE(%(sku)s, '')
                         AND COALESCE(store_code, '') = COALESCE(%(store)s, '')
                         AND COALESCE(min_qty, 0) = COALESCE(%(mq)s, 0)
                         AND status = 'CONFIRMED'
                         AND id <> %(tid)s"""
                ),
                {
                    "cid": id,
                    "tt": pr["term_type"],
                    "sku": pr["sku_code"],
                    "store": pr["store_code"],
                    "mq": pr["min_qty"],
                    "tid": tid,
                },
            )
            db.execute(
                text(
                    """UPDATE contract_terms
                       SET status = 'CONFIRMED',
                           confirmed_by = %(uid)s,
                           confirmed_at = now(),
                           updated_at = now()
                       WHERE id = %(tid)s"""
                ),
                {"uid": current_user["id"], "tid": tid},
            )
            db.execute(
                text(
                    """INSERT INTO audit_logs
                         (actor_type, actor_id, action, entity, entity_id, before_data, after_data)
                       VALUES ('USER', %(uid)s, 'CONFIRM_CONTRACT_TERM', 'contract_terms', %(eid)s,
                               %(before)s::jsonb, %(after)s::jsonb)"""
                ),
                {
                    "uid": current_user["id"],
                    "eid": tid,
                    "before": json.dumps(
                        {"status": "PENDING", "value_num": float(pr["value_num"]), "unit": pr["unit"]},
                        ensure_ascii=False,
                    ),
                    "after": json.dumps(
                        {"status": "CONFIRMED", "value_num": float(pr["value_num"]), "unit": pr["unit"], "via": "confirm-all"},
                        ensure_ascii=False,
                    ),
                },
            )
            confirmed_ids.append(tid)

    return {"contract_id": id, "confirmed_count": len(confirmed_ids), "confirmed_ids": confirmed_ids}


@router.post("/{id}/extract-terms", status_code=status.HTTP_202_ACCEPTED, summary="Rút lại điều khoản cho hợp đồng (ADMIN)")
def trigger_extract_terms(
    id: int,
    background_tasks: BackgroundTasks,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    rows = execute_sql(
        "SELECT id, contract_no, ingest_status, archived_at FROM contracts WHERE id = %(id)s",
        {"id": id},
    )
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy hợp đồng id={id}.")
    if rows[0]["archived_at"] is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Không thể rút điều khoản hợp đồng đã xóa mềm.")
    if rows[0]["ingest_status"] != "READY":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Hợp đồng chưa nạp xong (chưa ở trạng thái READY).")

    background_tasks.add_task(extract_terms_for_contract, id)
    return {"id": id, "contract_no": rows[0]["contract_no"], "status": "ACCEPTED"}


@router.get("/{id}", summary="Chi tiết hợp đồng, danh sách đoạn và khoản bị phụ lục thay")
def get_contract_detail(
    id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    biz_date = resolve_business_date()
    rows = execute_sql(
        """SELECT c.*, s.code AS supplier_code, s.name AS supplier_name,
                  p.contract_no AS parent_contract_no,
                  p.effective_from AS parent_effective_from,
                  p.effective_to AS parent_effective_to
           FROM contracts c
           JOIN suppliers s ON s.id = c.supplier_id
           LEFT JOIN contracts p ON p.id = c.parent_contract_id
           WHERE c.id = %(id)s""",
        {"id": id},
    )
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy hợp đồng id={id}.")

    r = rows[0]
    st_code, st_label = compute_validity_status(
        r["effective_from"],
        r["effective_to"],
        biz_date,
        doc_type=r["doc_type"],
        parent_effective_from=r["parent_effective_from"],
        parent_effective_to=r["parent_effective_to"],
    )

    chunks = execute_sql(
        """SELECT id, ord, clause_ref, article_no, clause_no, heading, page_start, page_end, text
           FROM contract_chunks
           WHERE contract_id = %(id)s
           ORDER BY ord ASC""",
        {"id": id},
    )

    superseded_rows = execute_sql(
        """SELECT t.target_clause_no, t.amendment_contract_id, t.amendment_chunk_id, t.source,
                  ac.contract_no AS amendment_contract_no,
                  ac.effective_from AS amendment_effective_from,
                  COALESCE(ac.effective_to, %(pe_to)s::date) AS amendment_effective_to
           FROM contract_amendment_targets t
           JOIN contracts ac ON ac.id = t.amendment_contract_id
           WHERE t.target_contract_id = %(id)s
             AND ac.archived_at IS NULL
           ORDER BY ac.effective_from DESC, t.id ASC""",
        {"id": id, "pe_to": r["effective_to"]},
    )
    superseded_clauses = []
    for sr in superseded_rows:
        am_code, am_label = compute_validity_status(
            sr["amendment_effective_from"],
            sr["amendment_effective_to"],
            biz_date,
            doc_type="AMENDMENT",
            parent_effective_from=r["effective_from"],
            parent_effective_to=r["effective_to"],
        )
        superseded_clauses.append(
            {
                "target_clause_no": sr["target_clause_no"],
                "amendment_contract_id": int(sr["amendment_contract_id"]),
                "amendment_contract_no": sr["amendment_contract_no"],
                "amendment_chunk_id": int(sr["amendment_chunk_id"]),
                "effective_from": sr["amendment_effective_from"].isoformat(),
                "status_code": am_code,
                "status_at_business_date": am_label,
                "source": sr["source"],
            }
        )

    amendment_targets = []
    if r["doc_type"] == "AMENDMENT":
        t_rows = execute_sql(
            """SELECT id, amendment_chunk_id, target_contract_id, target_clause_no, source
               FROM contract_amendment_targets
               WHERE amendment_contract_id = %(id)s
               ORDER BY id ASC""",
            {"id": id},
        )
        amendment_targets = [
            {
                "id": int(tr["id"]),
                "amendment_chunk_id": int(tr["amendment_chunk_id"]),
                "target_contract_id": int(tr["target_contract_id"]),
                "target_clause_no": tr["target_clause_no"],
                "source": tr["source"],
            }
            for tr in t_rows
        ]

    return {
        "id": int(r["id"]),
        "supplier_id": int(r["supplier_id"]),
        "supplier_code": r["supplier_code"],
        "supplier_name": r["supplier_name"],
        "contract_no": r["contract_no"],
        "doc_type": r["doc_type"],
        "parent_contract_id": int(r["parent_contract_id"]) if r["parent_contract_id"] else None,
        "parent_contract_no": r["parent_contract_no"],
        "effective_from": r["effective_from"].isoformat() if r["effective_from"] else None,
        "effective_to": r["effective_to"].isoformat() if r["effective_to"] else None,
        "status_code": st_code,
        "status_at_business_date": st_label,
        "file_type": r["file_type"],
        "file_sha256": r["file_sha256"],
        "page_count": r["page_count"],
        "ingest_status": r["ingest_status"],
        "ingest_error": r["ingest_error"],
        "ingest_ms": r["ingest_ms"],
        "chunk_count": r["chunk_count"],
        "structure_mode": r["structure_mode"],
        "ingest_warnings": r["ingest_warnings"] or [],
        "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        "archived_at": r["archived_at"].isoformat() if r["archived_at"] else None,
        "chunks": [
            {
                "id": int(ch["id"]),
                "ord": int(ch["ord"]),
                "clause_ref": ch["clause_ref"],
                "article_no": ch["article_no"],
                "clause_no": ch["clause_no"],
                "heading": ch["heading"],
                "page_start": ch["page_start"],
                "page_end": ch["page_end"],
                "text": ch["text"],
            }
            for ch in chunks
        ],
        "superseded_clauses": superseded_clauses,
        "amendment_targets": amendment_targets,
    }


@router.get("/{id}/file", summary="Tải file hợp đồng gốc")
def download_contract_file(
    id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    rows = execute_sql(
        "SELECT contract_no, file_path, file_type FROM contracts WHERE id = %(id)s",
        {"id": id},
    )
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy hợp đồng id={id}.")

    fpath = Path(rows[0]["file_path"])
    if not fpath.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy file gốc trên ổ đĩa.")

    media_type = (
        "application/pdf"
        if rows[0]["file_type"] == "PDF"
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    safe_name = rows[0]["contract_no"].replace("/", "_").replace("Đ", "D").replace("đ", "d")
    ext = "pdf" if rows[0]["file_type"] == "PDF" else "docx"
    return FileResponse(path=str(fpath), media_type=media_type, filename=f"{safe_name}.{ext}")


@router.post("/{id}/reingest", status_code=status.HTTP_202_ACCEPTED, summary="Chia đoạn và nhúng lại hợp đồng (ADMIN)")
def reingest_contract(
    id: int,
    background_tasks: BackgroundTasks,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    rows = execute_sql(
        "SELECT id, contract_no, archived_at FROM contracts WHERE id = %(id)s",
        {"id": id},
    )
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy hợp đồng id={id}.")
    if rows[0]["archived_at"] is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Không thể nạp lại hợp đồng đã xóa mềm.")

    execute_sql(
        "UPDATE contracts SET ingest_status = 'PENDING', ingest_error = NULL WHERE id = %(id)s",
        {"id": id},
    )
    background_tasks.add_task(ingest_contract, id)
    background_tasks.add_task(extract_terms_if_ready, id)
    return {"id": id, "contract_no": rows[0]["contract_no"], "ingest_status": "PENDING"}


@router.patch("/{id}", summary="Cập nhật số hợp đồng và thời gian hiệu lực (ADMIN)")
def patch_contract(
    id: int,
    body: ContractPatchRequest,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    rows = execute_sql(
        "SELECT id, contract_no, effective_from, effective_to, archived_at FROM contracts WHERE id = %(id)s",
        {"id": id},
    )
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy hợp đồng id={id}.")

    old = rows[0]
    fields_set = body.model_fields_set
    new_no = body.contract_no.strip() if "contract_no" in fields_set and body.contract_no else old["contract_no"]
    new_from = (
        _parse_date_field(body.effective_from, "effective_from", required=True)
        if "effective_from" in fields_set
        else old["effective_from"]
    )
    new_to = (
        _parse_date_field(body.effective_to, "effective_to", required=False)
        if "effective_to" in fields_set
        else old["effective_to"]
    )

    if new_to is not None and new_to < new_from:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="effective_to không được nhỏ hơn effective_from.",
        )

    if new_no != old["contract_no"]:
        dup = execute_sql(
            "SELECT id FROM contracts WHERE contract_no = %(no)s AND archived_at IS NULL AND id <> %(id)s",
            {"no": new_no, "id": id},
        )
        if dup:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Số hợp đồng '{new_no}' đã tồn tại.")

    before_data = {
        "contract_no": old["contract_no"],
        "effective_from": old["effective_from"].isoformat() if old["effective_from"] else None,
        "effective_to": old["effective_to"].isoformat() if old["effective_to"] else None,
    }
    after_data = {
        "contract_no": new_no,
        "effective_from": new_from.isoformat() if new_from else None,
        "effective_to": new_to.isoformat() if new_to else None,
    }

    execute_sql(
        """UPDATE contracts
           SET contract_no = %(no)s, effective_from = %(efrom)s, effective_to = %(eto)s
           WHERE id = %(id)s""",
        {"no": new_no, "efrom": new_from, "eto": new_to, "id": id},
    )
    _write_audit(current_user["id"], "UPDATE_CONTRACT", id, before_data=before_data, after_data=after_data)
    logger.info("Đã cập nhật hợp đồng id=%s: before=%s -> after=%s", id, before_data, after_data)
    return {"id": id, **after_data}


@router.put("/{id}/amendment-targets", summary="Gán thủ công khoản bị sửa cho phụ lục (ADMIN)")
def set_amendment_targets(
    id: int,
    body: AmendmentTargetsRequest,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    rows = execute_sql(
        """SELECT id, doc_type, parent_contract_id, ingest_warnings, archived_at
           FROM contracts WHERE id = %(id)s""",
        {"id": id},
    )
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy hợp đồng id={id}.")
    c = rows[0]
    if c["doc_type"] != "AMENDMENT" or not c["parent_contract_id"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chỉ áp dụng cho phụ lục (doc_type = 'AMENDMENT').",
        )

    chunk_ids = [t.amendment_chunk_id for t in body.targets]
    if chunk_ids:
        valid_chunks = execute_sql(
            "SELECT id FROM contract_chunks WHERE contract_id = %(cid)s AND id = ANY(%(ids)s)",
            {"cid": id, "ids": chunk_ids},
        )
        valid_set = {int(r["id"]) for r in valid_chunks}
        invalid = [cid for cid in chunk_ids if cid not in valid_set]
        if invalid:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"amendment_chunk_id không thuộc phụ lục id={id}: {invalid}",
            )

    old_targets = execute_sql(
        "SELECT amendment_chunk_id, target_clause_no, source FROM contract_amendment_targets WHERE amendment_contract_id = %(id)s",
        {"id": id},
    )

    warnings = list(c["ingest_warnings"] or [])
    if body.targets and AMENDMENT_NO_TARGET_WARN in warnings:
        warnings = [w for w in warnings if w != AMENDMENT_NO_TARGET_WARN]

    with get_db() as db:
        db.execute(
            text("DELETE FROM contract_amendment_targets WHERE amendment_contract_id = %(id)s"),
            {"id": id},
        )
        for item in body.targets:
            db.execute(
                text(
                    """INSERT INTO contract_amendment_targets
                         (amendment_contract_id, amendment_chunk_id,
                          target_contract_id, target_clause_no, source)
                       VALUES (%(acid)s, %(achid)s, %(tcid)s, %(tcl)s, 'MANUAL')"""
                ),
                {
                    "acid": id,
                    "achid": item.amendment_chunk_id,
                    "tcid": int(c["parent_contract_id"]),
                    "tcl": item.target_clause_no.strip(),
                },
            )
        db.execute(
            text("UPDATE contracts SET ingest_warnings = %(w)s::jsonb WHERE id = %(id)s"),
            {"w": json.dumps(warnings, ensure_ascii=False), "id": id},
        )

    new_targets = [
        {
            "amendment_chunk_id": t.amendment_chunk_id,
            "target_clause_no": t.target_clause_no.strip(),
            "source": "MANUAL",
        }
        for t in body.targets
    ]
    _write_audit(
        current_user["id"],
        "SET_AMENDMENT_TARGETS",
        id,
        before_data={"targets": old_targets},
        after_data={"targets": new_targets},
    )
    return {"id": id, "targets": new_targets, "ingest_warnings": warnings}


@router.delete("/{id}", summary="Xóa mềm hợp đồng (ADMIN)")
def delete_contract(
    id: int,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    rows = execute_sql(
        "SELECT id, contract_no, archived_at FROM contracts WHERE id = %(id)s",
        {"id": id},
    )
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy hợp đồng id={id}.")
    if rows[0]["archived_at"] is not None:
        return {"id": id, "archived": True, "archived_at": rows[0]["archived_at"].isoformat()}

    res = execute_sql(
        "UPDATE contracts SET archived_at = now() WHERE id = %(id)s RETURNING archived_at",
        {"id": id},
    )[0]
    _write_audit(
        current_user["id"],
        "ARCHIVE_CONTRACT",
        id,
        before_data={"contract_no": rows[0]["contract_no"], "archived_at": None},
        after_data={"archived_at": res["archived_at"].isoformat()},
    )
    return {"id": id, "archived": True, "archived_at": res["archived_at"].isoformat()}
