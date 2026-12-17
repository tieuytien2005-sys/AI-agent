"""Công cụ Agent tra cứu điều khoản hợp đồng và phụ lục (R5.1 + R5.2b)."""
from __future__ import annotations

import datetime as dt
import re
import time
import unicodedata
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

import backend.core.config as config
from backend.core.business_date import resolve_business_date
from backend.core.contract_ingest import compute_validity_status
from backend.core.contract_search import (
    _get_latest_contract_for_supplier,
    _query_mentions_unknown_supplier,
    _strip_accents,
    resolve_supplier,
    search_contract_clauses as _core_search_contract_clauses,
)
from backend.core.database import execute_sql

# Hằng số ngưỡng sắp hết hạn hợp đồng cho E3 (ngày)
CONTRACT_EXPIRING_SOON_DAYS = 90

# Cụm từ chung trong câu hỏi hợp đồng (chữ thường NFC, có cả dạng có dấu lẫn không dấu)
TOPIC_COMMON_PHRASES = (
    "nhà cung cấp", "nha cung cap",
    "hợp đồng", "hop dong",
    "điều khoản", "dieu khoan",
    "quy định", "quy dinh",
    "như thế nào", "nhu the nao",
    "như nào", "nhu nao",
    "thế nào", "the nao",
    "là gì", "la gi",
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
    # 4G (G1.1): Giữ cụm điều khoản nhiều từ chứa từ chung trước khi bỏ từ chung đơn (7 cặp = 14 cụm <= 15)
    "thời hạn giao hàng", "thoi han giao hang",
    "thời gian giao hàng", "thoi gian giao hang",
    "giao hàng", "giao hang",
    "giao trễ", "giao tre",
    "giao chậm", "giao cham",
    "thời hạn", "thoi han",
    "thời gian", "thoi gian",
)

# 4G (G1.1/G1.3): Chuẩn hóa cụm ghép về khái niệm chính và đánh dấu cụm bổ nghĩa thời gian chung
_PRESERVE_COMPOUND_CANONICAL: Dict[str, str] = {
    "thời hạn giao hàng": "giao hàng",
    "thoi han giao hang": "giao hang",
    "thời gian giao hàng": "giao hàng",
    "thoi gian giao hang": "giao hang",
    "giao chậm": "giao trễ",
    "giao cham": "giao tre",
}
_TEMPORAL_MODIFIER_COMPOUNDS = frozenset({"thời hạn", "thoi han", "thời gian", "thoi gian"})

