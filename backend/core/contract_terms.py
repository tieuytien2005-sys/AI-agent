"""Rút điều khoản hợp đồng (RULE cho bảng giá trần + Qwen JSON cho các khoản khác), kiểm tra và hiệu lực (RAG 2)."""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

import backend.core.config as config
from backend.agent.answer_slots import _norm_num_token
from backend.core.business_date import resolve_business_date
from backend.core.database import _format_sql_and_params, execute_sql, get_db, text
from backend.core.vn_format import format_vn_number
from psycopg.rows import dict_row

logger = logging.getLogger("procurement_backend")

TERM_UNIT_MAP: Dict[str, Tuple[str, ...]] = {
    "PRICE_CEILING": ("USD",),
    "MOQ": ("đv",),
    "LEAD_TIME_DAYS": ("ngày",),
    "ON_TIME_RATE_PCT": ("%",),
    "DEFECT_RATE_PCT": ("%",),
    "RETURN_DAYS": ("ngày",),
    "PAYMENT_DAYS": ("ngày",),
    "LATE_PENALTY_PCT_PER_DAY": ("%",),
    "LATE_PENALTY_CAP_PCT": ("%",),
    "NOTICE_DAYS": ("ngày",),
    "DISCOUNT_TIER": ("%",),
}

LLM_TERM_TYPES = frozenset(k for k in TERM_UNIT_MAP if k != "PRICE_CEILING")
STANDARD_LLM_CLAUSES = frozenset({"2.3", "3.1", "4.1", "4.2", "5.1", "5.2", "6.1", "7.1", "8.2"})

_PRICE_ROW_RE = re.compile(
    r"^\s*\d+\s*\|\s*([A-Z]+_\d+_\d+)\s*\|\s*([A-Z]{2}_\d+)\s*\|\s*(\d+(?:[.,]\d+)?)\s*$"
)
_AMEND_TARGET_RE = re.compile(
    r"(?:sửa(?:\s+đổi)?|sua(?:\s+doi)?)\s+(?:khoản|khoan)\s+(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_NUM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])\d+(?:[.,]\d+)*(?![A-Za-z0-9_])")

EXTRACTION_SYSTEM_PROMPT = (
    "Bạn là bộ trích xuất điều khoản hợp đồng thương mại chính xác.\n"
    "Đọc đoạn văn bản được cung cấp và rút ra tất cả điều khoản thuộc 10 loại sau (nếu có trong đoạn):\n"
    "- DISCOUNT_TIER: chiết khấu theo bậc số lượng (unit: '%', BẮT BUỘC điền min_qty là ngưỡng số lượng tối thiểu; mỗi bậc là 1 phần tử riêng).\n"
    "- MOQ: số lượng đặt tối thiểu mỗi dòng đơn hàng (unit: 'đv').\n"
    "- LEAD_TIME_DAYS: thời gian giao hàng tính bằng ngày, kể cả cách diễn đạt 'không quá X ngày' hoặc 'trong vòng X ngày' (unit: 'ngày').\n"
    "- ON_TIME_RATE_PCT: tỉ lệ giao hàng đúng hạn tối thiểu (unit: '%').\n"
    "- DEFECT_RATE_PCT: tỉ lệ hàng lỗi tối đa cho phép (unit: '%').\n"
    "- RETURN_DAYS: thời hạn đổi/trả hàng lỗi tính bằng ngày (unit: 'ngày').\n"
    "- PAYMENT_DAYS: thời hạn thanh toán tính bằng ngày (unit: 'ngày').\n"
    "- LATE_PENALTY_PCT_PER_DAY: mức phạt giao hàng trễ cho mỗi ngày trễ (unit BẮT BUỘC là '%', không ghi 'ngày').\n"
    "- LATE_PENALTY_CAP_PCT: tổng mức phạt giao hàng trễ tối đa / không quá (unit BẮT BUỘC là '%', không ghi 'ngày').\n"
    "- NOTICE_DAYS: số ngày thông báo bằng văn bản trước khi chấm dứt hợp đồng trước hạn (unit: 'ngày').\n\n"
    "QUY TẮC BẮT BUỘC:\n"
    "1. Chỉ rút các điều khoản thuộc đúng 10 loại trên. Nếu đoạn không chứa điều khoản nào thuộc 10 loại trên thì trả về {\"terms\": []}.\n"
    "2. Trường 'quote' PHẢI là chuỗi con NGUYÊN VĂN (chép chính xác từng ký tự từ đoạn văn bản, dài tối đa 200 ký tự) và PHẢI chứa con số 'value_num' (cùng 'min_qty' nếu là DISCOUNT_TIER).\n"
    "3. Trường 'value_num' là số theo chuẩn JSON (dùng dấu chấm cho thập phân, vd 0.5). Với đơn vị '%', ghi NGUYÊN số phần trăm như trong văn bản (vd 95% -> 95, 3% -> 3, 0,5% -> 0.5; KHÔNG chia cho 100).\n"
    "4. Nếu một đoạn chứa nhiều điều khoản (vd vừa có phạt mỗi ngày vừa có tổng mức phạt tối đa, hoặc nhiều bậc chiết khấu), xuất đầy đủ từng phần tử riêng trong mảng 'terms'.\n"
    "Ví dụ định dạng: với câu 'Thời gian giao hàng không quá 14 ngày', trả về "
    "{\"terms\": [{\"term_type\": \"LEAD_TIME_DAYS\", \"value_num\": 14, \"unit\": \"ngày\", \"quote\": \"Thời gian giao hàng không quá 14 ngày\"}]}."
)

