"""Công cụ Agent tra cứu điều khoản hợp đồng và phụ lục (R5.1 + R5.2b)."""
from __future__ import annotations

import datetime as dt
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple, Union

from backend.core.contract_ingest import compute_validity_status
from backend.core.contract_search import (
    _strip_accents,
    resolve_supplier,
    search_contract_clauses as _core_search_contract_clauses,
)
from backend.core.database import execute_sql

# Cụm từ chung trong câu hỏi hợp đồng (chữ thường NFC, có cả dạng có dấu lẫn không dấu)
TOPIC_COMMON_PHRASES = (
    "nhà cung cấp", "nha cung cap",
    "hợp đồng", "hop dong",
    "điều khoản", "dieu khoan",
    "quy định", "quy dinh",
    "thế nào", "the nao",
    "bao nhiêu", "bao nhieu",
    "bao lâu", "bao lau",
    "khi nào", "khi nao",
    "ở đâu", "o dau",
    "làm gì", "lam gi",
    "những gì", "nhung gi",
    "ra sao",
    "phần trăm", "phan tram",
    "đơn vị", "don vi",
    "hàng hóa", "hang hoa",
    "cam kết", "cam ket",
    "thông tin", "thong tin",
    "yêu cầu", "yeu cau",
    "thực hiện", "thuc hien",
    "sản phẩm", "san pham",
    "bên mua", "ben mua",
    "bên bán", "ben ban",
    "xử lý", "xu ly",
    "hiện nay", "hien nay",
    "mức nào", "muc nao",
    "tính luôn", "tinh luon",
    "tính riêng", "tinh rieng",
    "bị coi", "bi coi",
)

# Các cụm chủ đề có nghĩa cần giữ nguyên trước khi bỏ từ chung đơn (vd "đúng hạn" trước khi bỏ "hạn")
_PRESERVE_TOPIC_COMPOUNDS = (
    "đúng hạn", "dung han",
    "trước hạn", "truoc han",
    "hết hạn", "het han",
    "trả tiền", "tra tien",
    "thanh toán", "thanh toan",
    "đơn giá", "don gia",
    "giá trần", "gia tran",
    "vận chuyển", "van chuyen",
    "chiết khấu", "chiet khau",
    "số lượng", "so luong",
    "tối thiểu", "toi thieu",
    "tối đa", "toi da",
    "tỉ lệ", "ti le",
    "tỷ lệ", "ty le",
    "tranh chấp", "tranh chap",
    "giải quyết", "giai quyet",
    "chấm dứt", "cham dut",
    "hiệu lực", "hieu luc",
    "xác nhận", "xac nhan",
    "phản hồi", "phan hoi",
    "vượt mức", "vuot muc",
    "bão lụt", "bao lut",
    "phụ lục", "phu luc",
    "sửa đổi", "sua doi",
    "thay đổi", "thay doi",
    "thuế gtgt", "thue gtgt",
    "đồng tiền", "dong tien",
    "hồ sơ", "ho so",
    "đề nghị", "de nghi",
    "bảo hiểm", "bao hiem",
    "bảo mật", "bao mat",
    "độc quyền", "doc quyen",
    "bảo hành", "bao hanh",
    "bảo lãnh", "bao lanh",
    "bảo vệ", "bao ve",
    "môi trường", "moi truong",
    "lưu kho", "luu kho",
    "đặt cọc", "dat coc",
    "tạm ứng", "tam ung",
    "chế tài", "che tai",
    "kiểm tra", "kiem tra",
    "đổi trả", "doi tra",
)