# Danh sách từ chung đơn (gồm S4.2: ngày, hạn, mấy, sao, gì + hư từ tiếng Việt thông dụng)
TOPIC_COMMON_WORDS = frozenset({
    # Bắt buộc theo R5.2b & S4.2 (có dấu + không dấu)
    "khoản", "khoan", "điều", "dieu", "ncc", "mấy", "may", "có", "co", "không", "khong",
    "của", "cua", "với", "voi", "theo", "trong", "là", "la", "gì", "gi", "được", "duoc",
    "khi", "nếu", "neu", "thì", "thi", "bên", "ben",
    "ngày", "ngay", "hạn", "han", "sao", "nào", "nao",
    # 4G (G1.2): Hư từ đuôi câu hỏi không mang nghĩa điều khoản
    "như", "nhu", "vậy", "vay", "nhỉ", "nhi", "nhé", "nhe",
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
    "giao hang": ("giao hàng",),
    "giao tre": ("giao trễ",),
    "giao cham": ("giao trễ", "giao chậm"),
}

_FALLBACK_SUPPLIER_PHRASES = (
    "giao nhanh",
    "cân bằng", "can bang",
    "giá rẻ", "gia re",
    "ncc giao chậm", "ncc giao cham",
    "nhà cung cấp giao chậm", "nha cung cap giao cham",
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

# 4E (E1): Cache danh sách số hợp đồng chưa lưu trữ từ DB, tự làm mới khi kho đổi
_known_contracts_cache_key: Optional[Tuple[str, int, int]] = None
_known_contracts_cache_val: Optional[List[Dict[str, Any]]] = None

_UNKNOWN_CONTRACT_DELIM_RE = re.compile(
    rf"(?<![{_WORD_BOUNDARY_CHARS}])(?:PL[-/\s]+S[ĐD]\d+[-/\s]+)?H[ĐD][-/\s]*20\d{{2}}[-/][A-Za-z0-9]+(?:[-/][A-Za-z0-9]+)*(?![{_WORD_BOUNDARY_CHARS}])",
    re.IGNORECASE,
)
_UNKNOWN_CONTRACT_SPACE_RE = re.compile(
    rf"(?<![{_WORD_BOUNDARY_CHARS}])(?:PL\s+S[ĐD]\d+\s+)?H[ĐD]\s+20\d{{2}}\s+([A-Za-z0-9]+)(?:\s+([A-Za-z0-9]+))?(?![{_WORD_BOUNDARY_CHARS}])",
    re.IGNORECASE,
)
_NON_CODE_TAIL_WORDS = frozenset({
    "quy", "dinh", "cua", "co", "khong", "gom", "la", "bao", "nhieu", "the", "nao",
    "phat", "giao", "thanh", "toan", "het", "han", "con", "hieu", "luc", "dieu",
    "khoan", "phu", "va", "hay", "hoac", "voi", "cho", "trong", "tai", "tu", "den",
})


def clear_known_contracts_cache() -> None:
    """Xóa bộ nhớ đệm danh sách hợp đồng (dùng trong test hoặc khi đổi DB)."""
    global _known_contracts_cache_key, _known_contracts_cache_val
    _known_contracts_cache_key = None
    _known_contracts_cache_val = None


def _compile_contract_no_pattern(contract_no: str) -> re.Pattern[str]:
    """Tạo regex khớp số hợp đồng chịu biến thể HĐ/HD, hoa/thường và dấu '-', '/', khoảng trắng."""
    nfc = unicodedata.normalize("NFC", str(contract_no or "")).strip()
    tokens = re.findall(r"[0-9A-Za-zÀ-ỹà-ỹ]+", nfc)
    parts: List[str] = []
    for tok in tokens:
        buf: List[str] = []
        for ch in tok:
            low = ch.lower()
            if low == "đ":
                buf.append("[dđ]")
            else:
                buf.append(re.escape(low))
        parts.append("".join(buf))
    body = r"[\s/\-_]+".join(parts)
    return re.compile(rf"(?<![{_WORD_BOUNDARY_CHARS}]){body}(?![{_WORD_BOUNDARY_CHARS}])", re.IGNORECASE)


def _decorate_contracts(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for r in rows:
        cno = str(r.get("contract_no") or "").strip()
        if not cno:
            continue
        item = dict(r)
        item["contract_no"] = cno
        item["_pattern"] = _compile_contract_no_pattern(cno)
        items.append(item)
    # Ưu tiên số dài nhất để phụ lục (chứa số HĐ gốc) luôn khớp trước HĐ gốc
    items.sort(key=lambda x: (-len(x["contract_no"]), int(x.get("id") or 0)))
    return items


def get_known_contracts() -> List[Dict[str, Any]]:
    """Nạp và lưu đệm danh sách hợp đồng chưa lưu trữ từ DB; tự làm mới khi bảng contracts thay đổi."""
    global _known_contracts_cache_key, _known_contracts_cache_val
    try:
        fp = execute_sql(
            "SELECT COUNT(*) AS cnt, COALESCE(MAX(id), 0) AS max_id FROM contracts WHERE archived_at IS NULL"
        )
        if not fp:
            return []
        key = (str(config.DATABASE_URL), int(fp[0]["cnt"]), int(fp[0]["max_id"]))
        if _known_contracts_cache_key == key and _known_contracts_cache_val is not None:
            return _known_contracts_cache_val
        if key[1] == 0:
            _known_contracts_cache_key = key
            _known_contracts_cache_val = []
            return []
        rows = execute_sql(
            """SELECT c.id, c.contract_no, c.doc_type, c.parent_contract_id,
                      c.supplier_id, s.code AS supplier_code, s.name AS supplier_name,
                      c.effective_from, c.effective_to, c.ingest_status
               FROM contracts c
               JOIN suppliers s ON s.id = c.supplier_id
               WHERE c.archived_at IS NULL
               ORDER BY LENGTH(c.contract_no) DESC, c.id ASC"""
        )
        decorated = _decorate_contracts(rows)
        _known_contracts_cache_key = key
        _known_contracts_cache_val = decorated
        return decorated
    except Exception:
        return []


def _extract_unknown_contract_candidate(text: str) -> Optional[str]:
    nfc = unicodedata.normalize("NFC", text or "")
    m = _UNKNOWN_CONTRACT_DELIM_RE.search(nfc)
    if m:
        return m.group(0).strip()
    m2 = _UNKNOWN_CONTRACT_SPACE_RE.search(nfc)
    if m2:
        t1 = _strip_accents(m2.group(1) or "")
        t2 = _strip_accents(m2.group(2) or "")
        if t1 and t1 not in _NON_CODE_TAIL_WORDS:
            if t2 and t2 in _NON_CODE_TAIL_WORDS:
                return nfc[m2.start() : m2.end(1)].strip()
            return m2.group(0).strip()
    return None


def find_contract_in_text(
    text: str,
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Nhận diện số hợp đồng trong câu hỏi (E1):
    Trả về (matched_contract, unknown_contract_no).
    """
    nfc = unicodedata.normalize("NFC", text or "").strip()
    if not nfc:
        return None, None
    contracts = _decorate_contracts(known_contracts) if known_contracts is not None else get_known_contracts()
    for c in contracts:
        pat = c.get("_pattern") or _compile_contract_no_pattern(c["contract_no"])
        if pat.search(nfc):
            return c, None
    unknown = _extract_unknown_contract_candidate(nfc)
    return None, unknown


def strip_contract_numbers(
    text: str,
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Loại bỏ số hợp đồng (đã biết hoặc ứng viên) khỏi văn bản trước khi tách chủ đề / kiểm ngày (E1, E4)."""
    s = unicodedata.normalize("NFC", text or "")
    if not s:
        return s
    contracts = _decorate_contracts(known_contracts) if known_contracts is not None else get_known_contracts()
    for c in contracts:
        pat = c.get("_pattern") or _compile_contract_no_pattern(c["contract_no"])
        s = pat.sub(" , ", s)
    s = _UNKNOWN_CONTRACT_DELIM_RE.sub(" , ", s)
    m2 = _UNKNOWN_CONTRACT_SPACE_RE.search(s)
    if m2:
        t1 = _strip_accents(m2.group(1) or "")
        if t1 and t1 not in _NON_CODE_TAIL_WORDS:
            end_pos = m2.end(1) if (_strip_accents(m2.group(2) or "") in _NON_CODE_TAIL_WORDS) else m2.end()
            s = s[: m2.start()] + " , " + s[end_pos:]
    return s


def _has_vietnamese_diacritics(text: str) -> bool:
    nfc = re.sub(r"\s+", " ", unicodedata.normalize("NFC", text or "").lower()).strip()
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
                        if stem and stem not in ("giao chậm", "giao cham"):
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
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """
    Tách các từ/cụm từ chủ đề từ câu hỏi hợp đồng (R5.2b + Fix 15B + Fix 2B S4 + 4E E1).
    - Loại số hợp đồng khỏi câu trước khi tách chủ đề để không cắt từ từ mã hợp đồng.
    - Câu hỏi có dấu: giữ nguyên dấu tiếng Việt (chữ thường NFC) để 'phạt' không khớp 'phát sinh'.
    - Câu hỏi không dấu: giữ dạng không dấu để kiểm qua UNACCENTED_TOPIC_ACCENT_MAP.
    """
    raw_q = unicodedata.normalize("NFC", query or "").strip()
    if not raw_q:
        return []
    # E1.2: loại số hợp đồng trước khi kiểm dấu và tách từ chủ đề
    stripped_q = strip_contract_numbers(raw_q, known_contracts=known_contracts)
    accented = _has_vietnamese_diacritics(stripped_q)
    s = stripped_q.lower() if accented else _strip_accents(stripped_q)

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
    temporal_modifiers: List[str] = []
    compounds_sorted = sorted(_PRESERVE_TOPIC_COMPOUNDS, key=len, reverse=True)
    for comp in compounds_sorted:
        if accented and not _has_vietnamese_diacritics(comp):
            continue
        if not accented and _has_vietnamese_diacritics(comp):
            continue
        # Không tách 'giao hàng' khi đứng ngay trước 'lỗi' ('giao hàng lỗi' mang nghĩa chủ đề hàng lỗi)
        extra_la = r"(?!\s+(?:lỗi|loi)(?![0-9A-Za-zÀ-ỹà-ỹ_]))" if comp in ("giao hàng", "giao hang") else ""
        pat = rf"(?<![{_WORD_BOUNDARY_CHARS}])" + re.escape(comp) + rf"(?![{_WORD_BOUNDARY_CHARS}]){extra_la}"
        if re.search(pat, s):
            canon = _PRESERVE_COMPOUND_CANONICAL.get(comp, comp)
            if canon in _TEMPORAL_MODIFIER_COMPOUNDS:
                temporal_modifiers.append(canon)
            else:
                extracted_compounds.append(canon)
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
    # 4G (G1.3): Chỉ giữ cụm bổ nghĩa thời gian ('thời hạn', 'thời gian') khi câu không có từ chủ đề chính nào khác
    if not dedup and temporal_modifiers:
        dedup = list(dict.fromkeys(temporal_modifiers))
    # Riêng với câu hỏi có mã SKU + đơn giá/giá trần: giữ các từ cốt lõi để tránh đòi thêm từ thừa
    return dedup


def _split_coordinated_subqueries(
    query: str,
    supplier: Optional[Union[int, str]] = None,
    supplier_name: Optional[str] = None,
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> List[Tuple[str, List[str]]]:
    """4G (G1.4): Tách câu nối bằng 'và'/'va' thành danh sách (vế_truy_vấn, từ_chủ_đề_vế)."""
    raw = unicodedata.normalize("NFC", query or "").strip()
    if not raw or not re.search(r"\b(?:và|va)\b", raw, re.IGNORECASE):
        return []
    parts = [p.strip() for p in re.split(r"\b(?:và|va)\b", raw, flags=re.IGNORECASE) if p.strip()]
    if len(parts) < 2:
        return []
    pairs: List[Tuple[str, List[str]]] = []
    seen_sets: List[frozenset[str]] = []
    for part in parts:
        p_terms = extract_topic_terms(
            part,
            supplier=supplier,
            supplier_name=supplier_name,
            known_contracts=known_contracts,
        )
        if not p_terms:
            continue
        gs = frozenset(p_terms)
        if gs not in seen_sets:
            seen_sets.append(gs)
            clean_part = re.sub(
                r"\s+",
                " ",
                strip_contract_numbers(part, known_contracts=known_contracts).replace(",", " "),
            ).strip()
            pairs.append((clean_part or " ".join(p_terms), p_terms))
    return pairs if len(pairs) >= 2 else []


def split_coordinated_subtopics(
    query: str,
    supplier: Optional[Union[int, str]] = None,
    supplier_name: Optional[str] = None,
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> List[List[str]]:
    """4G (G1.4): Tách các ý nối bằng 'và'/'va' khi cả hai vế đều có từ chủ đề riêng biệt."""
    return [grp for _, grp in _split_coordinated_subqueries(query, supplier=supplier, supplier_name=supplier_name, known_contracts=known_contracts)]


# 4D-1 (D2): Nhóm khái niệm cốt lõi gắn với chủ đề điều khoản (cố định, không phụ thuộc câu hỏi)
CORE_CLAUSE_CONCEPTS: frozenset[str] = frozenset({
    "phạt",
    "thanh toán",
    "giao hàng",
    "tối thiểu",
    "tối đa",
    "đổi",
    "đổi trả",
    "lỗi",
    "trễ",
    "chiết khấu",
    "giá trần",
    "đơn giá",
    "hiệu lực",
    "chấm dứt",
    "trước hạn",
    "bất khả kháng",
    "tranh chấp",
    "vận chuyển",
    "thuế",
    "thuế gtgt",
    "xác nhận",
    "moq",
})

# 4D-1 (D2): Bảng đồng nghĩa phổ thông theo khái niệm (20 mục <= 20, dùng chung có dấu & không dấu)
CONCEPT_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "sớm": ("sớm", "trước hạn"),
    "trước hạn": ("trước hạn", "sớm"),
    "dừng": ("dừng", "chấm dứt", "tạm ngừng"),
    "trả tiền": ("trả tiền", "thanh toán"),
    "thanh toán": ("thanh toán", "trả tiền"),
    "tiền phạt": ("tiền phạt", "phạt"),
    "chế tài": ("chế tài", "phạt", "bồi thường"),
    "muộn": ("muộn", "trễ", "chậm"),
    "chậm": ("chậm", "trễ", "muộn"),
    "trễ": ("trễ", "muộn", "chậm"),
    "giảm giá": ("giảm giá", "chiết khấu"),
    "chiết khấu": ("chiết khấu", "giảm giá"),
    "tối thiểu": ("tối thiểu", "moq"),
    "moq": ("moq", "tối thiểu"),
    "tối đa": ("tối đa", "không quá"),
    "giá trần": ("giá trần", "đơn giá tối đa", "giá tối đa"),
    "đổi trả": ("đổi trả", "đổi"),
    "hết hạn": ("hết hạn", "hết hiệu lực"),
    "dưới": ("dưới", "thấp hơn"),
    "kiểm tra": ("kiểm tra", "kiểm đếm"),
}

_UNACC_CONCEPT_SYNONYMS: Dict[str, Tuple[str, ...]] = {}
for _k, _vals in CONCEPT_SYNONYMS.items():
    _uk = _strip_accents(_k)
    _UNACC_CONCEPT_SYNONYMS[_uk] = tuple(dict.fromkeys(_UNACC_CONCEPT_SYNONYMS.get(_uk, ()) + _vals))

_CORE_CONCEPTS_UNACC: frozenset[str] = frozenset(_strip_accents(c) for c in CORE_CLAUSE_CONCEPTS)
_KNOWN_CONCEPT_UNITS_ACC: frozenset[str] = frozenset(CORE_CLAUSE_CONCEPTS | set(CONCEPT_SYNONYMS.keys()))
_KNOWN_CONCEPT_UNITS_UNACC: frozenset[str] = frozenset(_strip_accents(u) for u in _KNOWN_CONCEPT_UNITS_ACC)

_CORPUS_TOKEN_RE = re.compile(r"[0-9a-zà-ỹ_]+")
_corpus_stats_cache_key: Optional[Tuple[str, int, int]] = None
_corpus_stats_cache_val: Optional[Dict[str, Any]] = None


def clear_corpus_topic_stats_cache() -> None:
    """Xóa cache thống kê DF/mơ hồ của kho điều khoản (dùng trong test hoặc sau khi nạp hợp đồng)."""
    global _corpus_stats_cache_key, _corpus_stats_cache_val
    _corpus_stats_cache_key = None
    _corpus_stats_cache_val = None


def build_corpus_topic_stats(texts: Iterable[str]) -> Dict[str, Any]:
    """
    Tính DF (document frequency) cho từ đơn và cụm 2–3 từ cùng tập từ không dấu mơ hồ
    (một dạng không dấu ứng với >= 2 dạng có dấu khác nhau trong kho).
    """
    acc_df: Dict[str, int] = defaultdict(int)
    unacc_df: Dict[str, int] = defaultdict(int)
    unacc_word_forms: Dict[str, set[str]] = defaultdict(set)
    unacc_bigram_forms: Dict[str, set[str]] = defaultdict(set)

    for raw in texts:
        nfc = unicodedata.normalize("NFC", str(raw or "")).lower()
        toks = _CORPUS_TOKEN_RE.findall(nfc)
        if not toks:
            continue
        seen_acc: set[str] = set()
        seen_unacc: set[str] = set()
        for t in toks:
            if len(t) < 2 or t.isdigit():
                continue
            seen_acc.add(t)
            u = _strip_accents(t)
            seen_unacc.add(u)
            unacc_word_forms[u].add(t)
        for i in range(len(toks) - 1):
            bg = f"{toks[i]} {toks[i + 1]}"
            seen_acc.add(bg)
            ubg = _strip_accents(bg)
            seen_unacc.add(ubg)
            unacc_bigram_forms[ubg].add(bg)
        for i in range(len(toks) - 2):
            tg = f"{toks[i]} {toks[i + 1]} {toks[i + 2]}"
            seen_acc.add(tg)
            seen_unacc.add(_strip_accents(tg))
        for item in seen_acc:
            acc_df[item] += 1
        for item in seen_unacc:
            unacc_df[item] += 1

    return {
        "acc_df": dict(acc_df),
        "unacc_df": dict(unacc_df),
        "unacc_word_forms": {k: frozenset(v) for k, v in unacc_word_forms.items()},
        "unacc_bigram_forms": {k: frozenset(v) for k, v in unacc_bigram_forms.items()},
        "ambiguous_words": frozenset(k for k, v in unacc_word_forms.items() if len(v) > 1),
        "ambiguous_bigrams": frozenset(k for k, v in unacc_bigram_forms.items() if len(v) > 1),
    }


def get_corpus_topic_stats() -> Optional[Dict[str, Any]]:
    """Nạp và lưu đệm thống kê DF/từ mơ hồ trên toàn bộ đoạn hợp đồng READY; tự làm mới khi kho đổi."""
    global _corpus_stats_cache_key, _corpus_stats_cache_val
    try:
        fp_rows = execute_sql(
            """SELECT COUNT(*) AS cnt, COALESCE(MAX(cc.id), 0) AS max_id
               FROM contract_chunks cc
               JOIN contracts c ON c.id = cc.contract_id
               WHERE c.archived_at IS NULL AND c.ingest_status = 'READY'"""
        )
        if not fp_rows:
            return None
        key = (str(config.DATABASE_URL), int(fp_rows[0]["cnt"]), int(fp_rows[0]["max_id"]))
        if _corpus_stats_cache_key == key and _corpus_stats_cache_val is not None:
            return _corpus_stats_cache_val
        if key[1] == 0:
            _corpus_stats_cache_key = key
            _corpus_stats_cache_val = build_corpus_topic_stats(())
            return _corpus_stats_cache_val
        rows = execute_sql(
            """SELECT cc.text
               FROM contract_chunks cc
               JOIN contracts c ON c.id = cc.contract_id
               WHERE c.archived_at IS NULL AND c.ingest_status = 'READY'"""
        )
        stats = build_corpus_topic_stats(str(r.get("text") or "") for r in rows)
        _corpus_stats_cache_key = key
        _corpus_stats_cache_val = stats
        return stats
    except Exception:
        return None


def _split_known_concepts(term: str, accented: bool) -> Optional[List[str]]:
    """Tách cụm nhiều từ thành >= 2 đơn vị khái niệm đã biết (vd 'chấm dứt sớm' -> ['chấm dứt', 'sớm'])."""
    words = term.split()
    if len(words) < 2:
        return None
    units = _KNOWN_CONCEPT_UNITS_ACC if accented else _KNOWN_CONCEPT_UNITS_UNACC
    n = len(words)
    dp: List[Optional[List[str]]] = [None] * (n + 1)
    dp[0] = []
    for i in range(n):
        if dp[i] is None:
            continue
        for j in range(i + 1, n + 1):
            sub = " ".join(words[i:j])
            if sub in units:
                cand = dp[i] + [sub]
                if dp[j] is None or len(cand) < len(dp[j]):
                    dp[j] = cand
    return dp[n] if (dp[n] is not None and len(dp[n]) >= 2) else None


def _term_accented_variants(term: str, accented: bool) -> Tuple[str, ...]:
    """Trả về tập biến thể có dấu (gồm đồng nghĩa) của term; rỗng nếu là từ không dấu ngoài bảng ánh xạ."""
    if accented or _has_vietnamese_diacritics(term):
        return tuple(dict.fromkeys((term,) + CONCEPT_SYNONYMS.get(term, ())))
    acc_vars: List[str] = []
    mapped = UNACCENTED_TOPIC_ACCENT_MAP.get(term)
    if mapped:
        for m in mapped:
            acc_vars.append(m)
            acc_vars.extend(CONCEPT_SYNONYMS.get(m, ()))
    syn_vars = _UNACC_CONCEPT_SYNONYMS.get(term)
    if syn_vars:
        acc_vars.extend(syn_vars)
    return tuple(dict.fromkeys(acc_vars))


def _term_df_and_core(
    term: str,
    accented: bool,
    stats: Optional[Dict[str, Any]],
) -> Tuple[Optional[int], bool]:
    """Trả về (df, is_core) cho một từ/cụm chủ đề. df=None khi chưa có thống kê kho."""
    if _SKU_RE.fullmatch(term) or term in ("usd", "gtgt"):
        df = int(stats["unacc_df"].get(term, 0)) if stats else None
        return df, True
    if term == "moq":
        variants = _term_accented_variants("moq", True)
        df = max((int(stats["acc_df"].get(v, 0)) for v in variants), default=0) if stats else None
        return df, True

    if accented or _has_vietnamese_diacritics(term):
        variants = _term_accented_variants(term, True)
        df = max((int(stats["acc_df"].get(v, 0)) for v in variants), default=0) if stats else None
        is_core = any(v in CORE_CLAUSE_CONCEPTS for v in variants)
        return df, is_core

    variants = _term_accented_variants(term, False)
    if variants:
        df = max((int(stats["acc_df"].get(v, 0)) for v in variants), default=0) if stats else None
        is_core = any(v in CORE_CLAUSE_CONCEPTS for v in variants)
        return df, is_core

    if stats is None:
        return None, True
    df = int(stats["unacc_df"].get(term, 0))
    forms_map = stats["unacc_bigram_forms"] if " " in term else stats["unacc_word_forms"]
    forms = forms_map.get(term, ())
    is_core = (term in _CORE_CONCEPTS_UNACC) or any(f in CORE_CLAUSE_CONCEPTS for f in forms)
    return df, is_core


def _term_matches_text(
    term: str,
    text_nfc: str,
    text_unacc: str,
    accented: bool,
    stats: Optional[Dict[str, Any]],
) -> bool:
    """Kiểm một từ/cụm chủ đề có xuất hiện trong text (có hỗ trợ đồng nghĩa, bản bỏ dấu chống mơ hồ, và cụm khái niệm)."""
    if _SKU_RE.fullmatch(term) or term in ("usd", "gtgt"):
        return _word_boundary_in(term, text_nfc)
    if term == "moq":
        return any(_word_boundary_in(v, text_nfc) for v in _term_accented_variants("moq", True))

    if accented or _has_vietnamese_diacritics(term):
        if any(_word_boundary_in(v, text_nfc) for v in _term_accented_variants(term, True)):
            return True
    else:
        variants = _term_accented_variants(term, False)
        if variants:
            if any(_word_boundary_in(v, text_nfc) for v in variants):
                return True
        elif stats is not None:
            # 4D-1 (D2.2): so với bản bỏ dấu theo ranh giới từ nếu không mơ hồ trong kho
            ambig_set = stats["ambiguous_bigrams"] if " " in term else stats["ambiguous_words"]
            if term not in ambig_set and _word_boundary_in(term, text_unacc):
                return True

    # 4D-1 (D2.4): cụm nhiều từ tách được thành các khái niệm đã biết -> phủ nếu mọi thành phần đều phủ
    parts = _split_known_concepts(term, accented or _has_vietnamese_diacritics(term))
    if parts:
        return all(_term_matches_text(p, text_nfc, text_unacc, accented, stats) for p in parts)
    return False


def compute_topic_hits(
    text: str,
    topic_terms: List[str],
    *,
    query_has_accents: Optional[bool] = None,
    corpus_stats: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """
    Trả về danh sách từ chủ đề xuất hiện trong text của đoạn theo ranh giới từ (Fix 2B S4 + 4D-1 D2):
    - Câu hỏi có dấu: so khớp chữ thường NFC (giữ dấu) kèm đồng nghĩa CONCEPT_SYNONYMS và cụm khái niệm.
    - Câu hỏi không dấu: từ mơ hồ trong kho hoặc có trong UNACCENTED_TOPIC_ACCENT_MAP phải khớp bản có dấu;
      từ không mơ hồ được so trực tiếp với bản bỏ dấu của đoạn theo ranh giới từ.
    """
    if not text or not topic_terms:
        return []
    text_nfc = unicodedata.normalize("NFC", text).lower()
    text_unacc = _strip_accents(text_nfc)
    if query_has_accents is None:
        query_has_accents = any(_has_vietnamese_diacritics(t) for t in topic_terms)
    stats = corpus_stats if corpus_stats is not None else get_corpus_topic_stats()

    hits: List[str] = []
    for raw_term in topic_terms:
        term = unicodedata.normalize("NFC", str(raw_term or "")).strip().lower()
        if not term:
            continue
        if _term_matches_text(term, text_nfc, text_unacc, bool(query_has_accents), stats):
            hits.append(raw_term)
    return hits


def uncovered_topic_terms(
    clauses: List[Dict[str, Any]],
    topic_terms: List[str],
    *,
    query_has_accents: Optional[bool] = None,
    corpus_stats: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """
    4D-1 (D2): Trả về danh sách từ chủ đề bắt buộc chưa được phủ bởi clauses:
    - Từ không có trong kho (DF = 0): bắt buộc phủ -> chặn khái niệm ngoài hợp đồng.
    - Từ thuộc nhóm khái niệm cốt lõi (CORE_CLAUSE_CONCEPTS) hoặc SKU: bắt buộc phủ trong đoạn được trích.
    - Từ có trong kho (DF >= 1) nhưng không thuộc nhóm cốt lõi (vd 'mua', 'tháng', 'báo'): không chặn.
    - Cụm nhiều từ tách được thành các khái niệm đã biết: đã phủ nếu từng thành phần đều được phủ.
    """
    if not topic_terms:
        return []
    if not clauses:
        return list(topic_terms)
    if query_has_accents is None:
        query_has_accents = any(_has_vietnamese_diacritics(t) for t in topic_terms)
    stats = corpus_stats if corpus_stats is not None else get_corpus_topic_stats()

    covered: set[str] = set()
    clause_pairs: List[Tuple[str, str]] = []
    for cl in clauses:
        c_txt = str(cl.get("text") or "")
        c_nfc = unicodedata.normalize("NFC", c_txt).lower()
        clause_pairs.append((c_nfc, _strip_accents(c_nfc)))
        hits = cl.get("topic_hits")
        if hits is None:
            hits = compute_topic_hits(
                c_txt,
                topic_terms,
                query_has_accents=query_has_accents,
                corpus_stats=stats,
            )
        covered.update(hits)

    missing: List[str] = []
    for raw_term in topic_terms:
        term = unicodedata.normalize("NFC", str(raw_term or "")).strip().lower()
        if not term or raw_term in covered:
            continue
        term_acc = bool(query_has_accents) or _has_vietnamese_diacritics(term)
        parts = _split_known_concepts(term, term_acc)
        if parts:
            # Cụm khái niệm ghép: chỉ coi là đã phủ nếu từng thành phần đặc trưng đều phủ (kể cả qua đồng nghĩa)
            if not all(
                any(_term_matches_text(p, c_nfc, c_unacc, bool(query_has_accents), stats) for c_nfc, c_unacc in clause_pairs)
                for p in parts
            ):
                missing.append(raw_term)
            continue

        df, is_core = _term_df_and_core(term, term_acc, stats)
        # Khi không kết nối DB (stats=None -> df=None), quay về chế độ an toàn bắt buộc mọi từ
        must_cover = (df is None) or (df == 0) or is_core
        if must_cover:
            if not any(
                _term_matches_text(term, c_nfc, c_unacc, bool(query_has_accents), stats)
                for c_nfc, c_unacc in clause_pairs
            ):
                missing.append(raw_term)
    return missing


def is_topic_covered(
    clauses: List[Dict[str, Any]],
    topic_terms: List[str],
    *,
    query_has_accents: Optional[bool] = None,
    corpus_stats: Optional[Dict[str, Any]] = None,
) -> bool:
    """Kiểm tra các đoạn clauses có phủ đủ các từ chủ đề bắt buộc theo quy tắc K5 (4D-1 D2) không."""
    return len(
        uncovered_topic_terms(
            clauses,
            topic_terms,
            query_has_accents=query_has_accents,
            corpus_stats=corpus_stats,
        )
    ) == 0


def _normalize_as_of(
    as_of: Optional[Union[dt.date, str]],
    fallback_text: str = "",
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> Optional[str]:
    """Chuẩn hóa ngày xét hiệu lực về YYYY-MM-DD (loại số hợp đồng khỏi fallback_text trước khi dò năm — E4)."""
    raw = "" if as_of is None else (as_of.isoformat() if isinstance(as_of, dt.date) else str(as_of).strip())
    clean_fallback = strip_contract_numbers(fallback_text, known_contracts=known_contracts) if fallback_text else ""
    for candidate in (raw, clean_fallback):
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


def _has_explicit_date_or_year(
    text: str,
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """E4.1: Loại số hợp đồng trước khi kiểm tra biểu thức ngày/tháng/năm rõ ràng trong câu hỏi."""
    s = strip_contract_numbers(text or "", known_contracts=known_contracts)
    return bool(
        _DATE_ISO_RE.search(s)
        or _DATE_VN_RE.search(s)
        or _MONTH_YEAR_RE.search(s)
        or _ISO_MONTH_RE.search(s)
        or _YEAR_RE.search(s)
        or re.search(r"\b20\d{2}\b", s)
    )


# 4E (E2/E3): Phân loại câu hỏi tổng quan 1 hợp đồng, danh sách nhiều hợp đồng, so sánh nhiều hợp đồng
_OVERVIEW_EXTRA_COMMON_WORDS = frozenset({
    "noi", "dung", "tong", "quan", "tom", "tat", "hop", "toan", "bo", "chi", "tiet",
    "danh", "sach", "muc", "luc", "xem", "cho", "biet", "liet", "ke", "gom", "bao",
    "nhung", "cac", "dieu", "khoan", "nay", "do", "ve", "cua", "nhu", "the", "nao",
    "gi", "co", "khong", "so", "ma", "van", "ban",
})
_SPECIFIC_CLAUSE_CUE_RE = re.compile(
    r"\b(?:giao\s+hang|bao\s+nhieu\s+ngay|may\s+ngay|bao\s+lau|bao\s+nhieu\s+phan\s+tram|"
    r"muc\s+nao|khi\s+nao|o\s+dau|vi\s+sao|lam\s+gi|thay\s+doi|sua\s+doi|dieu\s+chinh|"
    r"con\s+hieu\s+luc|hieu\s+luc\s+den|het\s+han\s+ngay|phat|thanh\s+toan|tra\s+tien|"
    r"chiet\s+khau|giam\s+gia|gia\s+tran|don\s+gia|moq|toi\s+thieu|toi\s+da|hang\s+loi|"
    r"doi\s+tra|dung\s+han|tranh\s+chap|cham\s+dut|bat\s+kha\s+khang|bao\s+lut|thien\s+tai|"
    r"van\s+chuyen|thue|xac\s+nhan|thuong)\b"
)
_COMPARE_SUPERLATIVE_RE = re.compile(
    r"\b(?:cao\s+nhat|thap\s+nhat|nhanh\s+nhat|cham\s+nhat|dai\s+nhat|ngan\s+nhat|"
    r"nhieu\s+nhat|it\s+nhat|lon\s+nhat|nho\s+nhat|tot\s+nhat|re\s+nhat|so\s+sanh)\b"
)
_COMPARE_CLAUSE_TOPIC_RE = re.compile(
    r"\b(?:phat|thanh\s+toan|tra\s+tien|chiet\s+khau|giam\s+gia|moq|toi\s+thieu|toi\s+da|"
    r"giao\s+tre|giao\s+hang|hang\s+loi|doi\s+tra|dung\s+han|gia\s+tran|don\s+gia|dieu\s+khoan)\b"
)
_CONTRACT_LIST_CUE_RE = re.compile(
    r"\b(?:tong\s+hop|tong\s+quan|danh\s+sach|tat\s+ca|toan\s+bo|cac\s+hop\s+dong|nhung\s+hop\s+dong|"
    r"hop\s+dong\s+nao|bao\s+nhieu\s+hop\s+dong|co\s+may\s+hop\s+dong|liet\s+ke|tinh\s+trang)\b"
)

# 4F (F2.1–F2.2): Nhóm từ ý câu hỏi cho bộ lọc danh sách hợp đồng và câu đánh giá rủi ro (<= 10 mục/nhóm, không trùng nhau)
CONTRACT_LIST_SOON_WORDS: Tuple[str, ...] = (
    "gan",
    "sap",
    "con bao lau",
    "sap toi",
)
CONTRACT_LIST_END_WORDS: Tuple[str, ...] = (
    "het han",
    "het hieu luc",
    "ket thuc",
    "den han",
    "het thoi gian",
    "het thoi han",
)
CONTRACT_LIST_PAST_WORDS: Tuple[str, ...] = (
    "da",
    "roi",
)
CONTRACT_LIST_ACTIVE_WORDS: Tuple[str, ...] = (
    "con hieu luc",
    "dang hieu luc",
    "con ap dung",
    "dang ap dung",
    "hien hanh",
)
CONTRACT_EVALUATIVE_WORDS: Tuple[str, ...] = (
    "nguy hiem",
    "rui ro",
    "co van de",
    "tot nhat",
    "te nhat",
    "dang tin",
    "uy tin",
    "nen chon",
)
_MULTI_ENTITY_CUE_RE = re.compile(
    r"\b(?:hop\s+dong|phu\s+luc|ncc\s+nao|nha\s+cung\s+cap\s+nao|"
    r"(?:cac|nhung|nhieu)\s+(?:ncc|nha\s+cung\s+cap))\b"
)


def _is_contract_overview_query(
    query: str,
    matched_contract: Optional[Dict[str, Any]],
    supplier_val: Optional[Union[int, str]],
    supplier_name: Optional[str],
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """E2: Câu hỏi có số hợp đồng hoặc NCC nhưng không hỏi điều khoản cụ thể -> chế độ tổng quan."""
    if _SKU_RE.search(query or ""):
        return False
    stripped = strip_contract_numbers(query or "", known_contracts=known_contracts)
    norm = _strip_accents(stripped)
    if _SPECIFIC_CLAUSE_CUE_RE.search(norm):
        return False
    # Loại tên NCC và cụm từ NCC đã biết
    for sup_v in (supplier_val, supplier_name):
        if sup_v is not None and not isinstance(sup_v, int):
            sn = re.sub(r"[^0-9a-z]+", " ", _strip_accents(str(sup_v))).strip()
            if sn:
                norm = re.sub(rf"(?<![0-9a-z]){re.escape(sn)}(?![0-9a-z])", " ", norm)
    for p in _known_supplier_phrases():
        pn = _strip_accents(p)
        if pn:
            norm = re.sub(rf"(?<![0-9a-z]){re.escape(pn)}(?![0-9a-z])", " ", norm)
    norm = _DATE_VN_RE.sub(" ", norm)
    norm = _DATE_ISO_RE.sub(" ", norm)
    norm = re.sub(r"\b20\d{2}\b", " ", norm)
    for p in sorted(TOPIC_COMMON_PHRASES, key=len, reverse=True):
        pn = _strip_accents(p)
        norm = re.sub(rf"(?<![0-9a-z]){re.escape(pn)}(?![0-9a-z])", " ", norm)
    is_amend = bool(matched_contract and str(matched_contract.get("doc_type") or "").upper() == "AMENDMENT")
    extra_common = _OVERVIEW_EXTRA_COMMON_WORDS | ({"phu", "luc"} if is_amend else set())
    common_unacc = {_strip_accents(w) for w in TOPIC_COMMON_WORDS} | extra_common
    remaining = [t for t in re.findall(r"[a-z0-9]+", norm) if len(t) >= 2 and not t.isdigit() and t not in common_unacc]
    return len(remaining) == 0


def _normalize_for_list_intent(
    query: str,
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """4F (F2.1): Chuẩn hóa câu hỏi — bỏ dấu, chữ thường, bỏ số hợp đồng và tên NCC."""
    stripped = strip_contract_numbers(query or "", known_contracts=known_contracts)
    norm = _strip_accents(stripped)
    norm = re.sub(r"[^0-9a-z]+", " ", norm).strip()
    for p in _known_supplier_phrases():
        pn = re.sub(r"[^0-9a-z]+", " ", _strip_accents(p)).strip()
        if pn:
            norm = re.sub(rf"(?<![0-9a-z]){re.escape(pn)}(?![0-9a-z])", " ", norm)
    return re.sub(r"\s+", " ", norm).strip()


def _has_any_phrase(norm_text: str, phrases: Tuple[str, ...]) -> bool:
    if not norm_text:
        return False
    return any(
        bool(re.search(rf"(?<![0-9a-z]){re.escape(p)}(?![0-9a-z])", norm_text))
        for p in phrases
    )


def _is_contract_compare_query(
    query: str,
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """E3.3: Câu hỏi so sánh giá trị điều khoản giữa nhiều hợp đồng (chưa hỗ trợ)."""
    norm = _normalize_for_list_intent(query, known_contracts=known_contracts)
    return bool(_COMPARE_SUPERLATIVE_RE.search(norm) and _COMPARE_CLAUSE_TOPIC_RE.search(norm))


def _is_contract_evaluative_query(
    query: str,
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """4F (F2.2): Câu hỏi đánh giá rủi ro / xếp hạng nhiều hợp đồng hoặc nhiều NCC (chưa hỗ trợ)."""
    norm = _normalize_for_list_intent(query, known_contracts=known_contracts)
    return bool(_MULTI_ENTITY_CUE_RE.search(norm) and _has_any_phrase(norm, CONTRACT_EVALUATIVE_WORDS))


def _is_contract_list_query(
    query: str,
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """E3.1 + 4F (F2.1): Câu hỏi về danh sách / tổng hợp / tình trạng nhiều hợp đồng (không nêu NCC hay số HĐ)."""
    norm = _normalize_for_list_intent(query, known_contracts=known_contracts)
    if "hop dong" not in norm and "phu luc" not in norm:
        return False
    return bool(
        _CONTRACT_LIST_CUE_RE.search(norm)
        or _has_any_phrase(norm, CONTRACT_LIST_END_WORDS)
        or _has_any_phrase(norm, CONTRACT_LIST_ACTIVE_WORDS)
    )


def _detect_contract_list_filter(
    query: str,
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """4F (F2.1): Lọc danh sách hợp đồng theo nhóm từ ý câu hỏi, không đòi cụm đứng liền nhau."""
    norm = _normalize_for_list_intent(query, known_contracts=known_contracts)
    has_soon = _has_any_phrase(norm, CONTRACT_LIST_SOON_WORDS)
    has_end = _has_any_phrase(norm, CONTRACT_LIST_END_WORDS)
    has_past = _has_any_phrase(norm, CONTRACT_LIST_PAST_WORDS)
    has_active = _has_any_phrase(norm, CONTRACT_LIST_ACTIVE_WORDS)
    if has_soon and has_end:
        return "EXPIRING_SOON"
    if has_end and (has_past or not has_soon):
        return "EXPIRED"
    if has_active:
        return "ACTIVE"
    return "ALL"


def classify_multi_contract_mode(
    query: str,
    known_contracts: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """
    4F (F2.3): Chọn chế độ cho câu hỏi không nêu số hợp đồng hay NCC cụ thể theo đúng thứ tự ưu tiên:
    1. So sánh giá trị điều khoản -> CONTRACT_COMPARE_UNSUPPORTED
    2. Đánh giá rủi ro / xếp hạng -> CONTRACT_EVALUATIVE_UNSUPPORTED
    3. Danh sách hợp đồng -> CONTRACT_LIST kèm bộ lọc (EXPIRING_SOON | EXPIRED | ACTIVE | ALL)
    """
    if _is_contract_compare_query(query, known_contracts=known_contracts):
        return "CONTRACT_COMPARE_UNSUPPORTED", None
    if _is_contract_evaluative_query(query, known_contracts=known_contracts):
        return "CONTRACT_EVALUATIVE_UNSUPPORTED", None
    if _is_contract_list_query(query, known_contracts=known_contracts):
        return "CONTRACT_LIST", _detect_contract_list_filter(query, known_contracts=known_contracts)
    return None, None


def _compute_contract_status(
    contract_row: Dict[str, Any],
    ref_date: dt.date,
    known_contracts: List[Dict[str, Any]],
) -> Tuple[str, str, Optional[Dict[str, Any]]]:
    doc_type = str(contract_row.get("doc_type") or "CONTRACT").upper()
    parent_row: Optional[Dict[str, Any]] = None
    if doc_type == "AMENDMENT" and contract_row.get("parent_contract_id") is not None:
        pid = int(contract_row["parent_contract_id"])
        parent_row = next((c for c in known_contracts if int(c["id"]) == pid), None)
    st_code, st_label = compute_validity_status(
        contract_row.get("effective_from"),
        contract_row.get("effective_to"),
        ref_date,
        doc_type=doc_type,
        parent_effective_from=parent_row.get("effective_from") if parent_row else None,
        parent_effective_to=parent_row.get("effective_to") if parent_row else None,
    )
    return st_code, st_label, parent_row


def _build_contract_overview_data(
    contract_row: Dict[str, Any],
    ref_date: dt.date,
    known_contracts: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """E2: Nạp cấu trúc điều (heading / article_no), số mã hàng Phụ lục 01 và phụ lục sửa đổi từ DB."""
    cid = int(contract_row["id"])
    doc_type = str(contract_row.get("doc_type") or "CONTRACT").upper()
    st_code, st_label, parent_row = _compute_contract_status(contract_row, ref_date, known_contracts)

    chunks = execute_sql(
        """SELECT ord, article_no, clause_ref, heading, text
           FROM contract_chunks
           WHERE contract_id = %(cid)s
           ORDER BY ord ASC""",
        {"cid": cid},
    )
    articles: List[Dict[str, Any]] = []
    seen_articles: set[int] = set()
    appendix_skus: set[str] = set()
    for ch in chunks:
        art = ch.get("article_no")
        if art is not None:
            art_i = int(art)
            if art_i not in seen_articles:
                seen_articles.add(art_i)
                hdg = str(ch.get("heading") or "").strip() or f"Điều {art_i}"
                articles.append({"article_no": art_i, "heading": hdg})
        cref = str(ch.get("clause_ref") or "")
        if "phụ lục" in cref.lower() or "phu luc" in _strip_accents(cref):
            appendix_skus.update(m.upper() for m in _SKU_RE.findall(str(ch.get("text") or "")))

    amendments: List[Dict[str, Any]] = []
    if doc_type == "CONTRACT":
        for c in known_contracts:
            if str(c.get("doc_type") or "").upper() == "AMENDMENT" and c.get("parent_contract_id") == cid:
                a_st, a_lbl, _ = _compute_contract_status(c, ref_date, known_contracts)
                eff_to = c.get("effective_to") or contract_row.get("effective_to")
                amendments.append({
                    "contract_id": int(c["id"]),
                    "contract_no": c["contract_no"],
                    "effective_from": c["effective_from"].isoformat() if c.get("effective_from") else None,
                    "effective_to": eff_to.isoformat() if eff_to else None,
                    "status": a_st,
                    "status_label": a_lbl,
                })
        amendments.sort(key=lambda x: (x.get("effective_from") or "", x["contract_no"]))

    eff_to = contract_row.get("effective_to") or (parent_row.get("effective_to") if parent_row else None)
    return {
        "contract_id": cid,
        "contract_no": contract_row["contract_no"],
        "doc_type": doc_type,
        "parent_contract_no": parent_row["contract_no"] if parent_row else None,
        "supplier_id": int(contract_row["supplier_id"]),
        "supplier_name": contract_row["supplier_name"],
        "effective_from": contract_row["effective_from"].isoformat() if contract_row.get("effective_from") else None,
        "effective_to": eff_to.isoformat() if eff_to else None,
        "status": st_code,
        "status_label": st_label,
        "articles": articles,
        "appendix_sku_count": len(appendix_skus),
        "amendments": amendments,
    }


def _build_contract_list_data(ref_date: dt.date, list_filter: str) -> Dict[str, Any]:
    """E3: Nạp danh sách hợp đồng gốc kèm phụ lục, tình trạng tại ref_date và áp bộ lọc từ khóa."""
    rows = execute_sql(
        """SELECT c.id, c.contract_no, c.doc_type, c.parent_contract_id,
                  c.supplier_id, s.code AS supplier_code, s.name AS supplier_name,
                  c.effective_from, c.effective_to, c.ingest_status
           FROM contracts c
           JOIN suppliers s ON s.id = c.supplier_id
           WHERE c.archived_at IS NULL
           ORDER BY c.id ASC"""
    )
    parents = [r for r in rows if str(r.get("doc_type") or "").upper() == "CONTRACT"]
    by_parent_amend: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if str(r.get("doc_type") or "").upper() == "AMENDMENT" and r.get("parent_contract_id") is not None:
            by_parent_amend[int(r["parent_contract_id"])].append(r)

    all_items: List[Dict[str, Any]] = []
    active_items: List[Dict[str, Any]] = []
    for p in parents:
        st_code, st_label = compute_validity_status(
            p.get("effective_from"), p.get("effective_to"), ref_date, doc_type="CONTRACT"
        )
        eff_to = p.get("effective_to")
        days_rem = (eff_to - ref_date).days if (st_code == "ACTIVE" and isinstance(eff_to, dt.date)) else None
        amends_out: List[Dict[str, Any]] = []
        for a in by_parent_amend.get(int(p["id"]), []):
            a_eff_to = a.get("effective_to") or eff_to
            a_st, a_lbl = compute_validity_status(
                a.get("effective_from"),
                a_eff_to,
                ref_date,
                doc_type="AMENDMENT",
                parent_effective_from=p.get("effective_from"),
                parent_effective_to=eff_to,
            )
            amends_out.append({
                "contract_id": int(a["id"]),
                "contract_no": a["contract_no"],
                "effective_from": a["effective_from"].isoformat() if a.get("effective_from") else None,
                "effective_to": a_eff_to.isoformat() if a_eff_to else None,
                "status": a_st,
                "status_label": a_lbl,
            })
        item = {
            "contract_id": int(p["id"]),
            "contract_no": p["contract_no"],
            "supplier_id": int(p["supplier_id"]),
            "supplier_name": p["supplier_name"],
            "effective_from": p["effective_from"].isoformat() if p.get("effective_from") else None,
            "effective_to": eff_to.isoformat() if eff_to else None,
            "status": st_code,
            "status_label": st_label,
            "days_remaining": days_rem,
            "amendments": amends_out,
        }
        all_items.append(item)
        if st_code == "ACTIVE":
            active_items.append(item)

    if list_filter == "EXPIRED":
        filtered = [x for x in all_items if x["status"] == "EXPIRED"]
    elif list_filter == "ACTIVE":
        filtered = list(active_items)
    elif list_filter == "EXPIRING_SOON":
        filtered = [
            x for x in active_items
            if x["days_remaining"] is not None and 0 <= int(x["days_remaining"]) <= CONTRACT_EXPIRING_SOON_DAYS
        ]
    else:
        filtered = all_items

    soonest_active = min(
        (x for x in active_items if x["days_remaining"] is not None),
        key=lambda x: int(x["days_remaining"]),
        default=None,
    )
    return {
        "filter": list_filter,
        "expiring_soon_days": CONTRACT_EXPIRING_SOON_DAYS,
        "total_parent_contracts": len(all_items),
        "active_count": len(active_items),
        "soonest_active_expiry": soonest_active["effective_to"] if soonest_active else None,
        "soonest_active_days_remaining": soonest_active["days_remaining"] if soonest_active else None,
        "contracts": filtered,
    }


def _fetch_chunk_headings(chunk_ids: Iterable[Any]) -> Dict[int, str]:
    ids = sorted({int(i) for i in chunk_ids if i is not None})
    if not ids:
        return {}
    try:
        rows = execute_sql(
            "SELECT id, heading FROM contract_chunks WHERE id = ANY(%(ids)s)",
            {"ids": ids},
        )
        return {int(r["id"]): str(r.get("heading") or "") for r in rows if r.get("id") is not None}
    except Exception:
        return {}


def _extract_lead_sentence(text: str) -> str:
    body = re.sub(r"^(?:Khoản\s+)?\d+(?:\.\d+)*\.\s*", "", (text or "").strip(), flags=re.IGNORECASE)
    parts = re.split(r"(?<=[.!?])\s+", body, maxsplit=1)
    return parts[0].strip() if parts else body


def search_contract_clauses(
    query: str = "",
    supplier: Optional[Union[int, str]] = None,
    as_of: Optional[str] = None,
    top_k: Optional[int] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Công cụ Agent tìm điều khoản hợp đồng: nhận diện số hợp đồng (E1), tổng quan hợp đồng (E2),
    danh sách hợp đồng (E3), chuẩn hóa ngày xét (E4) và gọi core/contract_search.py (R5.1 + R5.2b).
    """
    t0 = time.perf_counter()
    user_prompt = str((context or {}).get("user_prompt") or "").strip()
    # Dùng câu hỏi đầy đủ của người dùng khi có để tránh mô hình làm rơi mã SKU hoặc từ khóa
    effective_query = (user_prompt or query or "").strip()
    topic_source = user_prompt or effective_query

    known_contracts = get_known_contracts()

    # E1.1: Nhận diện số hợp đồng trong câu hỏi của người dùng (ưu tiên) hoặc query của mô hình
    matched_contract, unknown_contract_no = find_contract_in_text(user_prompt, known_contracts=known_contracts) if user_prompt else (None, None)
    if matched_contract is None and unknown_contract_no is None and query:
        matched_contract, unknown_contract_no = find_contract_in_text(query, known_contracts=known_contracts)

    # E4.1: Chỉ nhận as_of khi người dùng thật sự nêu ngày/năm (đã loại số hợp đồng)
    if user_prompt and not _has_explicit_date_or_year(user_prompt, known_contracts=known_contracts):
        norm_as_of = None
    else:
        norm_as_of = _normalize_as_of(as_of, fallback_text=topic_source, known_contracts=known_contracts)

    ref_date = dt.date.fromisoformat(norm_as_of[:10]) if norm_as_of else resolve_business_date()

    def _ms() -> int:
        return int((time.perf_counter() - t0) * 1000)

    # E1.4: Số hợp đồng không có trong DB -> trả CONTRACT_NOT_FOUND, không tìm tiếp theo NCC
    if unknown_contract_no is not None:
        return {
            "found": False,
            "reason": "CONTRACT_NOT_FOUND",
            "contract_no_query": unknown_contract_no,
            "as_of": ref_date.isoformat(),
            "query": effective_query,
            "clauses": [],
            "topic_terms": [],
            "uncovered_topic_terms": [],
            "topic_covered": False,
            "amendment_changes": [],
            "search_ms": _ms(),
        }

    # Chuẩn hóa supplier: nếu có matched_contract thì NCC bắt buộc lấy theo hợp đồng (E1.3)
    effective_supplier: Optional[Union[int, str]] = supplier
    supplier_overridden_by_contract = False
    if matched_contract is not None:
        contract_sup_id = int(matched_contract["supplier_id"])
        if supplier is not None and str(supplier).strip() != "":
            sup_arg, sup_arg_err, _ = resolve_supplier(supplier)
            if sup_arg is None or sup_arg_err is not None or int(sup_arg["id"]) != contract_sup_id:
                supplier_overridden_by_contract = True
        effective_supplier = matched_contract["supplier_name"]
    elif user_prompt:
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

    # E3: Câu hỏi nhiều hợp đồng (không có số hợp đồng và không có NCC cụ thể)
    resolved_sup_obj: Optional[Dict[str, Any]] = None
    if matched_contract is None and effective_supplier is not None and str(effective_supplier).strip() != "":
        s_obj, s_err, _ = resolve_supplier(effective_supplier)
        if s_obj is not None and s_err is None:
            resolved_sup_obj = s_obj

    if matched_contract is None and resolved_sup_obj is None and not _SKU_RE.search(topic_source):
        # 4F (F2.3): Phân loại so sánh / đánh giá rủi ro / danh sách nhiều hợp đồng; giữ SUPPLIER_NOT_FOUND nếu nêu đích danh NCC lạ
        is_multi_ncc_q = bool(
            re.search(
                r"\b(?:(?:ncc|nha\s+cung\s+cap)\s+nao|(?:cac|nhung|nhieu)\s+(?:ncc|nha\s+cung\s+cap))\b",
                _strip_accents(topic_source),
            )
        )
        is_unk_sup, _ = _query_mentions_unknown_supplier(topic_source)
        if not is_unk_sup or is_multi_ncc_q:
            multi_mode, list_filter = classify_multi_contract_mode(topic_source, known_contracts=known_contracts)
            if multi_mode in ("CONTRACT_COMPARE_UNSUPPORTED", "CONTRACT_EVALUATIVE_UNSUPPORTED"):
                return {
                    "found": True,
                    "reason": None,
                    "mode": multi_mode,
                    "as_of": ref_date.isoformat(),
                    "query": effective_query,
                    "clauses": [],
                    "topic_terms": [],
                    "uncovered_topic_terms": [],
                    "topic_covered": True,
                    "amendment_changes": [],
                    "search_ms": _ms(),
                }
            if multi_mode == "CONTRACT_LIST":
                list_data = _build_contract_list_data(ref_date, list_filter or "ALL")
                return {
                    "found": True,
                    "reason": None,
                    "mode": "CONTRACT_LIST",
                    "as_of": ref_date.isoformat(),
                    "query": effective_query,
                    "contract_list": list_data,
                    "clauses": [],
                    "topic_terms": [],
                    "uncovered_topic_terms": [],
                    "topic_covered": True,
                    "amendment_changes": [],
                    "search_ms": _ms(),
                }

    # E2: Tổng quan 1 hợp đồng (theo số hợp đồng hoặc theo NCC khi không có từ chủ đề điều khoản)
    if (matched_contract is not None or resolved_sup_obj is not None) and _is_contract_overview_query(
        topic_source,
        matched_contract=matched_contract,
        supplier_val=effective_supplier,
        supplier_name=(matched_contract["supplier_name"] if matched_contract else resolved_sup_obj["name"]),
        known_contracts=known_contracts,
    ):
        target_row = matched_contract
        if target_row is None and resolved_sup_obj is not None:
            sid = int(resolved_sup_obj["id"])
            active_for_sup = [
                c for c in known_contracts
                if int(c["supplier_id"]) == sid
                and str(c.get("doc_type") or "").upper() == "CONTRACT"
                and _compute_contract_status(c, ref_date, known_contracts)[0] == "ACTIVE"
            ]
            if not active_for_sup:
                latest = _get_latest_contract_for_supplier(sid, ref_date)
                return {
                    "found": False,
                    "reason": "NO_ACTIVE_CONTRACT",
                    "as_of": ref_date.isoformat(),
                    "supplier": {
                        "id": sid,
                        "code": resolved_sup_obj["code"],
                        "name": resolved_sup_obj["name"],
                    },
                    "latest_contract": latest,
                    "query": effective_query,
                    "clauses": [],
                    "topic_terms": [],
                    "uncovered_topic_terms": [],
                    "topic_covered": False,
                    "amendment_changes": [],
                    "search_ms": _ms(),
                }
            target_row = active_for_sup[0]

        overview_data = _build_contract_overview_data(target_row, ref_date, known_contracts)
        out_ov: Dict[str, Any] = {
            "found": True,
            "reason": None,
            "mode": "CONTRACT_OVERVIEW",
            "as_of": ref_date.isoformat(),
            "supplier": {
                "id": int(target_row["supplier_id"]),
                "code": target_row["supplier_code"],
                "name": target_row["supplier_name"],
            },
            "contract_overview": overview_data,
            "query": effective_query,
            "clauses": [],
            "topic_terms": [],
            "uncovered_topic_terms": [],
            "topic_covered": True,
            "amendment_changes": [],
            "search_ms": _ms(),
        }
        if supplier_overridden_by_contract:
            out_ov["supplier_overridden_by_contract"] = True
        return out_ov

    # E1.3: Khi có số hợp đồng -> khóa phạm vi tìm kiếm vào đúng hợp đồng đó (+ phụ lục nếu là HĐ gốc)
    restrict_contract_ids: Optional[List[int]] = None
    include_inactive = False
    target_contract_meta: Optional[Dict[str, Any]] = None
    search_query = effective_query
    if matched_contract is not None:
        cid = int(matched_contract["id"])
        doc_type = str(matched_contract.get("doc_type") or "CONTRACT").upper()
        st_code, st_label, parent_row = _compute_contract_status(matched_contract, ref_date, known_contracts)
        eff_to = matched_contract.get("effective_to") or (parent_row.get("effective_to") if parent_row else None)
        target_contract_meta = {
            "id": cid,
            "contract_no": matched_contract["contract_no"],
            "doc_type": doc_type,
            "supplier_name": matched_contract["supplier_name"],
            "effective_from": matched_contract["effective_from"].isoformat() if matched_contract.get("effective_from") else None,
            "effective_to": eff_to.isoformat() if eff_to else None,
            "status": st_code,
            "status_label": st_label,
        }
        if doc_type == "AMENDMENT":
            restrict_contract_ids = [cid]
            include_inactive = True
        else:
            child_amends = [
                int(c["id"]) for c in known_contracts
                if str(c.get("doc_type") or "").upper() == "AMENDMENT" and c.get("parent_contract_id") == cid
            ]
            restrict_contract_ids = [cid] + child_amends
            include_inactive = st_code != "ACTIVE"
        stripped_search = re.sub(r"\s+", " ", strip_contract_numbers(effective_query, known_contracts=known_contracts).replace(",", " ")).strip()
        if stripped_search:
            search_query = stripped_search

    res = _core_search_contract_clauses(
        query=search_query,
        supplier=effective_supplier,
        as_of=norm_as_of,
        top_k=top_k,
        include_inactive=include_inactive,
        contract_ids=restrict_contract_ids,
    )

    sup_name = (res.get("supplier") or {}).get("name") if isinstance(res.get("supplier"), dict) else None
    stripped_topic_src = strip_contract_numbers(topic_source, known_contracts=known_contracts)
    query_has_accents = _has_vietnamese_diacritics(stripped_topic_src)
    topic_terms = extract_topic_terms(
        topic_source,
        supplier=effective_supplier,
        supplier_name=sup_name,
        known_contracts=known_contracts,
    )

    clauses = res.get("clauses") or []
    corpus_stats = get_corpus_topic_stats()
    subquery_pairs = _split_coordinated_subqueries(
        topic_source,
        supplier=effective_supplier,
        supplier_name=sup_name,
        known_contracts=known_contracts,
    )
    subtopic_groups = [grp for _, grp in subquery_pairs]
    subtopic_best_labels: List[str] = []
    # 4G (G1.4) + 4G2 (H3.3): Câu hỏi nhiều ý nối bằng 'và' -> truy xuất top-5 cho từng vế và xếp hạng theo độ phủ + tiêu đề Điều + câu đầu
    if res.get("found") and len(subquery_pairs) >= 2:
        per_sub_candidates: List[Tuple[List[str], List[Dict[str, Any]]]] = []
        all_cand_ids: List[Any] = []
        for sub_q, grp in subquery_pairs:
            has_in_corpus = any(
                (_term_df_and_core(t, query_has_accents or _has_vietnamese_diacritics(t), corpus_stats)[0] or 0) > 0
                for t in grp
            )
            if not has_in_corpus:
                continue
            sub_res = _core_search_contract_clauses(
                query=sub_q,
                supplier=effective_supplier,
                as_of=norm_as_of,
                top_k=5,
                include_inactive=include_inactive,
                contract_ids=restrict_contract_ids,
            )
            cands = list(sub_res.get("clauses") or [])
            if cands:
                per_sub_candidates.append((grp, cands))
                all_cand_ids.extend(c.get("chunk_id") for c in cands)

        headings_map = _fetch_chunk_headings(all_cand_ids) if all_cand_ids else {}
        subtopic_winners: List[Dict[str, Any]] = []
        winner_cids: set[Any] = set()
        for grp, cands in per_sub_candidates:
            best_cl: Optional[Dict[str, Any]] = None
            best_score: Optional[Tuple[int, int, int, int]] = None
            for idx_c, c in enumerate(cands):
                covers_grp = 1 if not uncovered_topic_terms(
                    [c], grp, query_has_accents=query_has_accents, corpus_stats=corpus_stats
                ) else 0
                if not covers_grp:
                    continue
                cid_c = c.get("chunk_id")
                heading_txt = headings_map.get(int(cid_c), "") if cid_c is not None else ""
                heading_hit = 1 if (
                    isinstance(c.get("supersedes"), dict)
                    or compute_topic_hits(heading_txt, grp, query_has_accents=query_has_accents, corpus_stats=corpus_stats)
                ) else 0
                lead_txt = _extract_lead_sentence(str(c.get("text") or ""))
                lead_hit = 1 if compute_topic_hits(
                    lead_txt, grp, query_has_accents=query_has_accents, corpus_stats=corpus_stats
                ) else 0
                sc = (covers_grp, heading_hit, lead_hit, -idx_c)
                if best_score is None or sc > best_score:
                    best_score = sc
                    best_cl = c
            if best_cl is not None:
                wcid = best_cl.get("chunk_id")
                if wcid is None or wcid not in winner_cids:
                    if wcid is not None:
                        winner_cids.add(wcid)
                    subtopic_winners.append(best_cl)

        if subtopic_winners:
            limit_k = max(int(top_k if top_k is not None else config.RAG_TOP_K), 5)
            remaining = [cl for cl in clauses if cl.get("chunk_id") not in winner_cids]
            clauses = (subtopic_winners + remaining)[:limit_k]
            for idx_cl, cl in enumerate(clauses, start=1):
                cl["label"] = f"dk_{idx_cl}"
            res["clauses"] = clauses
            subtopic_best_labels = [f"dk_{i}" for i in range(1, len(subtopic_winners) + 1)]

    for cl in clauses:
        hits = compute_topic_hits(
            str(cl.get("text") or ""),
            topic_terms,
            query_has_accents=query_has_accents,
            corpus_stats=corpus_stats,
        )
        cl["topic_hits"] = hits
    missing_topic_terms = uncovered_topic_terms(
        clauses,
        topic_terms,
        query_has_accents=query_has_accents,
        corpus_stats=corpus_stats,
    )
    topic_covered = len(missing_topic_terms) == 0

    partial_topic_coverage = False
    covered_subtopic_terms: List[str] = []
    uncovered_subtopic_terms: List[str] = []
    if len(subtopic_groups) >= 2 and clauses and not topic_covered:
        cov_groups: List[List[str]] = []
        uncov_terms_acc: List[str] = []
        for grp in subtopic_groups:
            miss_g = uncovered_topic_terms(
                clauses,
                grp,
                query_has_accents=query_has_accents,
                corpus_stats=corpus_stats,
            )
            if not miss_g:
                cov_groups.append(grp)
            else:
                uncov_terms_acc.extend(miss_g)
        if cov_groups and uncov_terms_acc:
            partial_topic_coverage = True
            covered_subtopic_terms = list(dict.fromkeys(t for g in cov_groups for t in g))
            uncovered_subtopic_terms = list(dict.fromkeys(uncov_terms_acc))

    sup_id = int(res["supplier"]["id"]) if isinstance(res.get("supplier"), dict) and res["supplier"].get("id") is not None else None
    amendment_changes = _load_amendment_changes(
        clauses=clauses,
        supplier_id=sup_id,
        as_of_iso=res.get("as_of"),
        query_text=topic_source,
    )
    if restrict_contract_ids is not None and amendment_changes:
        allowed_cids = set(restrict_contract_ids)
        amendment_changes = [ch for ch in amendment_changes if ch.get("contract_id") in allowed_cids]

    # Fix 15 (B3.3): Khi amendment_changes không rỗng (vd phụ lục chưa hiệu lực H16/V11) thì luôn found=true
    if amendment_changes:
        res["found"] = True
        res["reason"] = None
        topic_covered = True
        partial_topic_coverage = False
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

    if target_contract_meta is not None:
        res["target_contract"] = target_contract_meta
    if supplier_overridden_by_contract:
        res["supplier_overridden_by_contract"] = True

    res["query"] = effective_query
    res["query_has_accents"] = query_has_accents
    res["topic_terms"] = topic_terms
    res["uncovered_topic_terms"] = [] if topic_covered else missing_topic_terms
    res["topic_covered"] = topic_covered
    if len(subtopic_groups) >= 2:
        res["subtopic_groups"] = subtopic_groups
    if subtopic_best_labels:
        res["subtopic_best_labels"] = subtopic_best_labels
    if partial_topic_coverage:
        res["partial_topic_coverage"] = True
        res["covered_subtopic_terms"] = covered_subtopic_terms
        res["uncovered_subtopic_terms"] = uncovered_subtopic_terms
    res["amendment_changes"] = amendment_changes
    return res