EXTRACTION_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "term_type": {"type": "string", "enum": sorted(LLM_TERM_TYPES)},
                    "value_num": {"type": "number"},
                    "unit": {"type": "string", "enum": ["USD", "đv", "ngày", "%", "giờ"]},
                    "min_qty": {"type": ["integer", "null"]},
                    "quote": {"type": "string"},
                },
                "required": ["term_type", "value_num", "unit", "quote"],
            },
        }
    },
    "required": ["terms"],
}


def normalize_verbatim(text_val: str) -> str:
    """Chuẩn hóa NFC và gom khoảng trắng để kiểm tra quote nguyên văn (B2.3)."""
    s = unicodedata.normalize("NFC", text_val or "")
    return re.sub(r"\s+", " ", s).strip()


def normalize_unit(raw_unit: Any) -> str:
    """Chuẩn hóa đơn vị về 5 giá trị hợp lệ của bảng contract_terms."""
    u = unicodedata.normalize("NFC", str(raw_unit or "")).strip()
    low = u.lower()
    if low in ("usd", "$", "đô la mỹ", "do la my"):
        return "USD"
    if low in ("đv", "dv", "đơn vị", "don vi", "pcs"):
        return "đv"
    if low in ("ngày", "ngay", "days", "day"):
        return "ngày"
    if low in ("%", "phần trăm", "phan tram", "pct"):
        return "%"
    if low in ("giờ", "gio", "hours", "hour", "h"):
        return "giờ"
    return u


def _to_decimal(val: Any) -> Optional[Decimal]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val
    s = str(val).strip()
    if not s:
        return None
    # Chấp nhận số kiểu Việt Nam (0,5) hoặc chuẩn JSON (0.5)
    if re.match(r"^\d+,\d+$", s):
        s = s.replace(",", ".")
    elif re.match(r"^\d{1,3}(?:\.\d{3})+(?:,\d+)?$", s):
        s = s.replace(".", "").replace(",", ".")
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _fmt_num_note(val: Decimal) -> str:
    if val == val.to_integral_value():
        return format_vn_number(int(val), 0) or str(int(val))
    s = format(val.normalize(), "f")
    dec_places = len(s.split(".")[1]) if "." in s else 0
    return format_vn_number(float(val), min(dec_places, 2)) or s.replace(".", ",")


def value_in_quote(value_num: Any, quote: str) -> bool:
    """Kiểm tra value_num có xuất hiện trong quote theo cùng chuẩn hóa số như K2 (B2.3)."""
    dec = _to_decimal(value_num)
    if dec is None:
        return False
    target = _norm_num_token(format(dec, "f"))
    if not target:
        return False
    quote_norm = normalize_verbatim(quote)
    tokens = {_norm_num_token(m.group(0)) for m in _NUM_TOKEN_RE.finditer(quote_norm)}
    return target in tokens