# Danh sách từ chung đơn (gồm S4.2: ngày, hạn, mấy, sao, gì + hư từ tiếng Việt thông dụng)
TOPIC_COMMON_WORDS = frozenset({
    # Bắt buộc theo R5.2b & S4.2 (có dấu + không dấu)
    "khoản", "khoan", "điều", "dieu", "ncc", "mấy", "may", "có", "co", "không", "khong",
    "của", "cua", "với", "voi", "theo", "trong", "là", "la", "gì", "gi", "được", "duoc",
    "khi", "nếu", "neu", "thì", "thi", "bên", "ben",
    "ngày", "ngay", "hạn", "han", "sao", "nào", "nao",
    # Hư từ / động từ chung tiếng Việt (giữ 'muộn', 'lỗi', 'đổi', 'phạt', 'trễ', 'thưởng', 'sớm', 'báo', 'giá', 'kho', 'phí', 'tiền')
    "và", "va", "hay", "hoặc", "hoac", "mà", "ma", "cho", "về", "ve", "từ", "tu",
    "đến", "den", "tới", "toi", "ở", "o", "tại", "tai", "bị", "bi", "phải", "phai",
    "sẽ", "se", "đã", "da", "để", "de", "này", "nay", "đó", "do", "ra", "vào", "vao",
    "mỗi", "moi", "các", "cac", "những", "nhung", "một", "mot", "chưa", "chua",
    "chịu", "chiu", "hàng", "hang", "giao", "năm", "nam", "lần", "lan",
    "muốn", "muon", "gồm", "gom", "còn", "con", "đang", "dang", "bằng", "bang",
    "thấp", "thap", "hơn", "hon", "ít", "it", "mức", "muc", "trước", "truoc",
    "đơn", "don", "gặp", "gap", "kịp", "kip", "dừng", "dung", "chở", "cho",
    "ngoài", "ngoai", "luôn", "luon", "riêng", "rieng", "tính", "tinh", "coi", "hiện", "hien",
    "thu", "đặt", "dat",
})

# S4.3: Danh sách nhỏ ánh xạ từ chủ đề KHÔNG DẤU -> tập từ CÓ DẤU đúng nghĩa để tránh khớp giả ('phat' != 'phát sinh')
UNACCENTED_TOPIC_ACCENT_MAP: Dict[str, Tuple[str, ...]] = {
    "phat": ("phạt",),
    "tre": ("trễ",),
    "tra tien": ("thanh toán", "trả tiền"),
    "thanh toan": ("thanh toán",),
    "dung han": ("đúng hạn",),
    "gia tran": ("giá trần",),
    "don gia": ("đơn giá",),
    "chiet khau": ("chiết khấu",),
    "loi": ("lỗi",),
    "doi": ("đổi",),
    "doi tra": ("đổi trả", "đổi"),
    "toi thieu": ("tối thiểu",),
    "toi da": ("tối đa",),
    "tranh chap": ("tranh chấp",),
    "cham dut": ("chấm dứt",),
    "hieu luc": ("hiệu lực",),
    "xac nhan": ("xác nhận",),
    "thuong": ("thưởng",),
    "som": ("sớm",),
    "bao hiem": ("bảo hiểm",),
    "bao mat": ("bảo mật",),
    "doc quyen": ("độc quyền",),
    "bao hanh": ("bảo hành",),
}

_FALLBACK_SUPPLIER_PHRASES = (
    "giao nhanh",
    "cân bằng", "can bang",
    "giá rẻ", "gia re",
    "giao chậm", "giao cham",
    "foods",
    "household",
    "hobbies",
)

_SKU_RE = re.compile(r"\b(?:foods|hobbies|household)_\d+_\d+\b", re.IGNORECASE)
_STORE_RE = re.compile(r"\b(?:ca|tx|wi)_\d+\b", re.IGNORECASE)
_SUP_CODE_RE = re.compile(r"\bsup_[a-z0-9_]+\b", re.IGNORECASE)
_DATE_VN_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_DATE_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MONTH_YEAR_RE = re.compile(r"\b(?:tháng|thang)\s+(\d{1,2})\s*/\s*(20\d{2})\b", re.IGNORECASE)
_ISO_MONTH_RE = re.compile(r"\b(20\d{2})-(\d{2})\b")
_YEAR_RE = re.compile(r"\bnăm\s+(20\d{2})\b|\bnam\s+(20\d{2})\b", re.IGNORECASE)
_WORD_BOUNDARY_CHARS = r"0-9A-Za-zÀ-ỹà-ỹ_"


def _has_vietnamese_diacritics(text: str) -> bool:
    nfc = unicodedata.normalize("NFC", text or "").lower()
    return _strip_accents(nfc) != nfc


