"""Tìm kiếm kết hợp (pgvector + PostgreSQL FTS + RRF) có lọc hiệu lực và xử lý phụ lục (R4)."""
from __future__ import annotations

import datetime as dt
import re
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

import backend.core.config as config
from backend.core.business_date import resolve_business_date
from backend.core.contract_ingest import compute_validity_status
from backend.core.database import execute_sql, get_db, text
from backend.core.embeddings import embed_query, vector_to_pg_literal


def _query_db(db: Any, sql: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    if db is None:
        return execute_sql(sql, params)
    res = db.execute(text(sql), params or {})
    keys = res.keys()
    return [dict(zip(keys, row)) for row in res.fetchall()]

RRF_K = 60
CANDIDATE_LIMIT = 20
MAX_TEXT_CHARS = 600

# Từ dừng tiếng Việt và từ lặp chung trong mọi hợp đồng (để giảm khớp giả ở tầng FTS)
_KW_STOPWORDS = {
    "a", "ai", "an", "anh", "ba", "ban", "ben", "bi", "cac", "cai", "can", "cap",
    "cho", "co", "cua", "cung", "da", "dau", "de", "den", "dieu", "dong", "duoc", "gi",
    "hay", "hoac", "hop", "khi", "khoan", "khong", "la", "lam", "lan", "ma", "may", "moi",
    "mot", "mua", "muon", "nam", "nao", "nay", "ncc", "neu", "ngay", "nha", "nhieu", "nhu",
    "nhung", "o", "phai", "phan", "ra", "sao", "sau", "se", "so", "tai", "thang", "the",
    "theo", "thi", "trong", "tu", "va", "ve", "voi",
    "foods", "household", "hobbies", "food", "hous", "hobb", "fast", "bal", "cheap",
    "nhanh", "bang", "re", "cham", "quy", "dinh",
}
_KW_SKIP_BIGRAMS = frozenset({
    ("bao", "nhieu"), ("bao", "lau"),
    ("giao", "nhanh"), ("can", "bang"), ("gia", "re"), ("giao", "cham"),
})
_CODE_TOKEN_RE = re.compile(r"^[a-z0-9]+_[a-z0-9_]+$|^[a-z]{2,5}\d+$|^moq$|^usd$|^gtgt$|^ca_1$|^tx_1$")
_EXPLICIT_NCC_RE = re.compile(r"\b(?:ncc|nha\s+cung\s+cap)\s+([a-z0-9][a-z0-9\s\(\)\-_]{2,40})", re.IGNORECASE)


def _strip_accents(text: str) -> str:
    nfc = unicodedata.normalize("NFC", text or "")
    replaced = nfc.replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", replaced)
    clean = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", clean.lower()).strip()


def _normalize_alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _strip_accents(text)).strip()


def _detect_mentioned_category(q_tokens: set[str], all_suppliers: List[Dict[str, Any]]) -> Optional[str]:
    """Tìm nhóm hàng có mặt trong câu hỏi dựa trực tiếp trên cột category của bảng suppliers."""
    categories = sorted({str(s["category"]).upper() for s in all_suppliers if s.get("category")})
    for cat in categories:
        if cat.lower() in q_tokens:
            return cat
    return None


def _suggestions_for_category(cat: Optional[str], all_suppliers: List[Dict[str, Any]]) -> List[str]:
    if not cat:
        return []
    return [str(s["name"]) for s in all_suppliers if str(s.get("category") or "").upper() == cat]


