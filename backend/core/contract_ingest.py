"""Tác vụ nền nạp hợp đồng (parse → chunk → embed → lưu), xem trước và tính hiệu lực."""
from __future__ import annotations

import datetime as dt
import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.core.contract_chunker import AMENDMENT_NO_TARGET_WARN, chunk_contract
from backend.core.contract_parser import parse_contract_bytes, parse_contract_file
from backend.core.database import execute_sql, get_db, text
from backend.core.embeddings import embed_texts, vector_to_pg_literal

logger = logging.getLogger("procurement_backend")

STATUS_LABELS_VI = {
    "ACTIVE": "Còn hiệu lực",
    "EXPIRED": "Hết hạn",
    "NOT_YET_EFFECTIVE": "Chưa hiệu lực",
}


def compute_validity_status(
    effective_from: dt.date,
    effective_to: Optional[dt.date],
    as_of: dt.date,
    *,
    doc_type: str = "CONTRACT",
    parent_effective_from: Optional[dt.date] = None,
    parent_effective_to: Optional[dt.date] = None,
) -> Tuple[str, str]:
    """Tính trạng thái hiệu lực tại ngày as_of theo quy tắc R2 (không lưu cứng)."""
    if doc_type == "AMENDMENT":
        eff_end = effective_to if effective_to is not None else parent_effective_to
        if as_of < effective_from:
            return "NOT_YET_EFFECTIVE", STATUS_LABELS_VI["NOT_YET_EFFECTIVE"]
        if eff_end is not None and as_of > eff_end:
            return "EXPIRED", STATUS_LABELS_VI["EXPIRED"]
        if parent_effective_from is not None:
            p_code, p_label = compute_validity_status(
                parent_effective_from, parent_effective_to, as_of, doc_type="CONTRACT"
            )
            if p_code != "ACTIVE":
                return p_code, p_label
        return "ACTIVE", STATUS_LABELS_VI["ACTIVE"]

    if as_of < effective_from:
        return "NOT_YET_EFFECTIVE", STATUS_LABELS_VI["NOT_YET_EFFECTIVE"]
    if effective_to is not None and as_of > effective_to:
        return "EXPIRED", STATUS_LABELS_VI["EXPIRED"]
    return "ACTIVE", STATUS_LABELS_VI["ACTIVE"]