def validate_extracted_term(
    item: Dict[str, Any],
    chunk_text: str,
    *,
    allow_price_ceiling: bool = False,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Kiểm tra bằng code một điều khoản rút được (B2.3).
    Trả về (cleaned_dict, None) nếu hợp lệ hoặc (None, reason) nếu bị loại.
    """
    if not isinstance(item, dict):
        return None, "invalid_item_type"

    term_type = str(item.get("term_type") or "").strip().upper()
    allowed_types = TERM_UNIT_MAP.keys() if allow_price_ceiling else LLM_TERM_TYPES
    if term_type not in allowed_types:
        return None, f"invalid_term_type:{term_type}"

    unit = normalize_unit(item.get("unit"))
    if unit not in TERM_UNIT_MAP[term_type]:
        return None, f"unit_mismatch:{term_type}:{unit}"

    val_dec = _to_decimal(item.get("value_num"))
    if val_dec is None or val_dec <= 0:
        return None, f"invalid_value_num:{item.get('value_num')}"

    min_qty: Optional[int] = None
    if term_type == "DISCOUNT_TIER":
        mq_dec = _to_decimal(item.get("min_qty"))
        if mq_dec is None or mq_dec <= 0 or mq_dec != mq_dec.to_integral_value():
            return None, f"invalid_min_qty:{item.get('min_qty')}"
        min_qty = int(mq_dec)

    raw_quote = str(item.get("quote") or item.get("source_quote") or "")
    quote_clean = normalize_verbatim(raw_quote)
    if not quote_clean:
        return None, "empty_quote"
    if len(quote_clean) > 200:
        return None, f"quote_too_long:{len(quote_clean)}"

    chunk_norm = normalize_verbatim(chunk_text)
    if quote_clean not in chunk_norm:
        return None, "quote_not_verbatim"

    if not value_in_quote(val_dec, quote_clean):
        return None, "value_not_in_quote"

    if min_qty is not None and not value_in_quote(min_qty, quote_clean):
        return None, "min_qty_not_in_quote"

    sku_code = str(item.get("sku_code") or "").strip().upper() or None
    store_code = str(item.get("store_code") or "").strip().upper() or None
    if term_type != "PRICE_CEILING":
        sku_code = None
        store_code = None

    return {
        "term_type": term_type,
        "sku_code": sku_code,
        "store_code": store_code,
        "min_qty": min_qty,
        "value_num": val_dec.normalize() if val_dec != val_dec.to_integral_value() else Decimal(int(val_dec)),
        "unit": unit,
        "source_quote": quote_clean,
    }, None


def parse_price_table_chunk(chunk: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Rút điều khoản PRICE_CEILING từ đoạn bảng Phụ lục 01 bằng quy tắc (B2.1)."""
    chunk_text = str(chunk.get("text") or "")
    out: List[Dict[str, Any]] = []
    for raw_line in chunk_text.splitlines():
        line = normalize_verbatim(raw_line)
        m = _PRICE_ROW_RE.match(line)
        if not m:
            continue
        sku_code, store_code, price_str = m.group(1).upper(), m.group(2).upper(), m.group(3)
        cleaned, err = validate_extracted_term(
            {
                "term_type": "PRICE_CEILING",
                "sku_code": sku_code,
                "store_code": store_code,
                "value_num": price_str,
                "unit": "USD",
                "quote": line[:200],
            },
            chunk_text,
            allow_price_ceiling=True,
        )
        if cleaned and err is None:
            cleaned["clause_no"] = str(chunk.get("clause_no") or "").strip() or "Phụ lục 01"
            cleaned["source_chunk_id"] = int(chunk["id"]) if chunk.get("id") is not None else None
            cleaned["extracted_by"] = "RULE"
            out.append(cleaned)
    return out


def select_llm_candidate_chunks(
    chunks: List[Dict[str, Any]],
    doc_type: str,
    target_clause_by_chunk: Dict[int, str],
    price_chunk_ids: set[int],
) -> List[Dict[str, Any]]:
    """
    Chọn đoạn gửi sang Qwen theo B2.2:
    - Bỏ các đoạn bảng giá trần đã xử lý bằng RULE.
    - Phụ lục sửa đổi: đưa các đoạn sửa đổi (trong contract_amendment_targets; nếu rỗng thì đưa mọi đoạn).
    - Hợp đồng đánh số chuẩn: chỉ đưa 2.3, 3.1, 4.1, 4.2, 5.1, 5.2, 6.1, 7.1, 8.2.
    - Hợp đồng đánh số khác mẫu: đưa mọi đoạn.
    """
    non_table = [
        ch for ch in chunks
        if (ch.get("id") not in price_chunk_ids) and "STT | Mã hàng | Cửa hàng" not in str(ch.get("text") or "")
    ]
    if str(doc_type or "").upper() == "AMENDMENT":
        if target_clause_by_chunk:
            targeted = [ch for ch in non_table if ch.get("id") in target_clause_by_chunk]
            if targeted:
                return targeted
        return non_table

    has_standard = any(str(ch.get("clause_no") or "").strip() in STANDARD_LLM_CLAUSES for ch in non_table)
    if has_standard:
        return [ch for ch in non_table if str(ch.get("clause_no") or "").strip() in STANDARD_LLM_CLAUSES]
    return non_table


def _ollama_chat_url() -> str:
    parsed = urlparse(config.OLLAMA_BASE_URL)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}/api/chat"
    return "http://localhost:11434/api/chat"