def resolve_supplier(
    supplier: int | str, db: Any = None
) -> Tuple[Optional[Dict[str, Any]], Optional[str], List[Any]]:
    """
    Xác định 1 nhà cung cấp chỉ từ dữ liệu thật trong bảng suppliers (B3):
      1. id hoặc supplier_code (ví dụ SUP_FOOD_CHEAP hoặc viết rời 'food cheap').
      2. Tên thật trong bảng suppliers sau khi bỏ dấu, chuyển chữ thường, bỏ 'ncc' và dấu ngoặc.
    Khi không khớp nhưng có nêu nhóm hàng thì trả SUPPLIER_NOT_FOUND kèm suggestions là tên các NCC nhóm đó.
    Trả về (matched_supplier, error_reason, candidates_or_suggestions).
    """
    all_suppliers = _query_db(
        db, "SELECT id, code, name, category FROM suppliers ORDER BY id ASC"
    )
    if isinstance(supplier, int) or (isinstance(supplier, str) and supplier.strip().isdigit()):
        sid = int(supplier)
        for s in all_suppliers:
            if int(s["id"]) == sid:
                return s, None, []
        return None, "SUPPLIER_NOT_FOUND", []

    raw = str(supplier).strip()
    if not raw:
        return None, None, []

    norm = _normalize_alnum(raw)
    if not norm:
        return None, "SUPPLIER_NOT_FOUND", []

    q_tokens = set(norm.split())
    padded = f" {norm} "

    # 1. Khớp theo supplier_code (ví dụ SUP_FOOD_CHEAP hoặc viết rời 'food cheap')
    code_matches: List[Dict[str, Any]] = []
    for s in all_suppliers:
        code_norm = _normalize_alnum(s["code"])
        code_short = re.sub(r"^sup\s+", "", code_norm).strip()
        if (
            norm == code_norm
            or norm == code_short
            or f" {code_norm} " in padded
            or (code_short and f" {code_short} " in padded)
        ):
            code_matches.append(s)
    if len(code_matches) == 1:
        return code_matches[0], None, []
    if len(code_matches) > 1:
        return None, "SUPPLIER_AMBIGUOUS", [
            {"id": int(m["id"]), "code": m["code"], "name": m["name"]} for m in code_matches
        ]

    # 2. Khớp theo tên thật trong bảng suppliers (bỏ dấu, chữ thường, bỏ 'ncc' và dấu ngoặc)
    mentioned_cat = _detect_mentioned_category(q_tokens, all_suppliers)
    full_matches: List[Dict[str, Any]] = []
    base_matches: List[Dict[str, Any]] = []

    for s in all_suppliers:
        name_tokens = {t for t in _normalize_alnum(s["name"]).split() if t != "ncc"}
        if not name_tokens:
            continue
        if name_tokens.issubset(q_tokens):
            full_matches.append(s)
            continue
        s_cat = str(s.get("category") or "").lower()
        base_tokens = {t for t in name_tokens if t != s_cat} if s_cat else name_tokens
        if base_tokens and base_tokens.issubset(q_tokens):
            # Nếu câu hỏi nêu đích danh nhóm hàng khác thì không ghép chéo nhóm
            if mentioned_cat is None or mentioned_cat.lower() == s_cat:
                base_matches.append(s)

    if len(full_matches) == 1:
        return full_matches[0], None, []
    if len(full_matches) > 1:
        return None, "SUPPLIER_AMBIGUOUS", [
            {"id": int(m["id"]), "code": m["code"], "name": m["name"]} for m in full_matches
        ]

    if len(base_matches) == 1:
        return base_matches[0], None, []
    if len(base_matches) > 1:
        return None, "SUPPLIER_AMBIGUOUS", [
            {"id": int(m["id"]), "code": m["code"], "name": m["name"]} for m in base_matches
        ]

    return None, "SUPPLIER_NOT_FOUND", _suggestions_for_category(mentioned_cat, all_suppliers)