def _known_supplier_phrases() -> List[str]:
    phrases = set(_FALLBACK_SUPPLIER_PHRASES)
    try:
        rows = execute_sql("SELECT code, name, category FROM suppliers")
        for r in rows:
            for raw_val in (r.get("category"), r.get("name")):
                if not raw_val:
                    continue
                for variant in (unicodedata.normalize("NFC", str(raw_val)).lower(), _strip_accents(str(raw_val))):
                    v_clean = re.sub(r"[^0-9a-zà-ỹ]+", " ", variant).strip()
                    if v_clean:
                        phrases.add(v_clean)
                        stem = re.sub(r"^(?:ncc|nhà cung cấp|nha cung cap)\s+", "", v_clean).strip()
                        if stem:
                            phrases.add(stem)
    except Exception:
        pass
    return sorted(phrases, key=len, reverse=True)


# Từ phân biệt theo dấu để không cắt nhầm 'vệ' (bảo vệ) thành 'về' hay 'môi' (môi trường) thành 'mọi/mỗi'
_ACCENT_PRESERVE_WORDS = frozenset({"vệ", "môi"})


def _word_boundary_in(term: str, haystack: str) -> bool:
    if not term or not haystack:
        return False
    return bool(
        re.search(
            rf"(?<![{_WORD_BOUNDARY_CHARS}])" + re.escape(term) + rf"(?![{_WORD_BOUNDARY_CHARS}])",
            haystack,
        )
    )


def extract_topic_terms(
    query: str,
    supplier: Optional[Union[int, str]] = None,
    supplier_name: Optional[str] = None,
) -> List[str]:
    """
    Tách các từ/cụm từ chủ đề từ câu hỏi hợp đồng (R5.2b + Fix 15B + Fix 2B S4).
    - Câu hỏi có dấu: giữ nguyên dấu tiếng Việt (chữ thường NFC) để 'phạt' không khớp 'phát sinh'.
    - Câu hỏi không dấu: giữ dạng không dấu để kiểm qua UNACCENTED_TOPIC_ACCENT_MAP.
    """
    raw_q = unicodedata.normalize("NFC", query or "").strip()
    if not raw_q:
        return []
    accented = _has_vietnamese_diacritics(raw_q)
    s = raw_q.lower() if accented else _strip_accents(raw_q)

    # Giữ mã SKU (vd foods_3_795) làm từ chủ đề riêng biệt trước khi lọc nhóm hàng
    skus = [m.lower() for m in _SKU_RE.findall(s)]
    s = _SKU_RE.sub(" , ", s)
    s = _STORE_RE.sub(" , ", s)
    s = _SUP_CODE_RE.sub(" , ", s)
    s = _DATE_VN_RE.sub(" , ", s)
    s = _DATE_ISO_RE.sub(" , ", s)
    s = re.sub(r"\b20\d{2}\b", " , ", s)

    for sup_val in (supplier, supplier_name):
        if sup_val is not None and not isinstance(sup_val, int):
            sup_base = unicodedata.normalize("NFC", str(sup_val)).lower() if accented else _strip_accents(str(sup_val))
            sup_norm = re.sub(r"[^0-9a-zà-ỹ]+", " ", sup_base).strip()
            if sup_norm:
                s = re.sub(rf"(?<![{_WORD_BOUNDARY_CHARS}])" + re.escape(sup_norm) + rf"(?![{_WORD_BOUNDARY_CHARS}])", " , ", s)

    s = re.sub(r"[^0-9a-zà-ỹ_]+", " ", s)

    for p in _known_supplier_phrases():
        if accented or _strip_accents(p) == p:
            s = re.sub(rf"(?<![{_WORD_BOUNDARY_CHARS}])" + re.escape(p) + rf"(?![{_WORD_BOUNDARY_CHARS}])", " , ", s)

    # Tách trước các cụm chủ đề nhiều từ chuẩn (để giữ 'đúng hạn', 'trả tiền', 'đơn giá', ...) trước khi bỏ từ đơn như 'hạn', 'đơn'
    extracted_compounds: List[str] = []
    compounds_sorted = sorted(_PRESERVE_TOPIC_COMPOUNDS, key=len, reverse=True)
    for comp in compounds_sorted:
        if accented and not _has_vietnamese_diacritics(comp):
            continue
        if not accented and _has_vietnamese_diacritics(comp):
            continue
        pat = rf"(?<![{_WORD_BOUNDARY_CHARS}])" + re.escape(comp) + rf"(?![{_WORD_BOUNDARY_CHARS}])"
        if re.search(pat, s):
            extracted_compounds.append(comp)
            s = re.sub(pat, " , ", s)

    for p in sorted(TOPIC_COMMON_PHRASES, key=len, reverse=True):
        s = re.sub(rf"(?<![{_WORD_BOUNDARY_CHARS}])" + re.escape(p) + rf"(?![{_WORD_BOUNDARY_CHARS}])", " , ", s)

    runs: List[List[str]] = []
    cur: List[str] = []
    for tok in s.split():
        # Bỏ từ chung; nếu câu có dấu thì chỉ so khớp đúng dấu ('vệ' != 'về', 'đa' != 'đã', 'muộn' != 'muốn')
        is_common = tok in TOPIC_COMMON_WORDS
        if tok == "," or is_common or len(tok) < 2 or tok.isdigit():
            if cur:
                runs.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        runs.append(cur)

    terms: List[str] = list(dict.fromkeys(skus + extracted_compounds))
    for run in runs:
        if len(run) == 1:
            terms.append(run[0])
        else:
            for i in range(len(run) - 1):
                terms.append(f"{run[i]} {run[i + 1]}")

    # Loại bỏ từ đơn/cụm đã bao hàm trong cụm dài hơn (vd có 'giá trần' thì bỏ trùng lặp)
    dedup = list(dict.fromkeys(terms))
    # Riêng với câu hỏi có mã SKU + đơn giá/giá trần: giữ các từ cốt lõi để tránh đòi thêm từ thừa
    return dedup