def _call_llm_extract_chunk(chunk_text: str) -> List[Dict[str, Any]]:
    """Gọi Ollama Qwen với JSON schema và temperature=0 để rút điều khoản từ 1 đoạn."""
    payload = {
        "model": config.LLM_MODEL,
        "stream": False,
        "format": EXTRACTION_JSON_SCHEMA,
        "options": {"temperature": 0},
        "messages": [
            {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
            {"role": "user", "content": f"Đoạn hợp đồng:\n{chunk_text}"},
        ],
    }
    resp = httpx.post(
        _ollama_chat_url(),
        json=payload,
        timeout=config.LLM_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    data = resp.json()
    content = ((data.get("message") or {}).get("content") or "").strip()
    if not content:
        return []
    parsed = json.loads(content)
    terms = parsed.get("terms") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    return [t for t in terms if isinstance(t, dict)]


def _resolve_clause_no_for_term(
    chunk: Dict[str, Any],
    doc_type: str,
    target_clause_by_chunk: Dict[int, str],
) -> Optional[str]:
    """B2.4: Với phụ lục sửa đổi, gắn clause_no là khoản bị sửa (target_clause_no)."""
    cid = chunk.get("id")
    if str(doc_type or "").upper() == "AMENDMENT":
        if cid is not None and int(cid) in target_clause_by_chunk:
            return target_clause_by_chunk[int(cid)]
        m = _AMEND_TARGET_RE.search(f"{chunk.get('clause_ref') or ''} {chunk.get('text') or ''}")
        if m:
            return m.group(1)
    cno = str(chunk.get("clause_no") or "").strip()
    return cno or (str(chunk.get("clause_ref") or "").strip() or None)


def _term_natural_key(term: Dict[str, Any]) -> Tuple[str, str, str, int]:
    return (
        str(term["term_type"]),
        str(term.get("sku_code") or ""),
        str(term.get("store_code") or ""),
        int(term.get("min_qty") or 0),
    )


def save_extracted_terms(contract_id: int, terms: List[Dict[str, Any]]) -> Dict[str, int]:
    """
    Lưu danh sách điều khoản đã qua kiểm tra vào contract_terms ở trạng thái PENDING (B2.5, B2.6).
    - Không đè điều khoản CONFIRMED.
    - Nếu giá trị mới khác bản CONFIRMED cùng khóa: tạo/cập nhật bản PENDING mới với
      note='khác giá trị đã xác nhận {x}'.
    """
    deduped: Dict[Tuple[str, str, str, int], Dict[str, Any]] = {}
    for t in terms:
        deduped[_term_natural_key(t)] = t

    saved_pending = 0
    skipped_confirmed = 0
    conflict_pending = 0

    with get_db() as db:
        existing_rows = db.execute(
            text(
                """SELECT id, term_type, sku_code, store_code, min_qty, value_num, unit, status, extracted_by
                   FROM contract_terms
                   WHERE contract_id = %(cid)s AND status <> 'REJECTED'"""
            ),
            {"cid": contract_id},
        ).cursor.fetchall()

        confirmed_by_key: Dict[Tuple[str, str, str, int], Dict[str, Any]] = {}
        pending_by_key: Dict[Tuple[str, str, str, int], Dict[str, Any]] = {}
        for r in existing_rows:
            k = (
                str(r["term_type"]),
                str(r["sku_code"] or ""),
                str(r["store_code"] or ""),
                int(r["min_qty"] or 0),
            )
            if r["status"] == "CONFIRMED":
                confirmed_by_key[k] = dict(r)
            elif r["status"] == "PENDING":
                pending_by_key[k] = dict(r)

        for k, t in deduped.items():
            new_val = Decimal(str(t["value_num"]))
            new_unit = str(t["unit"])
            conf = confirmed_by_key.get(k)
            pend = pending_by_key.get(k)

            if conf is not None:
                conf_val = Decimal(str(conf["value_num"]))
                if conf_val == new_val and str(conf["unit"]) == new_unit:
                    skipped_confirmed += 1
                    # Nếu trước đó có bản PENDING xung đột tự rút thì dọn bỏ vì đã trùng lại
                    if pend is not None and pend["extracted_by"] in ("RULE", "LLM"):
                        db.execute(
                            text("DELETE FROM contract_terms WHERE id = %(id)s"),
                            {"id": int(pend["id"])},
                        )
                    continue

                conflict_note = f"khác giá trị đã xác nhận {_fmt_num_note(conf_val)}"
                conflict_pending += 1
                if pend is not None:
                    db.execute(
                        text(
                            """UPDATE contract_terms
                               SET value_num = %(v)s, unit = %(u)s, clause_no = %(cno)s,
                                   source_chunk_id = %(sch)s, source_quote = %(q)s,
                                   extracted_by = %(eb)s, note = %(note)s, updated_at = now()
                               WHERE id = %(id)s"""
                        ),
                        {
                            "id": int(pend["id"]),
                            "v": new_val,
                            "u": new_unit,
                            "cno": t.get("clause_no"),
                            "sch": t.get("source_chunk_id"),
                            "q": t["source_quote"],
                            "eb": t["extracted_by"],
                            "note": conflict_note,
                        },
                    )
                else:
                    db.execute(
                        text(
                            """INSERT INTO contract_terms
                                 (contract_id, term_type, sku_code, store_code, min_qty,
                                  value_num, unit, clause_no, source_chunk_id, source_quote,
                                  extracted_by, status, note)
                               VALUES
                                 (%(cid)s, %(tt)s, %(sku)s, %(store)s, %(mq)s,
                                  %(v)s, %(u)s, %(cno)s, %(sch)s, %(q)s,
                                  %(eb)s, 'PENDING', %(note)s)"""
                        ),
                        {
                            "cid": contract_id,
                            "tt": t["term_type"],
                            "sku": t.get("sku_code"),
                            "store": t.get("store_code"),
                            "mq": t.get("min_qty"),
                            "v": new_val,
                            "u": new_unit,
                            "cno": t.get("clause_no"),
                            "sch": t.get("source_chunk_id"),
                            "q": t["source_quote"],
                            "eb": t["extracted_by"],
                            "note": conflict_note,
                        },
                    )
                continue

            saved_pending += 1
            if pend is not None:
                db.execute(
                    text(
                        """UPDATE contract_terms
                           SET value_num = %(v)s, unit = %(u)s, clause_no = %(cno)s,
                               source_chunk_id = %(sch)s, source_quote = %(q)s,
                               extracted_by = %(eb)s, note = NULL, updated_at = now()
                           WHERE id = %(id)s"""
                    ),
                    {
                        "id": int(pend["id"]),
                        "v": new_val,
                        "u": new_unit,
                        "cno": t.get("clause_no"),
                        "sch": t.get("source_chunk_id"),
                        "q": t["source_quote"],
                        "eb": t["extracted_by"],
                    },
                )
            else:
                db.execute(
                    text(
                        """INSERT INTO contract_terms
                             (contract_id, term_type, sku_code, store_code, min_qty,
                              value_num, unit, clause_no, source_chunk_id, source_quote,
                              extracted_by, status)
                           VALUES
                             (%(cid)s, %(tt)s, %(sku)s, %(store)s, %(mq)s,
                              %(v)s, %(u)s, %(cno)s, %(sch)s, %(q)s,
                              %(eb)s, 'PENDING')"""
                    ),
                    {
                        "cid": contract_id,
                        "tt": t["term_type"],
                        "sku": t.get("sku_code"),
                        "store": t.get("store_code"),
                        "mq": t.get("min_qty"),
                        "v": new_val,
                        "u": new_unit,
                        "cno": t.get("clause_no"),
                        "sch": t.get("source_chunk_id"),
                        "q": t["source_quote"],
                        "eb": t["extracted_by"],
                    },
                )

    return {
        "saved_pending": saved_pending,
        "skipped_confirmed": skipped_confirmed,
        "conflict_pending": conflict_pending,
    }


def extract_terms_for_contract(
    contract_id: int,
    *,
    use_llm: bool = True,
    save: bool = True,
) -> Dict[str, Any]:
    """Rút toàn bộ điều khoản (RULE + LLM) cho 1 hợp đồng hoặc phụ lục và lưu DB ở trạng thái PENDING."""
    t0 = time.perf_counter()
    c_rows = execute_sql(
        """SELECT id, contract_no, doc_type, ingest_status, archived_at
           FROM contracts WHERE id = %(cid)s""",
        {"cid": contract_id},
    )
    if not c_rows:
        return {"status": "NOT_FOUND", "contract_id": contract_id}
    c = c_rows[0]
    if c["archived_at"] is not None or c["ingest_status"] != "READY":
        return {"status": "SKIPPED", "contract_id": contract_id, "ingest_status": c["ingest_status"]}

    chunks = execute_sql(
        """SELECT id, ord, clause_ref, article_no, clause_no, heading, text
           FROM contract_chunks
           WHERE contract_id = %(cid)s
           ORDER BY ord ASC""",
        {"cid": contract_id},
    )

    target_clause_by_chunk: Dict[int, str] = {}
    if c["doc_type"] == "AMENDMENT":
        t_rows = execute_sql(
            """SELECT amendment_chunk_id, target_clause_no
               FROM contract_amendment_targets
               WHERE amendment_contract_id = %(cid)s""",
            {"cid": contract_id},
        )
        for tr in t_rows:
            target_clause_by_chunk[int(tr["amendment_chunk_id"])] = str(tr["target_clause_no"]).strip()

    rule_terms: List[Dict[str, Any]] = []
    price_chunk_ids: set[int] = set()
    for ch in chunks:
        pt = parse_price_table_chunk(ch)
        if pt:
            price_chunk_ids.add(int(ch["id"]))
            rule_terms.extend(pt)

    llm_terms: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    if use_llm:
        candidates = select_llm_candidate_chunks(
            chunks, c["doc_type"], target_clause_by_chunk, price_chunk_ids
        )
        for ch in candidates:
            chunk_text = str(ch.get("text") or "")
            try:
                raw_items = _call_llm_extract_chunk(chunk_text)
            except Exception as exc:
                logger.warning(
                    "Lỗi gọi Qwen rút điều khoản contract=%s chunk=%s: %s",
                    c["contract_no"],
                    ch.get("id"),
                    exc,
                )
                rejected.append({
                    "contract_no": c["contract_no"],
                    "chunk_id": int(ch["id"]),
                    "clause_no": ch.get("clause_no"),
                    "reason": f"llm_error:{exc}",
                })
                continue

            resolved_clause = _resolve_clause_no_for_term(ch, c["doc_type"], target_clause_by_chunk)
            for raw in raw_items:
                cleaned, err = validate_extracted_term(raw, chunk_text, allow_price_ceiling=False)
                if cleaned is None:
                    rejected.append({
                        "contract_no": c["contract_no"],
                        "chunk_id": int(ch["id"]),
                        "clause_no": resolved_clause,
                        "raw": raw,
                        "reason": err,
                    })
                    continue
                cleaned["clause_no"] = resolved_clause
                cleaned["source_chunk_id"] = int(ch["id"])
                cleaned["extracted_by"] = "LLM"
                llm_terms.append(cleaned)

    all_terms = rule_terms + llm_terms
    persist_stats = save_extracted_terms(contract_id, all_terms) if save else {
        "saved_pending": 0,
        "skipped_confirmed": 0,
        "conflict_pending": 0,
    }
    duration_ms = int((time.perf_counter() - t0) * 1000)

    logger.info(
        "Rút điều khoản %s (id=%s): RULE=%d, LLM=%d, rejected=%d, %d ms",
        c["contract_no"],
        contract_id,
        len(rule_terms),
        len(llm_terms),
        len(rejected),
        duration_ms,
    )
    return {
        "status": "OK",
        "contract_id": contract_id,
        "contract_no": c["contract_no"],
        "doc_type": c["doc_type"],
        "duration_ms": duration_ms,
        "rule_count": len(rule_terms),
        "llm_count": len(llm_terms),
        "rejected_count": len(rejected),
        "rejected": rejected,
        "terms": all_terms,
        **persist_stats,
    }


def extract_terms_if_ready(contract_id: int) -> Optional[Dict[str, Any]]:
    """Tác vụ nền chạy sau khi ingest_contract chuyển trạng thái READY (B2.6)."""
    try:
        return extract_terms_for_contract(contract_id, use_llm=True, save=True)
    except Exception as exc:
        logger.warning("Tác vụ rút điều khoản nền thất bại cho contract_id=%s: %s", contract_id, exc)
        return None


def query_rows(conn: Any, sql: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Thực thi câu lệnh SELECT trên conn (psycopg connection, DatabaseSession, hoặc None -> execute_sql)."""
    if conn is None:
        return execute_sql(sql, params)
    query, p = _format_sql_and_params(sql, params)
    raw_conn = conn.conn if hasattr(conn, "conn") else conn
    with raw_conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, p)
        return cur.fetchall() if cur.description else []


def get_supplier_effective_terms(
    supplier_id: int,
    as_of: Optional[dt.date] = None,
    *,
    conn: Any = None,
) -> Dict[str, Any]:
    """
    Trả về điều khoản ĐANG ÁP DỤNG cho nhà cung cấp tại ngày as_of (B3):
    - Chỉ lấy điều khoản status = 'CONFIRMED'.
    - Chỉ xét hợp đồng còn hiệu lực tại as_of (chưa archived, READY).
    - Phụ lục còn hiệu lực tại as_of thay thế điều khoản tương ứng của hợp đồng gốc.
    """
    ref_date = as_of or resolve_business_date()
    sup_rows = query_rows(
        conn,
        "SELECT id, code, name, category FROM suppliers WHERE id = %(sid)s",
        {"sid": supplier_id},
    )
    if not sup_rows:
        return {"supplier": None, "as_of": ref_date.isoformat(), "terms": []}
    sup = sup_rows[0]

    base_contracts = query_rows(
        conn,
        """SELECT id, contract_no, effective_from, effective_to
           FROM contracts
           WHERE supplier_id = %(sid)s
             AND doc_type = 'CONTRACT'
             AND archived_at IS NULL
             AND ingest_status = 'READY'
             AND effective_from <= %(as_of)s::date
             AND (effective_to IS NULL OR %(as_of)s::date <= effective_to)
           ORDER BY effective_from DESC, id DESC""",
        {"sid": supplier_id, "as_of": ref_date},
    )
    if not base_contracts:
        return {
            "supplier": {
                "id": int(sup["id"]),
                "code": sup["code"],
                "name": sup["name"],
                "category": sup["category"],
            },
            "as_of": ref_date.isoformat(),
            "active_contracts": [],
            "terms": [],
        }

    base_ids = [int(c["id"]) for c in base_contracts]
    base_terms_rows = query_rows(
        conn,
        """SELECT ct.id, ct.contract_id, c.contract_no, c.doc_type,
                  c.effective_from, c.effective_to,
                  ct.term_type, ct.sku_code, ct.store_code, ct.min_qty,
                  ct.value_num, ct.unit, ct.clause_no,
                  ct.source_chunk_id, ct.source_quote, ct.extracted_by,
                  ct.confirmed_by, ct.confirmed_at
           FROM contract_terms ct
           JOIN contracts c ON c.id = ct.contract_id
           WHERE ct.contract_id = ANY(%(cids)s)
             AND ct.status = 'CONFIRMED'
           ORDER BY c.effective_from ASC, ct.id ASC""",
        {"cids": base_ids},
    )

    amend_terms_rows = query_rows(
        conn,
        """SELECT ct.id, ct.contract_id, ac.contract_no, ac.doc_type,
                  ac.parent_contract_id,
                  ac.effective_from,
                  COALESCE(ac.effective_to, pc.effective_to) AS effective_to,
                  ct.term_type, ct.sku_code, ct.store_code, ct.min_qty,
                  ct.value_num, ct.unit, ct.clause_no,
                  ct.source_chunk_id, ct.source_quote, ct.extracted_by,
                  ct.confirmed_by, ct.confirmed_at
           FROM contract_terms ct
           JOIN contracts ac ON ac.id = ct.contract_id
           JOIN contracts pc ON pc.id = ac.parent_contract_id
           WHERE ac.doc_type = 'AMENDMENT'
             AND ac.parent_contract_id = ANY(%(cids)s)
             AND ac.archived_at IS NULL
             AND ac.ingest_status = 'READY'
             AND ac.effective_from <= %(as_of)s::date
             AND (COALESCE(ac.effective_to, pc.effective_to) IS NULL
                  OR %(as_of)s::date <= COALESCE(ac.effective_to, pc.effective_to))
             AND ct.status = 'CONFIRMED'
           ORDER BY ac.effective_from ASC, ac.id ASC, ct.id ASC""",
        {"cids": base_ids, "as_of": ref_date},
    )

    def _serialize_eff(r: Dict[str, Any], overridden: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        val = float(r["value_num"])
        return {
            "id": int(r["id"]),
            "contract_id": int(r["contract_id"]),
            "contract_no": r["contract_no"],
            "doc_type": r["doc_type"],
            "effective_from": r["effective_from"].isoformat() if r["effective_from"] else None,
            "effective_to": r["effective_to"].isoformat() if r["effective_to"] else None,
            "term_type": r["term_type"],
            "sku_code": r["sku_code"],
            "store_code": r["store_code"],
            "min_qty": int(r["min_qty"]) if r["min_qty"] is not None else None,
            "value_num": int(val) if val.is_integer() else val,
            "unit": r["unit"],
            "clause_no": r["clause_no"],
            "source_chunk_id": int(r["source_chunk_id"]) if r["source_chunk_id"] is not None else None,
            "source_quote": r["source_quote"],
            "overridden_from": overridden,
        }

    effective_map: Dict[Tuple[str, str, str, int], Dict[str, Any]] = {}
    for r in base_terms_rows:
        effective_map[_term_natural_key(r)] = _serialize_eff(r)

    for r in amend_terms_rows:
        k = _term_natural_key(r)
        prev = effective_map.get(k)
        overridden = (
            {
                "contract_id": prev["contract_id"],
                "contract_no": prev["contract_no"],
                "clause_no": prev["clause_no"],
                "value_num": prev["value_num"],
            }
            if prev is not None
            else None
        )
        effective_map[k] = _serialize_eff(r, overridden=overridden)

    terms_list = sorted(
        effective_map.values(),
        key=lambda t: (
            1 if t["term_type"] == "PRICE_CEILING" else 0,
            str(t.get("clause_no") or ""),
            t["term_type"],
            str(t.get("sku_code") or ""),
            str(t.get("store_code") or ""),
            int(t.get("min_qty") or 0),
        ),
    )

    return {
        "supplier": {
            "id": int(sup["id"]),
            "code": sup["code"],
            "name": sup["name"],
            "category": sup["category"],
        },
        "as_of": ref_date.isoformat(),
        "active_contracts": [
            {
                "id": int(c["id"]),
                "contract_no": c["contract_no"],
                "effective_from": c["effective_from"].isoformat() if c["effective_from"] else None,
                "effective_to": c["effective_to"].isoformat() if c["effective_to"] else None,
            }
            for c in base_contracts
        ],
        "terms": terms_list,
    }