def _query_mentions_unknown_supplier(query: str, db: Any = None) -> Tuple[bool, List[str]]:
    """Phát hiện câu hỏi nêu đích danh một NCC không tồn tại khi supplier=None (như 'NCC ABC Logistics')."""
    norm = _strip_accents(query)
    m = _EXPLICIT_NCC_RE.search(norm)
    if not m:
        return False, []
    tail = m.group(1)
    tail = re.split(
        r"\b(?:quy\s+dinh|cam\s+ket|co\s+dieu|cho\s+thanh|giao\s+hang|the\s+nao|la\s+bao|bi\s+phat|phai\s+xac|ma\s+giao|duoc\s+doi|co\s+hieu|thuong\s+bao)\b",
        tail,
        maxsplit=1,
    )[0].strip()
    if not tail:
        return False, []
    sup, err, extra = resolve_supplier(f"NCC {tail}", db=db)
    if sup is None and err == "SUPPLIER_NOT_FOUND":
        return True, [str(x) for x in extra]
    return False, []


def _build_keyword_tsquery(query: str) -> Optional[str]:
    """
    Tạo tsquery tiếng Việt cho tsvector('simple', unaccent(lower(...))):
    dùng cặp từ liền kề (bigram `<->`) cho từ ghép tiếng Việt + token mã SKU/viết tắt đứng riêng
    để tránh khớp giả theo âm tiết đơn (như 'bảo' trong 'thông báo' hoặc 'quyền' trong 'có quyền').
    """
    norm = _strip_accents(query)
    raw_tokens = re.findall(r"[a-z0-9_]+", norm)
    if not raw_tokens:
        return None

    parts: List[str] = []
    seen = set()

    def _add(expr: str) -> None:
        if expr not in seen:
            seen.add(expr)
            parts.append(expr)

    # 1. Mã SKU (FOODS_3_795), mã cửa hàng (CA_1), thuật ngữ viết tắt (MOQ)
    for tok in raw_tokens:
        if _CODE_TOKEN_RE.match(tok):
            _add(tok)

    # 2. Cặp âm tiết liền kề (từ ghép tiếng Việt) mà ít nhất 1 từ là từ mang nghĩa
    for i in range(len(raw_tokens) - 1):
        a, b = raw_tokens[i], raw_tokens[i + 1]
        if (a, b) in _KW_SKIP_BIGRAMS:
            continue
        if a in _KW_STOPWORDS and b in _KW_STOPWORDS:
            continue
        if len(a) == 1 or len(b) == 1:
            continue
        if a in {"ncc", "nha", "cung", "cap", "hop", "dong", "dieu", "khoan", "cua", "voi", "cho", "trong", "khi", "thi", "la", "co", "khong", "nhieu", "the", "nao"}:
            continue
        if b in {"cua", "voi", "cho", "trong", "khi", "thi", "la", "co", "khong", "nhieu", "the", "nao", "ncc", "nha"}:
            continue
        _add(f"({a} <-> {b})")

    # 3. Nếu câu ngắn không tạo được bigram/mã nào thì lấy từ mang nghĩa đơn lẻ
    if not parts:
        for tok in raw_tokens:
            if tok not in _KW_STOPWORDS and len(tok) >= 2:
                _add(tok)

    return " | ".join(parts) if parts else None


def _truncate_at_sentence(text: str, max_len: int = MAX_TEXT_CHARS) -> str:
    txt = unicodedata.normalize("NFC", text or "").strip()
    if len(txt) <= max_len:
        return txt
    window = txt[:max_len]
    cut = -1
    for sep in (". ", "! ", "? ", "; ", "\n"):
        pos = window.rfind(sep)
        if pos >= max_len // 2:
            cut = max(cut, pos + (0 if sep == "\n" else 1))
    if cut > 0:
        return txt[:cut].strip()
    sp = window.rfind(" ")
    if sp > max_len // 2:
        return txt[:sp].strip() + "…"
    return window.strip() + "…"


def _parse_as_of(as_of: Optional[dt.date | str], db: Any = None) -> dt.date:
    if as_of is None:
        return resolve_business_date(db=db)
    if isinstance(as_of, dt.date):
        return as_of
    return dt.date.fromisoformat(str(as_of).strip()[:10])