def find_overlapping_contracts(
    supplier_id: int,
    effective_from: dt.date,
    effective_to: Optional[dt.date],
    exclude_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Tìm các hợp đồng gốc còn dùng của cùng nhà cung cấp bị chồng thời gian hiệu lực."""
    rows = execute_sql(
        """SELECT id, contract_no, effective_from, effective_to, ingest_status
           FROM contracts
           WHERE supplier_id = %(sid)s
             AND doc_type = 'CONTRACT'
             AND archived_at IS NULL
             AND (%(ex_id)s::bigint IS NULL OR id <> %(ex_id)s)
             AND effective_from <= COALESCE(%(eff_to)s::date, DATE '9999-12-31')
             AND COALESCE(effective_to, DATE '9999-12-31') >= %(eff_from)s::date
           ORDER BY effective_from ASC, id ASC""",
        {
            "sid": supplier_id,
            "ex_id": exclude_id,
            "eff_from": effective_from,
            "eff_to": effective_to,
        },
    )
    return [
        {
            "id": int(r["id"]),
            "contract_no": r["contract_no"],
            "effective_from": r["effective_from"].isoformat() if r["effective_from"] else None,
            "effective_to": r["effective_to"].isoformat() if r["effective_to"] else None,
            "ingest_status": r["ingest_status"],
        }
        for r in rows
    ]


def preview_contract_upload(
    *,
    data: bytes,
    filename: str,
    supplier_id: int,
    supplier_name: str,
    contract_no: str,
    doc_type: str,
    effective_from: dt.date,
    effective_to: Optional[dt.date],
) -> Dict[str, Any]:
    """Đọc và chia đoạn trong bộ nhớ để xem trước (R3.1/R3.4): không lưu DB, không lưu file, không nhúng."""
    parsed = parse_contract_bytes(data, filename)
    chunk_res = chunk_contract(
        parsed,
        contract_no=contract_no,
        supplier_name=supplier_name,
        doc_type=doc_type,
        effective_from=effective_from,
    )
    overlaps = (
        find_overlapping_contracts(supplier_id, effective_from, effective_to)
        if doc_type == "CONTRACT"
        else []
    )
    return {
        "structure_mode": chunk_res.structure_mode,
        "file_type": parsed.file_type,
        "page_count": parsed.page_count,
        "chunk_count": len(chunk_res.chunks),
        "chunks": [
            {
                "ord": ch.ord,
                "clause_ref": ch.clause_ref,
                "article_no": ch.article_no,
                "clause_no": ch.clause_no,
                "heading": ch.heading,
                "page_start": ch.page_start,
                "page_end": ch.page_end,
                "preview": ch.text[:120],
            }
            for ch in chunk_res.chunks
        ],
        "amendment_targets": [
            {"ord": ord_idx, "target_clause_no": target_cl}
            for ord_idx, target_cl in chunk_res.amendment_targets
        ],
        "warnings": chunk_res.warnings,
        "overlapping_contracts": overlaps,
    }


def ingest_contract(contract_id: int) -> Dict[str, Any]:
    """Pipeline nền: đọc file → chia đoạn → nhúng bge-m3 theo lô 16 → lưu DB."""
    t0 = time.perf_counter()
    rows = execute_sql(
        """SELECT c.id, c.contract_no, c.doc_type, c.parent_contract_id,
                  c.effective_from, c.file_path, c.archived_at,
                  s.name AS supplier_name
           FROM contracts c
           JOIN suppliers s ON s.id = c.supplier_id
           WHERE c.id = %(cid)s""",
        {"cid": contract_id},
    )
    if not rows:
        logger.warning("ingest_contract: không tìm thấy contract_id=%s", contract_id)
        return {"status": "NOT_FOUND"}

    row = rows[0]
    execute_sql(
        """UPDATE contracts
           SET ingest_status = 'PROCESSING', ingest_error = NULL
           WHERE id = %(cid)s""",
        {"cid": contract_id},
    )

    try:
        parsed = parse_contract_file(Path(row["file_path"]))
        chunk_res = chunk_contract(
            parsed,
            contract_no=row["contract_no"],
            supplier_name=row["supplier_name"],
            doc_type=row["doc_type"],
            effective_from=row["effective_from"],
        )
        if not chunk_res.chunks:
            raise ValueError("Không trích xuất được đoạn nội dung nào từ file hợp đồng.")

        vectors = embed_texts([ch.embed_text for ch in chunk_res.chunks])
        ingest_ms = int((time.perf_counter() - t0) * 1000)

        warnings = list(chunk_res.warnings)

        with get_db() as db:
            # 1. Đọc trước danh sách chunk cũ và các target MANUAL (nếu đang nạp lại phụ lục - B4)
            old_chunk_rows = db.execute(
                text("SELECT id FROM contract_chunks WHERE contract_id = %(cid)s"),
                {"cid": contract_id},
            ).fetchall()
            old_chunk_ids = [int(r[0]) for r in old_chunk_rows]

            manual_rows: List[Tuple[int, int, str, Optional[str], str]] = []
            if row["doc_type"] == "AMENDMENT":
                m_res = db.execute(
                    text(
                        """SELECT t.id, t.amendment_chunk_id, t.target_clause_no,
                                  cc.clause_no AS amend_clause_no, cc.clause_ref AS amend_clause_ref
                           FROM contract_amendment_targets t
                           JOIN contract_chunks cc ON cc.id = t.amendment_chunk_id
                           WHERE t.amendment_contract_id = %(cid)s
                             AND t.source = 'MANUAL'
                           ORDER BY t.id ASC"""
                    ),
                    {"cid": contract_id},
                )
                manual_rows = [
                    (int(r[0]), int(r[1]), str(r[2]), r[3], str(r[4]))
                    for r in m_res.fetchall()
                ]
                # Xóa các dòng AUTO cũ; giữ nguyên dòng MANUAL để cập nhật sang chunk mới
                db.execute(
                    text(
                        """DELETE FROM contract_amendment_targets
                           WHERE amendment_contract_id = %(cid)s AND source = 'AUTO'"""
                    ),
                    {"cid": contract_id},
                )

            # 2. Chèn toàn bộ đoạn mới trước để có chunk_id mới cho bước ghép MANUAL
            ord_to_chunk_id: Dict[int, int] = {}
            clause_no_to_chunk_id: Dict[str, int] = {}
            clause_ref_to_chunk_id: Dict[str, int] = {}
            for ch, vec in zip(chunk_res.chunks, vectors):
                res = db.execute(
                    text(
                        """INSERT INTO contract_chunks
                             (contract_id, clause_ref, article_no, clause_no, heading,
                              page_start, page_end, text, embed_text, embedding, tsv, ord)
                           VALUES
                             (%(cid)s, %(clause_ref)s, %(article_no)s, %(clause_no)s, %(heading)s,
                              %(page_start)s, %(page_end)s, %(text)s, %(embed_text)s,
                              %(embedding)s::vector,
                              to_tsvector('simple', unaccent(lower(%(embed_text)s))),
                              %(ord)s)
                           RETURNING id"""
                    ),
                    {
                        "cid": contract_id,
                        "clause_ref": ch.clause_ref,
                        "article_no": ch.article_no,
                        "clause_no": ch.clause_no,
                        "heading": ch.heading,
                        "page_start": ch.page_start,
                        "page_end": ch.page_end,
                        "text": ch.text,
                        "embed_text": ch.embed_text,
                        "embedding": vector_to_pg_literal(vec),
                        "ord": ch.ord,
                    },
                )
                new_cid = int(res.fetchone()[0])
                ord_to_chunk_id[ch.ord] = new_cid
                if ch.clause_no and ch.clause_no not in clause_no_to_chunk_id:
                    clause_no_to_chunk_id[ch.clause_no] = new_cid
                if ch.clause_ref not in clause_ref_to_chunk_id:
                    clause_ref_to_chunk_id[ch.clause_ref] = new_cid

            # 3. Ghép lại các dòng MANUAL theo (target_clause_no, clause_no của đoạn phụ lục)
            protected_old_chunk_ids = set()
            manual_target_clauses = set()
            for t_id, old_ch_id, tgt_cl, am_cl_no, am_cl_ref in manual_rows:
                manual_target_clauses.add(tgt_cl)
                matched_new_id = (
                    clause_no_to_chunk_id.get(am_cl_no)
                    if am_cl_no
                    else clause_ref_to_chunk_id.get(am_cl_ref)
                )
                if matched_new_id:
                    db.execute(
                        text(
                            """UPDATE contract_amendment_targets
                               SET amendment_chunk_id = %(new_cid)s
                               WHERE id = %(tid)s"""
                        ),
                        {"new_cid": matched_new_id, "tid": t_id},
                    )
                else:
                    # Không ghép được đoạn mới -> giữ nguyên dòng MANUAL và chunk cũ tham chiếu, gắn cảnh báo
                    protected_old_chunk_ids.add(old_ch_id)
                    warnings.append(
                        f"Không ghép được mục tiêu phụ lục thủ công (khoản gốc {tgt_cl}, khoản phụ lục {am_cl_no or am_cl_ref}); đã giữ nguyên bản ghi cũ."
                    )

            if manual_rows and AMENDMENT_NO_TARGET_WARN in warnings:
                warnings = [w for w in warnings if w != AMENDMENT_NO_TARGET_WARN]

            # 4. Xóa các đoạn cũ không còn được tham chiếu bởi target MANUAL nào
            old_ids_to_delete = [cid for cid in old_chunk_ids if cid not in protected_old_chunk_ids]
            if old_ids_to_delete:
                db.execute(
                    text("DELETE FROM contract_chunks WHERE id = ANY(%(ids)s)"),
                    {"ids": old_ids_to_delete},
                )

            # 5. Sinh lại các dòng AUTO (bỏ qua khoản đã có target MANUAL)
            if row["doc_type"] == "AMENDMENT" and row["parent_contract_id"]:
                for ord_idx, target_cl in chunk_res.amendment_targets:
                    if target_cl in manual_target_clauses:
                        continue
                    am_chunk_id = ord_to_chunk_id.get(ord_idx)
                    if am_chunk_id:
                        db.execute(
                            text(
                                """INSERT INTO contract_amendment_targets
                                     (amendment_contract_id, amendment_chunk_id,
                                      target_contract_id, target_clause_no, source)
                                   VALUES (%(acid)s, %(achid)s, %(tcid)s, %(tcl)s, 'AUTO')"""
                            ),
                            {
                                "acid": contract_id,
                                "achid": am_chunk_id,
                                "tcid": int(row["parent_contract_id"]),
                                "tcl": target_cl,
                            },
                        )

            db.execute(
                text(
                    """UPDATE contracts
                       SET ingest_status = 'READY',
                           ingest_error = NULL,
                           ingest_ms = %(ms)s,
                           chunk_count = %(cnt)s,
                           page_count = %(pages)s,
                           structure_mode = %(mode)s,
                           ingest_warnings = %(warns)s::jsonb
                       WHERE id = %(cid)s"""
                ),
                {
                    "cid": contract_id,
                    "ms": ingest_ms,
                    "cnt": len(chunk_res.chunks),
                    "pages": parsed.page_count,
                    "mode": chunk_res.structure_mode,
                    "warns": json.dumps(warnings, ensure_ascii=False),
                },
            )

        logger.info(
            "Đã nạp hợp đồng id=%s (%s): %d đoạn, mode=%s, %d ms",
            contract_id,
            row["contract_no"],
            len(chunk_res.chunks),
            chunk_res.structure_mode,
            ingest_ms,
        )
        return {
            "status": "READY",
            "chunk_count": len(chunk_res.chunks),
            "ingest_ms": ingest_ms,
            "structure_mode": chunk_res.structure_mode,
            "warnings": warnings,
        }
    except Exception as exc:
        ingest_ms = int((time.perf_counter() - t0) * 1000)
        err_msg = str(exc)
        logger.error("Nạp hợp đồng id=%s (%s) thất bại: %s", contract_id, row["contract_no"], err_msg)
        execute_sql(
            """UPDATE contracts
               SET ingest_status = 'FAILED',
                   ingest_error = %(err)s,
                   ingest_ms = %(ms)s
               WHERE id = %(cid)s""",
            {"cid": contract_id, "err": err_msg, "ms": ingest_ms},
        )
        return {"status": "FAILED", "error": err_msg, "ingest_ms": ingest_ms}