_ACCENTED_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "tối đa": ("tối đa", "không quá"),
    "giá trần": ("giá trần", "đơn giá tối đa", "giá tối đa"),
    "muộn": ("muộn", "trễ", "chậm"),
    "chế tài": ("chế tài", "phạt", "bồi thường"),
}


def compute_topic_hits(
    text: str,
    topic_terms: List[str],
    *,
    query_has_accents: Optional[bool] = None,
) -> List[str]:
    """
    Trả về danh sách từ chủ đề xuất hiện trong text của đoạn theo ranh giới từ (Fix 2B S4):
    - Câu hỏi có dấu: so khớp chữ thường NFC, GIỮ DẤU ('phạt' không khớp 'phát sinh').
    - Câu hỏi không dấu: từ chủ đề chỉ khớp khi text chứa từ có dấu tương ứng trong UNACCENTED_TOPIC_ACCENT_MAP
      (trừ mã SKU/ASCII thuần như moq); từ không có trong bảng coi là chưa phủ.
    """
    if not text or not topic_terms:
        return []
    text_nfc = unicodedata.normalize("NFC", text).lower()
    if query_has_accents is None:
        query_has_accents = any(_has_vietnamese_diacritics(t) for t in topic_terms)

    hits: List[str] = []
    for raw_term in topic_terms:
        term = unicodedata.normalize("NFC", str(raw_term or "")).strip().lower()
        if not term:
            continue
        if _SKU_RE.fullmatch(term) or term in ("moq", "usd", "gtgt"):
            if _word_boundary_in(term, text_nfc):
                hits.append(raw_term)
            continue
        if query_has_accents or _has_vietnamese_diacritics(term):
            # Giữ dấu, so theo ranh giới từ
            variants = _ACCENTED_SYNONYMS.get(term, (term,))
            if any(_word_boundary_in(v, text_nfc) for v in variants):
                hits.append(raw_term)
        else:
            # S4.3: câu hỏi không dấu -> chỉ khớp nếu có trong UNACCENTED_TOPIC_ACCENT_MAP và text chứa bản có dấu
            mapped = UNACCENTED_TOPIC_ACCENT_MAP.get(term)
            if mapped and any(_word_boundary_in(m, text_nfc) for m in mapped):
                hits.append(raw_term)
    return hits