def _get_latest_contract_for_supplier(
    supplier_id: int, as_of: dt.date, db: Any = None
) -> Optional[Dict[str, Any]]:
    rows = _query_db(
        db,
        """SELECT id, contract_no, effective_from, effective_to, ingest_status
           FROM contracts
           WHERE supplier_id = %(sid)s
             AND doc_type = 'CONTRACT'
             AND archived_at IS NULL
           ORDER BY COALESCE(effective_to, DATE '9999-12-31') DESC, effective_from DESC
           LIMIT 1""",
        {"sid": supplier_id},
    )
    if not rows:
        return None
    r = rows[0]
    st_code, st_label = compute_validity_status(
        r["effective_from"], r["effective_to"], as_of, doc_type="CONTRACT"
    )
    return {
        "contract_no": r["contract_no"],
        "effective_from": r["effective_from"].isoformat() if r["effective_from"] else None,
        "effective_to": r["effective_to"].isoformat() if r["effective_to"] else None,
        "status": st_code,
        "status_label": st_label,
    }


def _load_amendment_maps(
    contract_ids: List[int], as_of: dt.date, db: Any = None
) -> Tuple[Dict[Tuple[int, str], Dict[str, Any]], Dict[int, Dict[str, Any]], Dict[Tuple[int, str], Dict[str, Any]]]:
    """
    Nạp ánh xạ phụ lục sửa đổi cho tập hợp đồng đang xét tại as_of:
    - active_by_target[(target_contract_id, clause_no)] -> đoạn phụ lục đang có hiệu lực thay thế
    - active_by_amend_chunk[amendment_chunk_id] -> thông tin điều khoản gốc bị thay (supersedes)
    - pending_by_target[(target_contract_id, clause_no)] -> phụ lục chưa hiệu lực (pending_amendment)
    """
    if not contract_ids:
        return {}, {}, {}

    rows = _query_db(
        db,
        """SELECT t.id AS target_id,
                  t.amendment_contract_id,
                  t.amendment_chunk_id,
                  t.target_contract_id,
                  t.target_clause_no,
                  t.source,
                  ac.contract_no AS amend_contract_no,
                  ac.doc_type AS amend_doc_type,
                  ac.effective_from AS amend_effective_from,
                  COALESCE(ac.effective_to, pc.effective_to) AS amend_effective_to,
                  pc.contract_no AS parent_contract_no,
                  pc.effective_from AS parent_effective_from,
                  pc.effective_to AS parent_effective_to,
                  s.name AS supplier_name,
                  ach.clause_ref AS amend_clause_ref,
                  ach.article_no AS amend_article_no,
                  ach.clause_no AS amend_clause_no,
                  ach.heading AS amend_heading,
                  ach.page_start AS amend_page_start,
                  ach.page_end AS amend_page_end,
                  ach.text AS amend_text,
                  och.text AS orig_text
           FROM contract_amendment_targets t
           JOIN contracts ac ON ac.id = t.amendment_contract_id
           JOIN contracts pc ON pc.id = t.target_contract_id
           JOIN suppliers s ON s.id = ac.supplier_id
           JOIN contract_chunks ach ON ach.id = t.amendment_chunk_id
           LEFT JOIN LATERAL (
               SELECT text
               FROM contract_chunks
               WHERE contract_id = t.target_contract_id
                 AND clause_no = t.target_clause_no
               ORDER BY ord ASC
               LIMIT 1
           ) och ON TRUE
           WHERE t.target_contract_id = ANY(%(cids)s)
             AND ac.archived_at IS NULL
             AND ac.ingest_status = 'READY'
             AND pc.archived_at IS NULL
           ORDER BY ac.effective_from DESC, t.id DESC""",
        {"cids": contract_ids},
    )

    active_by_target: Dict[Tuple[int, str], Dict[str, Any]] = {}
    active_by_amend_chunk: Dict[int, Dict[str, Any]] = {}
    pending_by_target: Dict[Tuple[int, str], Dict[str, Any]] = {}

    for r in rows:
        st_code, _ = compute_validity_status(
            r["amend_effective_from"],
            r["amend_effective_to"],
            as_of,
            doc_type="AMENDMENT",
            parent_effective_from=r["parent_effective_from"],
            parent_effective_to=r["parent_effective_to"],
        )
        key = (int(r["target_contract_id"]), str(r["target_clause_no"]))
        supersedes_obj = {
            "contract_no": r["parent_contract_no"],
            "clause_no": str(r["target_clause_no"]),
            "text_cu": _truncate_at_sentence(r["orig_text"] or ""),
        }
        if st_code == "ACTIVE":
            if key not in active_by_target:
                active_by_target[key] = {
                    "chunk_id": int(r["amendment_chunk_id"]),
                    "contract_id": int(r["amendment_contract_id"]),
                    "contract_no": r["amend_contract_no"],
                    "doc_type": r["amend_doc_type"],
                    "supplier_name": r["supplier_name"],
                    "clause_ref": r["amend_clause_ref"],
                    "clause_no": r["amend_clause_no"],
                    "heading": r["amend_heading"],
                    "page_start": r["amend_page_start"],
                    "text": r["amend_text"],
                    "effective_from": r["amend_effective_from"],
                    "effective_to": r["amend_effective_to"],
                    "supersedes": supersedes_obj,
                }
            active_by_amend_chunk[int(r["amendment_chunk_id"])] = supersedes_obj
        elif st_code == "NOT_YET_EFFECTIVE":
            # Chọn phụ lục sắp hiệu lực gần nhất
            prev = pending_by_target.get(key)
            if prev is None or r["amend_effective_from"].isoformat() < prev["effective_from"]:
                pending_by_target[key] = {
                    "contract_no": r["amend_contract_no"],
                    "effective_from": r["amend_effective_from"].isoformat(),
                    "text_moi": _truncate_at_sentence(r["amend_text"] or ""),
                }

    return active_by_target, active_by_amend_chunk, pending_by_target