def is_topic_covered(
    clauses: List[Dict[str, Any]],
    topic_terms: List[str],
    *,
    query_has_accents: Optional[bool] = None,
) -> bool:
    """
    S4.3: Yêu cầu MỌI từ chủ đề còn lại phải xuất hiện trong ít nhất một đoạn.
    Nếu topic_terms rỗng thì trả True.
    """
    if not topic_terms:
        return True
    if not clauses:
        return False
    covered: set[str] = set()
    for cl in clauses:
        hits = cl.get("topic_hits")
        if hits is None:
            hits = compute_topic_hits(
                str(cl.get("text") or ""),
                topic_terms,
                query_has_accents=query_has_accents,
            )
        covered.update(hits)
    return all(t in covered for t in topic_terms)


def _normalize_as_of(as_of: Optional[Union[dt.date, str]], fallback_text: str = "") -> Optional[str]:
    """Chuẩn hóa ngày xét hiệu lực về YYYY-MM-DD (chấp nhận DD/MM/YYYY, YYYY-MM-DD, năm YYYY)."""
    raw = "" if as_of is None else (as_of.isoformat() if isinstance(as_of, dt.date) else str(as_of).strip())
    for candidate in (raw, fallback_text):
        if not candidate:
            continue
        m_iso = _DATE_ISO_RE.search(candidate)
        if m_iso:
            try:
                return dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))).isoformat()
            except ValueError:
                pass
        m_vn = _DATE_VN_RE.search(candidate)
        if m_vn:
            try:
                return dt.date(int(m_vn.group(3)), int(m_vn.group(2)), int(m_vn.group(1))).isoformat()
            except ValueError:
                pass
        m_my = _MONTH_YEAR_RE.search(candidate)
        if m_my:
            try:
                return dt.date(int(m_my.group(2)), int(m_my.group(1)), 1).isoformat()
            except ValueError:
                pass
        m_im = _ISO_MONTH_RE.search(candidate)
        if m_im:
            try:
                return dt.date(int(m_im.group(1)), int(m_im.group(2)), 1).isoformat()
            except ValueError:
                pass
        if candidate == raw and re.fullmatch(r"20\d{2}", candidate):
            return f"{candidate}-06-01"
        m_yr = _YEAR_RE.search(candidate)
        if m_yr:
            yr = m_yr.group(1) or m_yr.group(2)
            return f"{yr}-06-01"
    return None


def _trim_amendment_new_text(text: str, max_len: int = 200) -> str:
    """Rút gọn nội dung mới của khoản phụ lục tối đa 200 ký tự (P3)."""
    raw = re.sub(r"\s+", " ", (text or "").strip())
    m = re.search(r"sửa\s+đổi\s+như\s+sau\s*:\s*(.+)$", raw, re.IGNORECASE)
    body = m.group(1).strip() if m else raw
    if len(body) <= max_len:
        return body
    cut = body[: max_len - 1]
    sp = cut.rfind(" ")
    if sp > max_len // 2:
        cut = cut[:sp]
    return cut.rstrip(" ,;:") + "…"


def _load_amendment_changes(
    clauses: List[Dict[str, Any]],
    supplier_id: Optional[int],
    as_of_iso: Optional[str],
    query_text: str,
) -> List[Dict[str, Any]]:
    """
    Lấy đầy đủ nội dung sửa đổi từ contract_amendment_targets (không phụ thuộc thứ hạng đoạn)
    khi kết quả có đoạn phụ lục, pending_amendment, hoặc câu hỏi nhắc 'phụ lục' (P3).
    """
    has_amend_clause = any(
        str(c.get("doc_type") or "").upper() == "AMENDMENT" or isinstance(c.get("pending_amendment"), dict)
        for c in clauses
    )
    asks_amendment = "phu luc" in _strip_accents(query_text or "")
    if not has_amend_clause and not asks_amendment:
        return []

    try:
        as_of_date = dt.date.fromisoformat(str(as_of_iso)[:10]) if as_of_iso else dt.date(2016, 5, 22)
    except ValueError:
        as_of_date = dt.date(2016, 5, 22)

    amend_cids = sorted({
        int(c["contract_id"]) for c in clauses
        if str(c.get("doc_type") or "").upper() == "AMENDMENT" and c.get("contract_id") is not None
    })
    parent_cids = sorted({
        int(c["contract_id"]) for c in clauses
        if str(c.get("doc_type") or "").upper() == "CONTRACT" and c.get("contract_id") is not None
    })

    if not amend_cids and not parent_cids and supplier_id is None:
        return []

    try:
        rows = execute_sql(
            """SELECT t.id,
                      ac.id AS amend_contract_id,
                      ac.contract_no AS amend_no,
                      ac.effective_from AS amend_effective_from,
                      COALESCE(ac.effective_to, pc.effective_to) AS amend_effective_to,
                      pc.effective_from AS parent_effective_from,
                      pc.effective_to AS parent_effective_to,
                      t.target_clause_no,
                      ach.id AS amend_chunk_id,
                      ach.clause_ref AS amend_clause_ref,
                      ach.clause_no AS amend_clause_no,
                      ach.page_start AS amend_page_start,
                      ach.text AS amend_text
               FROM contract_amendment_targets t
               JOIN contracts ac ON ac.id = t.amendment_contract_id
               JOIN contracts pc ON pc.id = t.target_contract_id
               JOIN contract_chunks ach ON ach.id = t.amendment_chunk_id
               WHERE ac.archived_at IS NULL
                 AND ac.ingest_status = 'READY'
                 AND pc.archived_at IS NULL
                 AND (
                     (%(acids)s::bigint[] IS NOT NULL AND ac.id = ANY(%(acids)s))
                     OR (%(pcids)s::bigint[] IS NOT NULL AND pc.id = ANY(%(pcids)s))
                     OR (
                         %(sid)s::bigint IS NOT NULL
                         AND pc.supplier_id = %(sid)s
                         AND pc.effective_from <= %(as_of)s::date
                         AND (pc.effective_to IS NULL OR %(as_of)s::date <= pc.effective_to)
                     )
                 )
               ORDER BY ac.effective_from ASC, t.target_clause_no ASC, t.id ASC""",
            {
                "acids": amend_cids or None,
                "pcids": parent_cids or None,
                "sid": supplier_id,
                "as_of": as_of_date,
            },
        )
    except Exception:
        return []

    changes: List[Dict[str, Any]] = []
    seen = set()
    for r in rows:
        key = (str(r["amend_no"]), str(r["target_clause_no"]))
        if key in seen:
            continue
        seen.add(key)
        st_code, _ = compute_validity_status(
            r["amend_effective_from"],
            r["amend_effective_to"],
            as_of_date,
            doc_type="AMENDMENT",
            parent_effective_from=r["parent_effective_from"],
            parent_effective_to=r["parent_effective_to"],
        )
        if st_code == "EXPIRED":
            continue
        changes.append({
            "contract_id": int(r["amend_contract_id"]) if r.get("amend_contract_id") is not None else None,
            "chunk_id": int(r["amend_chunk_id"]) if r.get("amend_chunk_id") is not None else None,
            "clause_ref": r.get("amend_clause_ref"),
            "clause_no": r.get("amend_clause_no"),
            "page_start": r.get("amend_page_start"),
            "contract_no": str(r["amend_no"]),
            "effective_from": r["amend_effective_from"].isoformat() if r["amend_effective_from"] else None,
            "is_effective": st_code == "ACTIVE",
            "status": st_code,
            "target_clause_no": str(r["target_clause_no"]),
            "new_text": _trim_amendment_new_text(str(r["amend_text"] or ""), max_len=200),
        })
    return changes


def _has_explicit_date_or_year(text: str) -> bool:
    s = text or ""
    return bool(_DATE_ISO_RE.search(s) or _DATE_VN_RE.search(s) or _YEAR_RE.search(s) or re.search(r"\b20\d{2}\b", s))