def search_contract_clauses(
    query: str,
    supplier: Optional[int | str] = None,
    as_of: Optional[dt.date | str] = None,
    top_k: Optional[int] = None,
    include_inactive: bool = False,
    contract_ids: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Hàm tìm điều khoản dùng chung (R4): lọc NCC, hiệu lực, tìm kết hợp RRF, áp dụng phụ lục."""
    t0 = time.perf_counter()
    query_nfc = unicodedata.normalize("NFC", query or "").strip()
    limit_k = int(top_k if top_k is not None else config.RAG_TOP_K)

    with get_db() as db:
        ref_date = _parse_as_of(as_of, db=db)

        def _finish(payload: Dict[str, Any]) -> Dict[str, Any]:
            payload["as_of"] = ref_date.isoformat()
            payload["search_ms"] = int((time.perf_counter() - t0) * 1000)
            return payload

        if not query_nfc:
            return _finish({"found": False, "reason": "NO_RELEVANT_CLAUSE", "clauses": []})

        # 1. Xác định nhà cung cấp
        resolved_sup: Optional[Dict[str, Any]] = None
        if supplier is not None and str(supplier).strip() != "":
            resolved_sup, sup_err, extra = resolve_supplier(supplier, db=db)
            if sup_err == "SUPPLIER_NOT_FOUND":
                payload_nf: Dict[str, Any] = {
                    "found": False,
                    "reason": "SUPPLIER_NOT_FOUND",
                    "supplier_query": str(supplier),
                    "clauses": [],
                }
                if extra:
                    payload_nf["suggestions"] = extra
                return _finish(payload_nf)
            if sup_err == "SUPPLIER_AMBIGUOUS":
                return _finish({
                    "found": False,
                    "reason": "SUPPLIER_AMBIGUOUS",
                    "supplier_query": str(supplier),
                    "candidates": extra,
                    "clauses": [],
                })
        else:
            is_unknown, suggestions = _query_mentions_unknown_supplier(query_nfc, db=db)
            if is_unknown:
                payload_nf = {
                    "found": False,
                    "reason": "SUPPLIER_NOT_FOUND",
                    "clauses": [],
                }
                if suggestions:
                    payload_nf["suggestions"] = suggestions
                return _finish(payload_nf)

        supplier_id: Optional[int] = int(resolved_sup["id"]) if resolved_sup else None

        # 2. Lọc hợp đồng hợp lệ tại as_of (và theo danh sách contract_ids khi người dùng nêu đích danh số hợp đồng)
        restrict_cids = [int(cid) for cid in contract_ids] if contract_ids else None
        active_filter_sql = """
            c.archived_at IS NULL
            AND c.ingest_status = 'READY'
            AND (%(sid)s::bigint IS NULL OR c.supplier_id = %(sid)s)
            AND (%(restrict_cids)s::bigint[] IS NULL OR c.id = ANY(%(restrict_cids)s))
        """
        if not include_inactive:
            active_filter_sql += """
                AND (
                    (
                        c.doc_type = 'CONTRACT'
                        AND c.effective_from <= %(as_of)s::date
                        AND (c.effective_to IS NULL OR %(as_of)s::date <= c.effective_to)
                    )
                    OR (
                        c.doc_type = 'AMENDMENT'
                        AND c.effective_from <= %(as_of)s::date
                        AND p.id IS NOT NULL
                        AND p.archived_at IS NULL
                        AND p.ingest_status = 'READY'
                        AND p.effective_from <= %(as_of)s::date
                        AND (p.effective_to IS NULL OR %(as_of)s::date <= p.effective_to)
                        AND (COALESCE(c.effective_to, p.effective_to) IS NULL
                             OR %(as_of)s::date <= COALESCE(c.effective_to, p.effective_to))
                    )
                )
            """

        eligible_rows = _query_db(
            db,
            f"""SELECT c.id, c.doc_type, c.parent_contract_id
                FROM contracts c
                LEFT JOIN contracts p ON p.id = c.parent_contract_id
                WHERE {active_filter_sql}""",
            {"sid": supplier_id, "as_of": ref_date, "restrict_cids": restrict_cids},
        )
        if not eligible_rows:
            latest = _get_latest_contract_for_supplier(supplier_id, ref_date, db=db) if supplier_id else None
            return _finish({
                "found": False,
                "reason": "NO_ACTIVE_CONTRACT",
                "supplier": (
                    {"id": int(resolved_sup["id"]), "code": resolved_sup["code"], "name": resolved_sup["name"]}
                    if resolved_sup
                    else None
                ),
                "latest_contract": latest,
                "clauses": [],
            })

        eligible_ids = [int(r["id"]) for r in eligible_rows]
        parent_contract_ids = sorted(
            {int(r["id"]) for r in eligible_rows if r["doc_type"] == "CONTRACT"}
            | {int(r["parent_contract_id"]) for r in eligible_rows if r["parent_contract_id"]}
        )

        # 3. Tìm kết hợp: 20 đoạn theo cosine + 20 đoạn theo từ khóa, gộp RRF (k=60)
        qvec_lit = vector_to_pg_literal(embed_query(query_nfc))
        kw_tsq = _build_keyword_tsquery(query_nfc)

        vec_rows = _query_db(
            db,
            """SELECT cc.id AS chunk_id, cc.contract_id, cc.clause_ref, cc.clause_no,
                      cc.heading, cc.page_start, cc.text,
                      c.contract_no, c.doc_type, c.effective_from,
                      COALESCE(c.effective_to, p.effective_to) AS effective_to,
                      s.name AS supplier_name,
                      GREATEST(0.0, 1.0 - (cc.embedding <=> %(qvec)s::vector)) AS score_vector,
                      CASE
                          WHEN %(kw)s::text IS NOT NULL
                               AND cc.tsv @@ to_tsquery('simple', %(kw)s)
                          THEN ts_rank(cc.tsv, to_tsquery('simple', %(kw)s))
                          ELSE 0.0
                      END AS score_keyword
               FROM contract_chunks cc
               JOIN contracts c ON c.id = cc.contract_id
               LEFT JOIN contracts p ON p.id = c.parent_contract_id
               JOIN suppliers s ON s.id = c.supplier_id
               WHERE cc.contract_id = ANY(%(cids)s)
                 AND cc.embedding IS NOT NULL
               ORDER BY cc.embedding <=> %(qvec)s::vector ASC
               LIMIT %(lim)s""",
            {"qvec": qvec_lit, "kw": kw_tsq, "cids": eligible_ids, "lim": CANDIDATE_LIMIT},
        )

        kw_rows: List[Dict[str, Any]] = []
        if kw_tsq:
            kw_rows = _query_db(
                db,
                """SELECT cc.id AS chunk_id, cc.contract_id, cc.clause_ref, cc.clause_no,
                          cc.heading, cc.page_start, cc.text,
                          c.contract_no, c.doc_type, c.effective_from,
                          COALESCE(c.effective_to, p.effective_to) AS effective_to,
                          s.name AS supplier_name,
                          GREATEST(0.0, 1.0 - (cc.embedding <=> %(qvec)s::vector)) AS score_vector,
                          ts_rank(cc.tsv, to_tsquery('simple', %(kw)s)) AS score_keyword
                   FROM contract_chunks cc
                   JOIN contracts c ON c.id = cc.contract_id
                   LEFT JOIN contracts p ON p.id = c.parent_contract_id
                   JOIN suppliers s ON s.id = c.supplier_id
                   WHERE cc.contract_id = ANY(%(cids)s)
                     AND cc.tsv @@ to_tsquery('simple', %(kw)s)
                   ORDER BY score_keyword DESC, cc.embedding <=> %(qvec)s::vector ASC
                   LIMIT %(lim)s""",
                {"qvec": qvec_lit, "kw": kw_tsq, "cids": eligible_ids, "lim": CANDIDATE_LIMIT},
            )

        active_by_target, active_by_amend_chunk, pending_by_target = _load_amendment_maps(
            parent_contract_ids, ref_date, db=db
        )

    merged: Dict[int, Dict[str, Any]] = {}
    for rank_v, r in enumerate(vec_rows, start=1):
        cid = int(r["chunk_id"])
        item = dict(r)
        item["score_vector"] = float(r["score_vector"] or 0.0)
        item["score_keyword"] = float(r["score_keyword"] or 0.0)
        item["rank_rrf"] = 1.0 / (RRF_K + rank_v)
        merged[cid] = item

    for rank_k, r in enumerate(kw_rows, start=1):
        cid = int(r["chunk_id"])
        rrf_add = 1.0 / (RRF_K + rank_k)
        if cid in merged:
            merged[cid]["rank_rrf"] += rrf_add
            merged[cid]["score_keyword"] = max(
                merged[cid]["score_keyword"], float(r["score_keyword"] or 0.0)
            )
        else:
            item = dict(r)
            item["score_vector"] = float(r["score_vector"] or 0.0)
            item["score_keyword"] = float(r["score_keyword"] or 0.0)
            item["rank_rrf"] = rrf_add
            merged[cid] = item

    ranked = sorted(
        merged.values(),
        key=lambda x: (x["rank_rrf"], x["score_vector"], x["score_keyword"]),
        reverse=True,
    )

    # 4. Phụ lục thay thế điều khoản (nếu hiệu lực tại as_of) hoặc gắn pending_amendment (chưa hiệu lực)

    final_items: List[Dict[str, Any]] = []
    emitted_chunk_ids = set()

    for cand in ranked:
        ch_id = int(cand["chunk_id"])
        if ch_id in emitted_chunk_ids:
            continue

        key = (int(cand["contract_id"]), str(cand["clause_no"])) if cand.get("clause_no") else None

        if not include_inactive and key and key in active_by_target:
            # Khoản gốc bị phụ lục có hiệu lực thay thế -> bỏ khoản gốc, đưa đoạn phụ lục vào đúng vị trí
            rep = active_by_target[key]
            rep_chunk_id = int(rep["chunk_id"])
            if rep_chunk_id in emitted_chunk_ids:
                continue
            emitted_chunk_ids.add(rep_chunk_id)
            existing_rep = merged.get(rep_chunk_id)
            final_items.append(
                {
                    "chunk_id": rep_chunk_id,
                    "contract_id": int(rep["contract_id"]),
                    "contract_no": rep["contract_no"],
                    "doc_type": rep["doc_type"],
                    "supplier_name": rep["supplier_name"],
                    "clause_ref": rep["clause_ref"],
                    "clause_no": rep["clause_no"],
                    "page_start": rep["page_start"],
                    "text": _truncate_at_sentence(rep["text"]),
                    "score_vector": round(
                        max(cand["score_vector"], existing_rep["score_vector"] if existing_rep else 0.0),
                        4,
                    ),
                    "score_keyword": round(
                        max(cand["score_keyword"], existing_rep["score_keyword"] if existing_rep else 0.0),
                        4,
                    ),
                    "rank_rrf": round(
                        max(cand["rank_rrf"], existing_rep["rank_rrf"] if existing_rep else 0.0),
                        6,
                    ),
                    "supersedes": rep["supersedes"],
                    "effective_from": rep["effective_from"].isoformat() if rep["effective_from"] else None,
                    "effective_to": rep["effective_to"].isoformat() if rep["effective_to"] else None,
                }
            )
            continue

        emitted_chunk_ids.add(ch_id)
        out_item: Dict[str, Any] = {
            "chunk_id": ch_id,
            "contract_id": int(cand["contract_id"]),
            "contract_no": cand["contract_no"],
            "doc_type": cand["doc_type"],
            "supplier_name": cand["supplier_name"],
            "clause_ref": cand["clause_ref"],
            "clause_no": cand["clause_no"],
            "page_start": cand["page_start"],
            "text": _truncate_at_sentence(cand["text"]),
            "score_vector": round(float(cand["score_vector"]), 4),
            "score_keyword": round(float(cand["score_keyword"]), 4),
            "rank_rrf": round(float(cand["rank_rrf"]), 6),
            "effective_from": cand["effective_from"].isoformat() if cand["effective_from"] else None,
            "effective_to": cand["effective_to"].isoformat() if cand["effective_to"] else None,
        }
        if ch_id in active_by_amend_chunk:
            out_item["supersedes"] = active_by_amend_chunk[ch_id]
        if key and key in pending_by_target:
            out_item["pending_amendment"] = pending_by_target[key]
        final_items.append(out_item)

    top_items = final_items[:limit_k]

    # 5. Ngưỡng liên quan (R4.5)
    if not top_items or (
        top_items[0]["score_vector"] < config.RAG_MIN_SCORE
        and top_items[0]["score_keyword"] <= 0.0
    ):
        return _finish({
            "found": False,
            "reason": "NO_RELEVANT_CLAUSE",
            "supplier": (
                {"id": int(resolved_sup["id"]), "code": resolved_sup["code"], "name": resolved_sup["name"]}
                if resolved_sup
                else None
            ),
            "top_score_vector": top_items[0]["score_vector"] if top_items else 0.0,
            "top_score_keyword": top_items[0]["score_keyword"] if top_items else 0.0,
            "clauses": [],
        })

    # 6. Gắn nhãn dk_1 .. dk_k
    for idx, item in enumerate(top_items, start=1):
        item["label"] = f"dk_{idx}"

    return _finish({
        "found": True,
        "reason": None,
        "supplier": (
            {"id": int(resolved_sup["id"]), "code": resolved_sup["code"], "name": resolved_sup["name"]}
            if resolved_sup
            else None
        ),
        "clauses": top_items,
    })