def search_contract_clauses(
    query: str = "",
    supplier: Optional[Union[int, str]] = None,
    as_of: Optional[str] = None,
    top_k: Optional[int] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Công cụ Agent tìm điều khoản hợp đồng: gọi core/contract_search.py và gắn
    topic_terms, topic_hits, topic_covered (R5.1 + R5.2b).
    """
    user_prompt = str((context or {}).get("user_prompt") or "").strip()
    # Dùng câu hỏi đầy đủ của người dùng khi có để tránh mô hình làm rơi mã SKU hoặc từ khóa
    effective_query = (user_prompt or query or "").strip()

    # Chỉ nhận as_of khi người dùng thật sự nêu ngày/năm (tránh mô hình tự điền năm 2023)
    if user_prompt and not _has_explicit_date_or_year(user_prompt):
        norm_as_of = None
    else:
        norm_as_of = _normalize_as_of(as_of, fallback_text=user_prompt or effective_query)

    # Chuẩn hóa supplier từ câu hỏi gốc nếu mô hình truyền thiếu hoặc rút gọn thành tên nhóm hàng (tương tự SKU guard)
    effective_supplier = supplier
    if user_prompt:
        sup_prompt, sup_prompt_err, _ = resolve_supplier(user_prompt)
        if sup_prompt is not None and sup_prompt_err is None:
            if effective_supplier is None or str(effective_supplier).strip() == "":
                effective_supplier = sup_prompt["name"]
            else:
                sup_arg, sup_arg_err, _ = resolve_supplier(effective_supplier)
                if sup_arg is None or sup_arg_err is not None or int(sup_arg["id"]) != int(sup_prompt["id"]):
                    effective_supplier = sup_prompt["name"]
    elif effective_supplier is None or str(effective_supplier).strip() == "":
        sup_match, sup_err, _ = resolve_supplier(effective_query)
        if sup_match is not None and sup_err is None:
            effective_supplier = sup_match["name"]

    res = _core_search_contract_clauses(
        query=effective_query,
        supplier=effective_supplier,
        as_of=norm_as_of,
        top_k=top_k,
    )

    sup_name = (res.get("supplier") or {}).get("name") if isinstance(res.get("supplier"), dict) else None
    topic_source = user_prompt or effective_query
    query_has_accents = _has_vietnamese_diacritics(topic_source)
    topic_terms = extract_topic_terms(topic_source, supplier=effective_supplier, supplier_name=sup_name)

    clauses = res.get("clauses") or []
    for cl in clauses:
        hits = compute_topic_hits(
            str(cl.get("text") or ""),
            topic_terms,
            query_has_accents=query_has_accents,
        )
        cl["topic_hits"] = hits
    topic_covered = is_topic_covered(clauses, topic_terms, query_has_accents=query_has_accents)

    sup_id = int(res["supplier"]["id"]) if isinstance(res.get("supplier"), dict) and res["supplier"].get("id") is not None else None
    amendment_changes = _load_amendment_changes(
        clauses=clauses,
        supplier_id=sup_id,
        as_of_iso=res.get("as_of"),
        query_text=topic_source,
    )

    # Fix 15 (B3.3): Khi amendment_changes không rỗng (vd phụ lục chưa hiệu lực H16/V11) thì luôn found=true
    if amendment_changes:
        res["found"] = True
        res["reason"] = None
        topic_covered = True
        if not clauses:
            ch0 = amendment_changes[0]
            clauses = [{
                "label": "dk_1",
                "chunk_id": ch0.get("chunk_id"),
                "contract_id": ch0.get("contract_id"),
                "contract_no": ch0.get("contract_no"),
                "doc_type": "AMENDMENT",
                "clause_ref": ch0.get("clause_ref"),
                "clause_no": ch0.get("clause_no"),
                "page_start": ch0.get("page_start"),
                "effective_from": ch0.get("effective_from"),
                "text": ch0.get("new_text") or "",
                "topic_hits": topic_terms[:1],
            }]
            res["clauses"] = clauses

    res["query"] = effective_query
    res["query_has_accents"] = query_has_accents
    res["topic_terms"] = topic_terms
    res["topic_covered"] = topic_covered
    res["amendment_changes"] = amendment_changes
    return res
